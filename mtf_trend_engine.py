#!/usr/bin/env python3
"""
7 周期多维趋势预测 + 防轧空/防反走预警 + 三级精准止损引擎 (Zero-Dependency Pure Python 3)
严格复用用户主图黄金雷达脚本 (Golden_Sniper_Pro: TD九转 + SKSD + GVR + RSMACD + 50/150MA + 动态锁线)
叠加日内 ORB + VWAP + ATR，覆盖 5m / 15m / 30m / 1h / 4h / 1D / 1W 全 7 个周期（含 ETH 盘前盘后）。

核心解决实盘两大痛点：
  1. 「看起来在跌，买跌却暴涨」→ 通过 5m–4h 战术/波段共振 + 1D/1W 背景过滤，自动识别空头陷阱与反弹迹象
  2. 「找不到止损点 & 不知是反弹还是持续反走」→ 自动输出三态预警（趋势延续 / 反弹黄灯 / 反转红灯）+ 三级结构止损价
"""
import concurrent.futures
import datetime
import http.cookiejar
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

try:
    import market_data_provider
except ImportError:
    market_data_provider = None

try:
    import skill_engines
except ImportError:
    skill_engines = None

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")

TF_ORDER = ["5m", "15m", "30m", "1h", "4h", "1D", "1W"]
TF_LABELS = {
    "5m": "5分钟",
    "15m": "15分钟",
    "30m": "30分钟",
    "1h": "1小时",
    "4h": "4小时",
    "1D": "日线",
    "1W": "周线",
}
INTRADAY_5TF_WEIGHTS = {
    "5m": 0.14,
    "15m": 0.22,
    "30m": 0.22,
    "1h": 0.24,
    "4h": 0.18,
}
ALL_7TF_WEIGHTS = {
    "5m": 0.10,
    "15m": 0.16,
    "30m": 0.16,
    "1h": 0.20,
    "4h": 0.16,
    "1D": 0.14,
    "1W": 0.08,
}


def _sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    valid = 0
    for i, v in enumerate(vals):
        if v is not None:
            s += v
            valid += 1
        if i >= n:
            old = vals[i - n]
            if old is not None:
                s -= old
                valid -= 1
        if i >= n - 1 and valid == n:
            out[i] = s / n
    return out


def _ema(vals, n):
    out = [None] * len(vals)
    k = 2.0 / (n + 1.0)
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        prev = v if prev is None else (v * k + prev * (1.0 - k))
        out[i] = prev
    return out


def _rsi(vals, n=14):
    out = [None] * len(vals)
    gains = []
    losses = []
    avg_g = avg_l = prev = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        if prev is None:
            prev = v
            continue
        diff = v - prev
        prev = v
        g = max(diff, 0.0)
        l = max(-diff, 0.0)
        if avg_g is None:
            gains.append(g)
            losses.append(l)
            if len(gains) == n:
                avg_g = sum(gains) / n
                avg_l = sum(losses) / n
                rs = (avg_g / avg_l) if avg_l > 0 else 100.0
                out[i] = 100.0 - (100.0 / (1.0 + rs))
        else:
            avg_g = (avg_g * (n - 1) + g) / n
            avg_l = (avg_l * (n - 1) + l) / n
            rs = (avg_g / avg_l) if avg_l > 0 else 100.0
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def _rma_atr(bars, n=14):
    if not bars:
        return []
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            tr = b["h"] - b["l"]
        else:
            pc = bars[i - 1]["c"]
            tr = max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc))
        trs.append(tr)
    out = [None] * len(trs)
    acc = 0.0
    for i, tr in enumerate(trs):
        if i < n:
            acc += tr
            out[i] = acc / (i + 1)
        else:
            out[i] = (out[i - 1] * (n - 1) + tr) / n
    return out


def fetch_yahoo_bars(symbol, range_str, interval, include_prepost=False):
    if market_data_provider is not None:
        return market_data_provider.fetch_kline_bars(
            symbol, range_str=range_str, interval=interval, include_prepost=include_prepost
        )
    pre = "true" if include_prepost else "false"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range={range_str}&interval={interval}&includePrePost={pre}"
    )
    for attempt in range(2):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            res_list = raw.get("chart", {}).get("result") or []
            if not res_list:
                return {"bars": [], "meta": {}, "error": "empty"}
            res = res_list[0]
            meta = res.get("meta", {})
            ts = res.get("timestamp") or []
            q = (res.get("indicators", {}).get("quote") or [{}])[0]
            opens = q.get("open") or []
            highs = q.get("high") or []
            lows = q.get("low") or []
            closes = q.get("close") or []
            vols = q.get("volume") or []
            bars = []
            for i in range(len(ts)):
                o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
                if o is None or h is None or l is None or c is None:
                    continue
                bars.append({
                    "t": int(ts[i]),
                    "o": float(o),
                    "h": float(h),
                    "l": float(l),
                    "c": float(c),
                    "v": int(v or 0),
                })
            return {"bars": bars, "meta": meta, "error": None}
        except Exception as e:
            if attempt == 0:
                time.sleep(0.35)
                continue
            return {"bars": [], "meta": {}, "error": str(e)}


def resample_bars(bars, mode):
    """Aggregate lower-TF bars into 15m, 30m, or 4h bars aligned to America/New_York."""
    if not bars:
        return []
    buckets = {}
    order = []
    for b in bars:
        dt = datetime.datetime.fromtimestamp(b["t"], tz=ET)
        if mode == "15m":
            key = (dt.year, dt.month, dt.day, dt.hour, (dt.minute // 15) * 15)
        elif mode == "30m":
            key = (dt.year, dt.month, dt.day, dt.hour, (dt.minute // 30) * 30)
        elif mode == "4h":
            # Align 4h slots to US ETH session: 04:00, 08:00, 12:00, 16:00 ET
            slot = max(0, (dt.hour - 4) // 4)
            key = (dt.year, dt.month, dt.day, slot)
        else:
            key = b["t"]

        if key not in buckets:
            buckets[key] = {
                "t": b["t"],
                "o": b["o"],
                "h": b["h"],
                "l": b["l"],
                "c": b["c"],
                "v": b["v"],
            }
            order.append(key)
        else:
            cur = buckets[key]
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
            cur["v"] += b["v"]
    return [buckets[k] for k in order]


def analyze_single_tf(tf_name, bars):
    """在单一周期上严格运行用户主图黄金雷达脚本 (TD9 + SKSD + GVR + RSMACD + 50/150MA + 锁线)."""
    n = len(bars)
    if n < 15:
        return {
            "tf": tf_name,
            "label": TF_LABELS.get(tf_name, tf_name),
            "ready": False,
            "dir": "NEUTRAL",
            "dir_zh": "数据不足",
            "score": 0,
        }

    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    closes = [b["c"] for b in bars]
    vols = [b["v"] for b in bars]

    # A. SKSD (14, 3, 3, 3)
    raw_k = [None] * n
    for i in range(13, n):
        hh = max(highs[i - 13 : i + 1])
        ll = min(lows[i - 13 : i + 1])
        raw_k[i] = 0.0 if hh == ll else 100.0 * (closes[i] - ll) / (hh - ll)
    k_line = _sma(raw_k, 3)
    sk = _sma(k_line, 3)
    sd = _sma(sk, 3)

    sksd_gold = [False] * n
    sksd_death = [False] * n
    for i in range(1, n):
        if sk[i] is not None and sd[i] is not None and sk[i - 1] is not None and sd[i - 1] is not None:
            if sk[i - 1] <= sd[i - 1] and sk[i] > sd[i] and sk[i] < 25:
                sksd_gold[i] = True
            if sk[i - 1] >= sd[i - 1] and sk[i] < sd[i] and sk[i] > 75:
                sksd_death[i] = True

    # B. GVR (Volume > SMA20 * 1.5)
    vol_ma20 = _sma(vols, 20)
    rvol = [round(vols[i] / vol_ma20[i], 2) if (vol_ma20[i] and vol_ma20[i] > 0) else 1.0 for i in range(n)]
    gvr_ok = [bool(vol_ma20[i] and vol_ma20[i] > 0 and vols[i] > vol_ma20[i] * 1.5) for i in range(n)]

    # C. TD Sequential (1..9)
    buy_cnt = [0] * n
    sell_cnt = [0] * n
    bc = sc = 0
    for i in range(n):
        if i >= 4 and closes[i] < closes[i - 4]:
            bc = bc + 1 if bc < 9 else 1
        else:
            bc = 0
        if i >= 4 and closes[i] > closes[i - 4]:
            sc = sc + 1 if sc < 9 else 1
        else:
            sc = 0
        buy_cnt[i] = bc
        sell_cnt[i] = sc

    # D. MAs & RSMACD & ATR (Includes Champion EMA9/10/20/21)
    ema9 = _ema(closes, 9)
    ema10 = _ema(closes, 10)
    ema20 = _ema(closes, 20)
    ema21 = _ema(closes, 21)
    ma50 = _sma(closes, 50)
    ma150 = _sma(closes, 150)

    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd_line = [(ema12[i] - ema26[i]) if (ema12[i] is not None and ema26[i] is not None) else None for i in range(n)]
    rsmacd = _rsi(macd_line, 14)
    rsi14_arr = _rsi(closes, 14)
    atr14 = _rma_atr(bars, 14)

    # E. Dynamic Golden Radar Lock Lines (★ BUY / ★ SELL)
    kbh = kbl = ksh = ksl = None
    b_act = s_act = False
    buy_sigs = [False] * n
    sell_sigs = [False] * n
    for i in range(1, n):
        is_up = (ma50[i] is not None and ma150[i] is not None and ma50[i] > ma150[i]) or (
            ma150[i] is None and ema20[i] is not None and ma50[i] is not None and ema20[i] > ma50[i]
        )
        rs_ok = rsmacd[i] is not None and rsmacd[i] > 50
        b_trig = (buy_cnt[i] == 1 or sksd_gold[i])
        s_trig = (sell_cnt[i] == 9 or sksd_death[i])
        if b_trig and gvr_ok[i] and is_up and rs_ok:
            kbh, kbl, b_act = highs[i], lows[i], True
        if b_act and kbh is not None:
            if closes[i - 1] <= kbh and closes[i] > kbh:
                buy_sigs[i] = True
                b_act = False
            elif closes[i - 1] >= kbl and closes[i] < kbl:
                b_act = False
        if s_trig:
            ksh, ksl, s_act = highs[i], lows[i], True
        if s_act and ksl is not None:
            if closes[i - 1] >= ksl and closes[i] < ksl:
                sell_sigs[i] = True
                s_act = False
            elif closes[i - 1] <= ksh and closes[i] > ksh:
                s_act = False

    i = n - 1
    c = closes[i]
    e9 = ema9[i] or c
    e20 = ema20[i] or c
    m50 = ma50[i]
    m150 = ma150[i]
    rs_now = rsmacd[i] if rsmacd[i] is not None else 50.0
    rs_prev = rsmacd[max(0, i - 3)] if rsmacd[max(0, i - 3)] is not None else rs_now
    rs_slope = round(rs_now - rs_prev, 1)
    sk_now = sk[i] if sk[i] is not None else 50.0
    sd_now = sd[i] if sd[i] is not None else 50.0
    atr_now = atr14[i] if atr14[i] else max(highs[i] - lows[i], c * 0.004)

    recent_buy_sig = any(buy_sigs[max(0, i - 2) : i + 1])
    recent_sell_sig = any(sell_sigs[max(0, i - 2) : i + 1])
    recent_gold = any(sksd_gold[max(0, i - 2) : i + 1])
    recent_death = any(sksd_death[max(0, i - 2) : i + 1])
    recent_gvr = any(gvr_ok[max(0, i - 1) : i + 1])

    # Composite directional score [-100, +100]
    score = 0.0
    if m50 is not None and m150 is not None:
        score += 24.0 if m50 > m150 else -24.0
        score += 8.0 if c > m50 else -8.0
    elif m50 is not None:
        score += 20.0 if e20 > m50 else -20.0
        score += 8.0 if c > m50 else -8.0
    else:
        score += 18.0 if e9 > e20 else -18.0

    score += 12.0 if c > e20 else -12.0
    score += 10.0 if e9 > e20 else -10.0

    # RSMACD strength & momentum curl
    score += max(-24.0, min(24.0, (rs_now - 50.0) * 0.65))
    score += max(-8.0, min(8.0, rs_slope * 0.6))

    # SKSD direction & oversold/overbought cross
    score += 7.0 if sk_now > sd_now else -7.0
    if recent_gold:
        score += 14.0
    if recent_death:
        score -= 14.0

    # TD9 trend vs exhaustion
    td_b = buy_cnt[i]
    td_s = sell_cnt[i]
    if 1 <= td_s <= 6:
        score += 5.0
    elif 1 <= td_b <= 6:
        score -= 5.0

    if recent_buy_sig:
        score += 14.0
    if recent_sell_sig:
        score -= 14.0

    # Structural MA guard: an oversold SKSD gold cross is a bounce warning, NEVER a bullish trend
    # when price is strictly below EMA9, EMA20, and MA50 (fixes -74% 1W downtrends showing +2 bullish!)
    below_all_ma = c < e20 and e9 < e20 and (m50 is None or c < m50)
    above_all_ma = c > e20 and e9 > e20 and (m50 is None or c > m50)
    if below_all_ma:
        cap_bear = -36.0 if (c < e20 * 0.92 and (m50 is None or c < m50 * 0.90)) else -15.0
        score = min(score, cap_bear)
    elif above_all_ma:
        floor_bull = 36.0 if (c > e20 * 1.08 and (m50 is None or c > m50 * 1.10)) else 15.0
        score = max(score, floor_bull)

    score = int(round(max(-100.0, min(100.0, score))))

    if score >= 35:
        d_code, d_zh = "STRONG_BULL", "🟢 强多"
    elif score >= 12:
        d_code, d_zh = "BULL", "🟢 偏多"
    elif score <= -35:
        d_code, d_zh = "STRONG_BEAR", "🔴 强空"
    elif score <= -12:
        d_code, d_zh = "BEAR", "🔴 偏空"
    else:
        d_code, d_zh = "NEUTRAL", "🟡 震荡"

    # Compact -4..+4 closed-bar score for glanceable trend strength
    if score >= 52:
        score_4, now_zh = 4, "🟢 强势上涨 (+4)"
    elif score >= 32:
        score_4, now_zh = 3, "🟢 强势上涨 (+3)"
    elif score >= 12:
        score_4, now_zh = 2, "🟩 偏涨 (+2)"
    elif score >= 4:
        score_4, now_zh = 1, "🟩 弱偏涨 (+1)"
    elif score <= -52:
        score_4, now_zh = -4, "🔴 强势下跌 (-4)"
    elif score <= -32:
        score_4, now_zh = -3, "🔴 强势下跌 (-3)"
    elif score <= -12:
        score_4, now_zh = -2, "🟥 偏跌 (-2)"
    elif score <= -4:
        score_4, now_zh = -1, "🟥 弱偏跌 (-1)"
    else:
        score_4, now_zh = 0, "🟡 震荡 (0)"

    rsi_now = round(rsi14_arr[i], 1) if rsi14_arr[i] is not None else 50.0

    # Exhaustion / early turn tags
    alerts = []
    if td_b >= 7:
        alerts.append(f"TD买{td_b}(防反弹)")
    if td_s >= 7:
        alerts.append(f"TD卖{td_s}(防回调)")
    if recent_gold:
        alerts.append("SKSD超卖金叉")
    elif sk_now < 22:
        alerts.append(f"SKSD超卖({sk_now:.0f})")
    if recent_death:
        alerts.append("SKSD超买死叉")
    elif sk_now > 78:
        alerts.append(f"SKSD超买({sk_now:.0f})")
    if recent_buy_sig:
        alerts.append("★BUY确认")
    if recent_sell_sig:
        alerts.append("★SELL确认")
    if recent_gvr:
        gvr_rvol = max(rvol[max(0, i - 1) : i + 1])
        alerts.append(f"GVR放量({gvr_rvol:.2f}x)")

    win = min(12, n)
    swing_high = max(highs[-win:])
    swing_low = min(lows[-win:])

    # Weinstein 4-Stage Phase + Wave Duration + Wave Move (% & ATR) / Range + EMA20 Stretch
    unit = "天" if tf_name == "1D" else ("周" if tf_name == "1W" else "根")
    above_now = c >= e20
    leg_start = i
    for j in range(i - 1, max(-1, i - 120), -1):
        ej = ema20[j] if ema20[j] is not None else closes[j]
        if (closes[j] >= ej) != above_now:
            break
        leg_start = j
    wave_bars = max(1, i - leg_start + 1)
    leg_high = max(highs[leg_start : i + 1])
    leg_low = min(lows[leg_start : i + 1])

    ref_ma = m50 if m50 is not None else e20
    if score >= 12 and c >= e20 and (wave_bars >= 2 or e9 >= e20):
        stage_zh = "② 上涨"
        wave_origin = leg_low if leg_low > 0 else closes[leg_start]
        wave_pct = round(((c - wave_origin) / max(0.01, wave_origin)) * 100.0, 1)
        wave_atr = round((c - wave_origin) / max(1e-6, atr_now), 1)
        wave_summary = f"已 {wave_bars} {unit} · 这一波 {wave_pct:+.1f}% ({wave_atr:+.1f} ATR)"
    elif score <= -12 and c <= e20 and (wave_bars >= 2 or e9 <= e20):
        stage_zh = "④ 下跌"
        wave_origin = leg_high if leg_high > 0 else closes[leg_start]
        wave_pct = round(((c - wave_origin) / max(0.01, wave_origin)) * 100.0, 1)
        wave_atr = round((c - wave_origin) / max(1e-6, atr_now), 1)
        wave_summary = f"已 {wave_bars} {unit} · 这一波 {wave_pct:+.1f}% ({wave_atr:+.1f} ATR)"
    elif c >= ref_ma:
        stage_zh = "③ 高位横盘"
        c_win = min(max(wave_bars, 4), 16, n)
        r_lo, r_hi = min(lows[-c_win:]), max(highs[-c_win:])
        wave_summary = f"已 {wave_bars} {unit} · 区间 ${r_lo:.2f}–${r_hi:.2f}"
    else:
        stage_zh = "① 筑底"
        c_win = min(max(wave_bars, 4), 16, n)
        r_lo, r_hi = min(lows[-c_win:]), max(highs[-c_win:])
        wave_summary = f"已 {wave_bars} {unit} · 区间 ${r_lo:.2f}–${r_hi:.2f}"

    ema20_atr_dist = round((c - e20) / max(1e-6, atr_now), 1)
    ema20_far_warn = f"⚠️ 离 EMA20 {ema20_atr_dist:+.1f} ATR，偏远" if abs(ema20_atr_dist) >= 2.0 else ""
    rsi_state = "⚠️ 超卖" if rsi_now <= 30.0 else ("⚠️ 超买" if rsi_now >= 70.0 else "")

    # Multi-Signal Institutional Reversal Sign Detection (BOS + RSI Div/Turn + Engulfing + Long Wick + Vol Close + Golden Radar)
    strong_reasons = []
    soft_reasons = []
    bos_triggered = False
    rev_side = "BOUNCE" if score <= 0 else "PULLBACK"

    # 1. Market Structure Break / BOS (closing beyond recent bounce high or pullback low)
    if n >= 10:
        bos_win = bars[max(0, i - 8) : max(0, i - 1)]
        if bos_win:
            if score <= -12:
                # Find local swing high among prior bars (excluding the very first bar of a steep drop)
                recent_bounce_hi = max(b["h"] for b in bos_win[-5:])
                if c > recent_bounce_hi and c > bars[i]["o"]:
                    strong_reasons.append("收盘突破最近反弹高点（下跌结构被破坏）")
                    bos_triggered = True
            elif score >= 12:
                recent_pull_lo = min(b["l"] for b in bos_win[-5:])
                if c < recent_pull_lo and c < bars[i]["o"]:
                    strong_reasons.append("收盘跌破最近回调低点（上涨结构被破坏）")
                    bos_triggered = True

    # 2. RSI Divergence
    if n >= 24:
        p1_slice = range(n - 20, n - 10)
        p2_slice = range(n - 10, n)
        p1_r = [rsi14_arr[k] for k in p1_slice if rsi14_arr[k] is not None]
        p2_r = [rsi14_arr[k] for k in p2_slice if rsi14_arr[k] is not None]
        if p1_r and p2_r:
            lo1, lo2 = min(lows[k] for k in p1_slice), min(lows[k] for k in p2_slice)
            hi1, hi2 = max(highs[k] for k in p1_slice), max(highs[k] for k in p2_slice)
            if score <= 0 and lo2 < lo1 * 0.998 and min(p2_r) > min(p1_r) + 2.5:
                strong_reasons.append("RSI 底背离（价格新低、动能没新低）")
            elif score > 0 and hi2 > hi1 * 1.002 and max(p2_r) < max(p1_r) - 2.5:
                strong_reasons.append("RSI 顶背离（价格新高、动能没新高）")

    # 3. RSI Turning Out of Oversold / Overbought
    prev_rsi = rsi14_arr[i - 1] if (i >= 1 and rsi14_arr[i - 1] is not None) else None
    if prev_rsi is not None:
        if score <= 0 and prev_rsi <= 32.0 and rsi_now >= prev_rsi + 2.0:
            strong_reasons.append("RSI 从超卖区回升")
        elif score > 0 and prev_rsi >= 68.0 and rsi_now <= prev_rsi - 2.0:
            strong_reasons.append("RSI 从超买区回落")

    # 4. Candlestick Engulfing + Long Rejection Wick + Volume Absorption Close
    cur_b = bars[i]
    prev_b = bars[i - 1]
    body = abs(cur_b["c"] - cur_b["o"])
    bar_rng = max(1e-6, cur_b["h"] - cur_b["l"])
    upper_wick = cur_b["h"] - max(cur_b["o"], cur_b["c"])
    lower_wick = min(cur_b["o"], cur_b["c"]) - cur_b["l"]
    close_pos = (cur_b["c"] - cur_b["l"]) / bar_rng

    if prev_b["c"] < prev_b["o"] and cur_b["c"] > cur_b["o"] and cur_b["c"] >= prev_b["o"] and cur_b["o"] <= prev_b["c"]:
        if score <= 0:
            strong_reasons.append("阳包阴吞没")
    elif prev_b["c"] > prev_b["o"] and cur_b["c"] < cur_b["o"] and cur_b["c"] <= prev_b["o"] and cur_b["o"] >= prev_b["c"]:
        if score > 0:
            strong_reasons.append("阴包阳吞没")

    if score <= 0 and lower_wick >= max(body * 1.6, bar_rng * 0.42):
        strong_reasons.append("长下影线（下方有买盘承接）")
    elif score > 0 and upper_wick >= max(body * 1.6, bar_rng * 0.42):
        strong_reasons.append("长上影线（上方遇抛压）")

    if rvol[i] >= 1.3:
        if score <= 0 and close_pos >= 0.65:
            strong_reasons.append("放量且收在 K 线上半部")
        elif score > 0 and close_pos <= 0.35:
            strong_reasons.append("放量且收在 K 线下半部")

    # 5. Golden Radar Exhaustion / Turn Signals
    if score <= 0 and (recent_gold or td_b >= 8 or recent_buy_sig):
        gr_hit = [a for a in alerts if ("TD买" in a or "超卖金叉" in a or "★BUY" in a)]
        if gr_hit:
            strong_reasons.append(f"黄金雷达 {'/'.join(gr_hit[:2])}")
    elif score > 0 and (recent_death or td_s >= 8 or recent_sell_sig):
        gr_hit = [a for a in alerts if ("TD卖" in a or "超买死叉" in a or "★SELL" in a)]
        if gr_hit:
            strong_reasons.append(f"黄金雷达 {'/'.join(gr_hit[:2])}")

    # 6. Soft proximity cue (only shown if no stronger reversal pattern fired)
    if not strong_reasons:
        if score > 0 and swing_high > 0 and (swing_high - c) / c <= 0.007:
            soft_reasons.append("接近前高阻力")
        elif score < 0 and swing_low > 0 and (c - swing_low) / c <= 0.007:
            soft_reasons.append("接近前低支撑")

    all_rev_reasons = strong_reasons[:3] if strong_reasons else soft_reasons[:1]
    side_lbl = "反弹迹象" if rev_side == "BOUNCE" else "回落迹象"

    if bos_triggered or len(strong_reasons) >= 2:
        rev_severity = "HIGH"
        reversal_hint = f"⚠️ 反转风险高 · {side_lbl}: {'；'.join(all_rev_reasons)}"
        has_reversal_sign = True
    elif all_rev_reasons:
        rev_severity = "EARLY"
        reversal_hint = f"👀 有苗头 · {side_lbl}: {'；'.join(all_rev_reasons)}"
        has_reversal_sign = True
    elif score <= -12 and rsi_now <= 30.0:
        rev_severity = "NONE"
        reversal_hint = "暂无反弹迹象，但已超卖，不宜追空"
        has_reversal_sign = False
    elif score >= 12 and rsi_now >= 70.0:
        rev_severity = "NONE"
        reversal_hint = "暂无回落迹象，但已超买，不宜追多"
        has_reversal_sign = False
    elif score <= -12:
        rev_severity = "NONE"
        reversal_hint = "暂无反弹迹象，下跌延续中"
        has_reversal_sign = False
    elif score >= 12:
        rev_severity = "NONE"
        reversal_hint = "暂无回落迹象，上涨延续中"
        has_reversal_sign = False
    else:
        rev_severity = "NONE"
        reversal_hint = "多空拉锯震荡，等待明确方向突破"
        has_reversal_sign = False

    # Practical Per-TF Invalidation Level (recent swing ± 0.2×ATR; 8 bars on 1D/1W to prevent +289% weekly extremes!)
    inv_win = min(8 if tf_name in ("1D", "1W") else 10, n)
    inv_hi = max(highs[-inv_win:])
    inv_lo = min(lows[-inv_win:])
    if score < 0:
        inval_side = "SHORT"
        inval_price = round(inv_hi + 0.20 * atr_now, 2)
    else:
        inval_side = "LONG"
        inval_price = round(max(0.01, inv_lo - 0.20 * atr_now), 2)
    inval_pct = round(((inval_price - c) / max(0.01, c)) * 100.0, 1)

    e10 = ema10[i] or c
    e21 = ema21[i] or c
    e9_prev = ema9[max(0, i - 3)] or e9
    e9_slope = round((e9 - e9_prev) / max(0.01, e9_prev) * 100.0, 3)

    # Goverdhan Gajjala Volume-Price Demand Ratio (last 10 bars: avg up-bar vol vs avg down-bar vol)
    recent_slice = bars[-min(10, n):]
    up_vols = [b["v"] for b in recent_slice if b["c"] >= b["o"] and b["v"] > 0]
    dn_vols = [b["v"] for b in recent_slice if b["c"] < b["o"] and b["v"] > 0]
    avg_up_v = (sum(up_vols) / len(up_vols)) if up_vols else 0.0
    avg_dn_v = (sum(dn_vols) / len(dn_vols)) if dn_vols else 0.0
    vol_demand_ratio = round(avg_up_v / avg_dn_v, 2) if (avg_up_v > 0 and avg_dn_v > 0) else 1.0

    last_bar = bars[i]

    return {
        "tf": tf_name,
        "label": TF_LABELS.get(tf_name, tf_name),
        "ready": True,
        "dir": d_code,
        "dir_zh": d_zh,
        "score": score,
        "score_4": score_4,
        "now_zh": now_zh,
        "stage_zh": stage_zh,
        "wave_bars": wave_bars,
        "wave_summary": wave_summary,
        "ema20_atr_dist": ema20_atr_dist,
        "ema20_far_warn": ema20_far_warn,
        "rsi14": rsi_now,
        "rsi_state": rsi_state,
        "reversal_hint": reversal_hint,
        "has_reversal_sign": has_reversal_sign,
        "rev_severity": rev_severity,
        "rev_side": rev_side,
        "rev_reasons": all_rev_reasons,
        "inval_side": inval_side,
        "inval_price": inval_price,
        "inval_pct": inval_pct,
        "inval_breached": False,
        "open": round(last_bar["o"], 2),
        "high": round(last_bar["h"], 2),
        "low": round(last_bar["l"], 2),
        "close": round(c, 2),
        "ema9": round(e9, 2),
        "ema10": round(e10, 2),
        "ema20": round(e20, 2),
        "ema21": round(e21, 2),
        "ema9_slope": e9_slope,
        "ma50": round(m50, 2) if m50 is not None else None,
        "ma150": round(m150, 2) if m150 is not None else None,
        "rsmacd": round(rs_now, 1),
        "rsmacd_slope": rs_slope,
        "sk": round(sk_now, 1),
        "sd": round(sd_now, 1),
        "sksd_gold": recent_gold,
        "sksd_death": recent_death,
        "td_buy": td_b,
        "td_sell": td_s,
        "rvol": rvol[i],
        "gvr": recent_gvr,
        "vol_demand_ratio": vol_demand_ratio,
        "buy_sig": recent_buy_sig,
        "sell_sig": recent_sell_sig,
        "key_buy_high": round(kbh, 2) if (b_act and kbh) else None,
        "key_buy_low": round(kbl, 2) if (b_act and kbl) else None,
        "key_sell_high": round(ksh, 2) if (s_act and ksh) else None,
        "key_sell_low": round(ksl, 2) if (s_act and ksl) else None,
        "atr14": round(atr_now, 4),
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "alerts": alerts,
    }


def _compute_today_orb_and_vwap(bars_5m):
    """从含盘前盘后的 5m K 线中提取最新交易日 RTH 09:30-09:45 ORB、RTH VWAP 与盘前 PMH/PML."""
    if not bars_5m:
        return {}
    by_date = {}
    for b in bars_5m:
        dt = datetime.datetime.fromtimestamp(b["t"], tz=ET)
        d = dt.strftime("%Y-%m-%d")
        hm = dt.strftime("%H:%M")
        by_date.setdefault(d, []).append((hm, b))

    latest_date = max(by_date.keys())
    day_items = by_date[latest_date]
    pre_bars = [b for hm, b in day_items if "04:00" <= hm < "09:30"]
    rth_bars = [b for hm, b in day_items if "09:30" <= hm < "16:00"]
    orb_bars = [b for hm, b in day_items if "09:30" <= hm < "09:45"]
    post_bars = [b for hm, b in day_items if hm >= "16:00"]

    # If pre-market today has no RTH yet, fallback to previous trading day's ORB for context
    orb_date = latest_date
    if not rth_bars and len(by_date) >= 2:
        prev_dates = sorted(d for d in by_date.keys() if d < latest_date)
        if prev_dates:
            orb_date = prev_dates[-1]
            rth_bars = [b for hm, b in by_date[orb_date] if "09:30" <= hm < "16:00"]
            orb_bars = [b for hm, b in by_date[orb_date] if "09:30" <= hm < "09:45"]

    orb_high = round(max(b["h"] for b in orb_bars), 2) if orb_bars else None
    orb_low = round(min(b["l"] for b in orb_bars), 2) if orb_bars else None
    pmh = round(max(b["h"] for b in pre_bars), 2) if pre_bars else None
    pml = round(min(b["l"] for b in pre_bars), 2) if pre_bars else None

    cum_pv = cum_v = 0.0
    vwap = None
    for b in rth_bars:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        cum_pv += tp * b["v"]
        cum_v += b["v"]
        vwap = (cum_pv / cum_v) if cum_v > 0 else tp

    last_hm, last_bar = day_items[-1]
    if "04:00" <= last_hm < "09:30":
        session_tag = "🌅 盘前 PRE"
    elif "09:30" <= last_hm < "16:00":
        session_tag = "⚡ 盘中 RTH"
    elif "16:00" <= last_hm < "20:00":
        session_tag = "🌙 盘后 POST"
    else:
        session_tag = "🌙 夜盘 OVERNIGHT"

    return {
        "latest_date": latest_date,
        "orb_date": orb_date,
        "last_hm_et": last_hm,
        "session_tag": session_tag,
        "price": round(last_bar["c"], 2),
        "vwap": round(vwap, 2) if vwap is not None else round(last_bar["c"], 2),
        "orb_high": orb_high,
        "orb_low": orb_low,
        "pmh": pmh,
        "pml": pml,
        "has_post": bool(post_bars),
    }


def _build_stop_ladders(price, tfs, ctx):
    """自动构建做空与做多两套严格递增/递减的三级精准止损价 + 对应依据."""
    tf5 = tfs["5m"]
    tf15 = tfs["15m"]
    tf30 = tfs["30m"]
    tf1h = tfs["1h"]
    tf4h = tfs["4h"]

    atr15 = (tf15.get("atr14") if tf15.get("ready") else None) or (tf5.get("atr14") if tf5.get("ready") else None) or price * 0.005
    atr30 = (tf30.get("atr14") if tf30.get("ready") else None) or atr15 * 1.4
    atr1h = (tf1h.get("atr14") if tf1h.get("ready") else None) or atr30 * 1.4

    min_step = max(0.05, atr15 * 0.45, price * 0.003)

    # --- SHORT STOP LADDER (防止买跌被暴涨轧空: SL1 < SL2 < SL3, 全部 > price) ---
    s1_cands = []
    if tf15.get("key_sell_high") and tf15["key_sell_high"] > price:
        s1_cands.append((tf15["key_sell_high"] + 0.25 * atr15, "15m 黄金雷达关键高点 + 0.25ATR"))
    if ctx.get("orb_high") and ctx["orb_high"] > price:
        s1_cands.append((ctx["orb_high"] + 0.25 * atr15, "ORB High + 0.25ATR"))
    if tf15.get("swing_high") and tf15["swing_high"] > price:
        s1_cands.append((tf15["swing_high"] + 0.30 * atr15, "15m 近期波段高点 + 0.3ATR"))
    if tf5.get("swing_high") and tf5["swing_high"] > price:
        s1_cands.append((tf5["swing_high"] + 0.35 * atr15, "5m 近期高点 + 0.35ATR"))

    valid_s1 = [x for x in s1_cands if x[0] >= price + min_step]
    if valid_s1:
        sl1_s, sl1_s_lbl = min(valid_s1, key=lambda x: x[0])
    else:
        sl1_s, sl1_s_lbl = price + max(min_step, 1.0 * atr15), "现价 + 1.0×ATR(15m)"

    s2_cands = []
    if tf30.get("swing_high"):
        s2_cands.append((tf30["swing_high"] + 0.40 * atr30, "30m 结构高点 + 0.4ATR"))
    if tf1h.get("swing_high"):
        s2_cands.append((tf1h["swing_high"] + 0.35 * atr1h, "1h 波段高点 + 0.35ATR"))
    if tf1h.get("ema20") and tf1h["ema20"] > sl1_s:
        s2_cands.append((tf1h["ema20"] + 0.30 * atr1h, "1h EMA20 压制位 + 缓冲"))
    valid_s2 = [x for x in s2_cands if x[0] >= sl1_s + min_step * 0.8]
    if valid_s2:
        sl2_s, sl2_s_lbl = min(valid_s2, key=lambda x: x[0])
    else:
        sl2_s, sl2_s_lbl = sl1_s + max(min_step, 1.2 * atr30), "30m 波动率防洗盘止损"

    s3_cands = []
    if tf4h.get("swing_high"):
        s3_cands.append((tf4h["swing_high"] + 0.30 * atr1h, "4h 趋势结构高点（破位彻底转多）"))
    if tf4h.get("ema20") and tf4h["ema20"] > sl2_s:
        s3_cands.append((tf4h["ema20"] + 0.40 * atr1h, "4h EMA20 趋势证伪线"))
    valid_s3 = [x for x in s3_cands if x[0] >= sl2_s + min_step * 0.8]
    if valid_s3:
        sl3_s, sl3_s_lbl = min(valid_s3, key=lambda x: x[0])
    else:
        sl3_s, sl3_s_lbl = sl2_s + max(min_step, 1.5 * atr1h), "1h/4h 趋势证伪硬底线"

    # Cap absurdly distant stops while preserving structure
    sl1_s = round(sl1_s, 2)
    sl2_s = round(max(sl2_s, sl1_s + 0.05), 2)
    sl3_s = round(max(sl3_s, sl2_s + 0.05), 2)

    # 100% Honest Structural TP1/TP2 anchored on 4H/1D swings & real daily ATR (ZERO artificial percentage floor!)
    tf1d = tfs.get("1D") or {}
    daily_atr = tf1d.get("atr14") or (price * 0.022)
    daily_atr_pct = round((daily_atr / price) * 100.0, 2) if price > 0 else 2.2

    # SHORT honest TP1: nearest realistic structural support (4H/1D swing low or 1.25x daily ATR, capped at 1.8x ATR)
    s_cands = []
    if tf4h.get("swing_low") and tf4h["swing_low"] < price * 0.985:
        s_cands.append((tf4h["swing_low"], "4H结构前低"))
    if tf1d.get("swing_low") and tf1d["swing_low"] < price * 0.98:
        s_cands.append((tf1d["swing_low"], "1D波段前低"))
    s_valid = [x for x in s_cands if 0.75 * daily_atr <= (price - x[0]) <= 1.85 * daily_atr]
    if s_valid:
        short_tp_1, s_tp1_basis = max(s_valid, key=lambda x: x[0])
    else:
        short_tp_1 = max(0.01, price - 1.25 * daily_atr)
        s_tp1_basis = "1.25×日ATR真实波幅"
    short_tp_1 = round(max(0.01, short_tp_1), 2)
    s_tp1_dist = max(0.01, price - short_tp_1)
    short_tp_2 = round(max(0.01, price - min(3.2 * daily_atr, max(1.75 * s_tp1_dist, 2.35 * daily_atr))), 2)

    # --- LONG STOP LADDER (防止买涨被破位深套: SL1 > SL2 > SL3, 全部 < price) ---
    l1_cands = []
    if tf15.get("key_buy_low") and tf15["key_buy_low"] < price:
        l1_cands.append((tf15["key_buy_low"] - 0.25 * atr15, "15m 黄金雷达关键低点 - 0.25ATR"))
    if ctx.get("orb_low") and ctx["orb_low"] < price:
        l1_cands.append((ctx["orb_low"] - 0.25 * atr15, "ORB Low - 0.25ATR"))
    if tf15.get("swing_low") and tf15["swing_low"] < price:
        l1_cands.append((tf15["swing_low"] - 0.30 * atr15, "15m 近期波段低点 - 0.3ATR"))
    if tf5.get("swing_low") and tf5["swing_low"] < price:
        l1_cands.append((tf5["swing_low"] - 0.35 * atr15, "5m 近期低点 - 0.35ATR"))

    valid_l1 = [x for x in l1_cands if x[0] <= price - min_step and x[0] > 0]
    if valid_l1:
        sl1_l, sl1_l_lbl = max(valid_l1, key=lambda x: x[0])
    else:
        sl1_l, sl1_l_lbl = max(0.01, price - max(min_step, 1.0 * atr15)), "现价 - 1.0×ATR(15m)"

    l2_cands = []
    if tf30.get("swing_low"):
        l2_cands.append((tf30["swing_low"] - 0.40 * atr30, "30m 结构低点 - 0.4ATR"))
    if tf1h.get("swing_low"):
        l2_cands.append((tf1h["swing_low"] - 0.35 * atr1h, "1h 波段低点 - 0.35ATR"))
    if tf1h.get("ema20") and tf1h["ema20"] < sl1_l:
        l2_cands.append((tf1h["ema20"] - 0.30 * atr1h, "1h EMA20 支撑位 - 缓冲"))
    valid_l2 = [x for x in l2_cands if x[0] <= sl1_l - min_step * 0.8 and x[0] > 0]
    if valid_l2:
        sl2_l, sl2_l_lbl = max(valid_l2, key=lambda x: x[0])
    else:
        sl2_l, sl2_l_lbl = max(0.01, sl1_l - max(min_step, 1.2 * atr30)), "30m 波动率防洗盘止损"

    l3_cands = []
    if tf4h.get("swing_low"):
        l3_cands.append((tf4h["swing_low"] - 0.30 * atr1h, "4h 趋势结构低点（破位彻底转空）"))
    if tf4h.get("ema20") and tf4h["ema20"] < sl2_l:
        l3_cands.append((tf4h["ema20"] - 0.40 * atr1h, "4h EMA20 趋势证伪线"))
    valid_l3 = [x for x in l3_cands if x[0] <= sl2_l - min_step * 0.8 and x[0] > 0]
    if valid_l3:
        sl3_l, sl3_l_lbl = max(valid_l3, key=lambda x: x[0])
    else:
        sl3_l, sl3_l_lbl = max(0.01, sl2_l - max(min_step, 1.5 * atr1h)), "1h/4h 趋势证伪硬底线"

    sl1_l = round(sl1_l, 2)
    sl2_l = round(max(0.01, min(sl2_l, sl1_l - 0.05)), 2)
    sl3_l = round(max(0.01, min(sl3_l, sl2_l - 0.05)), 2)

    # LONG honest TP1: nearest realistic structural resistance (4H/1D swing high or 1.25x daily ATR, capped at 1.8x ATR)
    l_cands = []
    if tf4h.get("swing_high") and tf4h["swing_high"] > price * 1.015:
        l_cands.append((tf4h["swing_high"], "4H结构前高"))
    if tf1d.get("swing_high") and tf1d["swing_high"] > price * 1.02:
        l_cands.append((tf1d["swing_high"], "1D波段前高"))
    l_valid = [x for x in l_cands if 0.75 * daily_atr <= (x[0] - price) <= 1.85 * daily_atr]
    if l_valid:
        long_tp_1, l_tp1_basis = min(l_valid, key=lambda x: x[0])
    else:
        long_tp_1 = price + 1.25 * daily_atr
        l_tp1_basis = "1.25×日ATR真实波幅"
    long_tp_1 = round(long_tp_1, 2)
    l_tp1_dist = max(0.01, long_tp_1 - price)
    long_tp_2 = round(price + min(3.2 * daily_atr, max(1.75 * l_tp1_dist, 2.35 * daily_atr)), 2)

    def pct(a, b):
        return round(abs(a - b) / price * 100.0, 2) if price > 0 else 0.0

    s_tp1_pct = pct(short_tp_1, price)
    s_tp2_pct = pct(short_tp_2, price)
    l_tp1_pct = pct(long_tp_1, price)
    l_tp2_pct = pct(long_tp_2, price)
    s_rr1 = round(s_tp1_pct / max(0.2, pct(sl2_s, price)), 1)
    l_rr1 = round(l_tp1_pct / max(0.2, pct(sl2_l, price)), 1)
    s_big_meat_ok = bool(s_tp1_pct >= 3.5 and daily_atr_pct >= 2.2)
    l_big_meat_ok = bool(l_tp1_pct >= 3.5 and daily_atr_pct >= 2.2)

    return {
        "SHORT": {
            "sl1": {"price": sl1_s, "pct": pct(sl1_s, price), "label": "紧止损 (超短线)", "reason": sl1_s_lbl},
            "sl2": {"price": sl2_s, "pct": pct(sl2_s, price), "label": "标准防洗盘止损", "reason": sl2_s_lbl},
            "sl3": {"price": sl3_s, "pct": pct(sl3_s, price), "label": "趋势彻底反转底线", "reason": sl3_s_lbl},
            "tp1": max(0.01, short_tp_1),
            "tp2": max(0.01, short_tp_2),
            "tp1_pct": s_tp1_pct,
            "tp2_pct": s_tp2_pct,
            "tp1_basis_zh": s_tp1_basis,
            "rr_tp1": s_rr1,
            "daily_atr_pct": daily_atr_pct,
            "big_meat_ok": s_big_meat_ok,
        },
        "LONG": {
            "sl1": {"price": sl1_l, "pct": pct(sl1_l, price), "label": "紧止损 (超短线)", "reason": sl1_l_lbl},
            "sl2": {"price": sl2_l, "pct": pct(sl2_l, price), "label": "标准防洗盘止损", "reason": sl2_l_lbl},
            "sl3": {"price": sl3_l, "pct": pct(sl3_l, price), "label": "趋势彻底破位底线", "reason": sl3_l_lbl},
            "tp1": long_tp_1,
            "tp2": long_tp_2,
            "tp1_pct": l_tp1_pct,
            "tp2_pct": l_tp2_pct,
            "tp1_basis_zh": l_tp1_basis,
            "rr_tp1": l_rr1,
            "daily_atr_pct": daily_atr_pct,
            "big_meat_ok": l_big_meat_ok,
        },
    }


def _compute_anchored_vwaps(bars_5m):
    """
    Brian Shannon / Martin Luk / Lance Breitstein 机构级三锚点 Anchored VWAP:
      1. avwap_swing_high: 从近 5 日最高点 K 线起算 → 做空反抽天花板（站上代表空头被套！）
      2. avwap_swing_low:  从近 5 日最低点 K 线起算 → 做多回踩地板（跌破代表多头被套！）
      3. avwap_prev_close: 从上一交易日收盘起算 → 昨收以来真实筹码平均成本线
    """
    if not bars_5m or len(bars_5m) < 10:
        return {}

    def vwap_from(start_idx):
        cpv = cv = 0.0
        for b in bars_5m[start_idx:]:
            tp = (b["h"] + b["l"] + b["c"]) / 3.0
            v = b["v"] if b["v"] > 0 else 1
            cpv += tp * v
            cv += v
        return round(cpv / cv, 2) if cv > 0 else round(bars_5m[-1]["c"], 2)

    hi_idx = max(range(len(bars_5m)), key=lambda idx: bars_5m[idx]["h"])
    lo_idx = min(range(len(bars_5m)), key=lambda idx: bars_5m[idx]["l"])

    # Previous trading day's last RTH bar (or last bar of previous date)
    dates = [datetime.datetime.fromtimestamp(b["t"], tz=ET).strftime("%Y-%m-%d") for b in bars_5m]
    latest_date = dates[-1]
    prev_indices = [idx for idx, d in enumerate(dates) if d < latest_date]
    prev_close_idx = prev_indices[-1] if prev_indices else 0

    return {
        "swing_high": vwap_from(hi_idx),
        "swing_high_anchor": round(bars_5m[hi_idx]["h"], 2),
        "swing_low": vwap_from(lo_idx),
        "swing_low_anchor": round(bars_5m[lo_idx]["l"], 2),
        "prev_close": vwap_from(prev_close_idx),
    }


def _compute_champion_analytics(price, bars_1d, bars_5m, tfs, ctx, stops, avwap):
    """
    5 大冠军策略模块综合引擎：
      1. Qullamaggie 20日 ADR% 弹性评级 + 1×ADR 止损宽度质检
      2. Oliver Kell 价格周期 8 阶段判定 (EMA 10 / 20)
      3. Goverdhan Gajjala 量价需求比 (涨放量/跌缩量 识别假跌洗盘)
      4. Martin Luk (2025 USIC +969.8%) 周线定势 + 15m AVWAP/EMA9-21 反抽精准做空/回踩做多
      5. Qullamaggie Episodic Pivot (EP) 跳空放量催化剂检测
    """
    # 1. Qullamaggie 20-day ADR%
    adr_bars = bars_1d[-20:] if bars_1d else []
    if adr_bars:
        adr20_pct = round(sum((b["h"] - b["l"]) / max(0.01, b["l"]) * 100.0 for b in adr_bars) / len(adr_bars), 2)
    else:
        adr20_pct = 3.0
    adr20_usd = round(price * adr20_pct / 100.0, 2) if price > 0 else 1.0

    if adr20_pct >= 5.0:
        adr_grade = "🔥 高弹性大肉股 (ADR ≥ 5%)"
    elif adr20_pct >= 3.5:
        adr_grade = "✅ 合格波段弹性 (3.5%–5%)"
    else:
        adr_grade = "⚠️ 弹性偏低 (<3.5% · 慎防蚊子腿)"

    # Audit SL1 & SL2 against Qullamaggie 1×ADR rule
    def grade_stop(sl_px):
        ratio = round(abs(sl_px - price) / max(0.01, adr20_usd), 2)
        if ratio <= 0.50:
            lbl = f"✅ 极紧 ({ratio}×ADR)"
        elif ratio <= 1.00:
            lbl = f"✅ 合格 ({ratio}×ADR)"
        else:
            lbl = f"⚠️ 偏宽 ({ratio}×ADR > 1×ADR)"
        return ratio, lbl

    for side in ("SHORT", "LONG"):
        for tier in ("sl1", "sl2", "sl3"):
            r_val, r_lbl = grade_stop(stops[side][tier]["price"])
            stops[side][tier]["adr_ratio"] = r_val
            stops[side][tier]["adr_grade"] = r_lbl

    # 2. Oliver Kell Cycle of Price Action (based on Daily EMA10 & EMA20 + ADR extension)
    tf1d = tfs["1D"]
    tf15 = tfs["15m"]
    tf1w = tfs["1W"]
    kell_phase = "BASE"
    kell_zh = "🟡 平台整理期（等待突破）"
    if tf1d.get("ready"):
        c_d = tf1d["close"]
        e10_d = tf1d["ema10"]
        e20_d = tf1d["ema20"]
        ext_adr = (c_d - e20_d) / max(0.01, adr20_usd)
        dist_e10_pct = abs(c_d - e10_d) / max(0.01, e10_d) * 100.0
        dist_e20_pct = abs(c_d - e20_d) / max(0.01, e20_d) * 100.0

        if ext_adr >= 2.2:
            kell_phase = "EXHAUSTION_UP"
            kell_zh = f"⚠️ 延伸耗尽 ({ext_adr:.1f}×ADR 偏离20EMA · 禁追高/分批落袋)"
        elif ext_adr <= -2.2:
            kell_phase = "EXHAUSTION_DOWN"
            kell_zh = f"⚠️ 暴跌耗尽 ({ext_adr:.1f}×ADR 偏离20EMA · 禁地板追空/防暴力反弹)"
        elif e10_d > e20_d and c_d >= e20_d:
            if dist_e10_pct <= 1.5 or dist_e20_pct <= 1.8:
                kell_phase = "EMA_CROSSBACK"
                kell_zh = "🎯 EMA Crossback（多头趋势回踩 10/20EMA 黄金买区）"
            elif tf1d["rvol"] >= 1.3 and tf1d["open"] <= e10_d and c_d > e10_d:
                kell_phase = "WEDGE_POP"
                kell_zh = "🔥 Wedge Pop（放量站上 10/20EMA 楔形启动）"
            else:
                kell_phase = "TREND_UP"
                kell_zh = "📈 多头趋势延续（沿 10/20EMA 持有）"
        elif e10_d < e20_d and c_d <= e20_d:
            if dist_e10_pct <= 1.5 or dist_e20_pct <= 1.8:
                kell_phase = "BEAR_CROSSBACK"
                kell_zh = "🎯 空头反抽均线区（10/20EMA 压制，观察收阴狙击空）"
            elif tf1d["rvol"] >= 1.3 and tf1d["open"] >= e20_d and c_d < e20_d:
                kell_phase = "REVERSAL_DOWN"
                kell_zh = "🔴 Reversal Down（放量跌破 10/20EMA 转弱）"
            else:
                kell_phase = "TREND_DOWN"
                kell_zh = "📉 空头趋势延续（受 10/20EMA 压制）"
        elif c_d > e10_d and c_d > e20_d:
            kell_phase = "WEDGE_POP"
            kell_zh = "🔥 Wedge Pop（重返 10/20EMA 上方启动观察）"

    # 3. Goverdhan Gajjala Volume-Price Demand Ratio (15m + 1D)
    vdr_15 = tf15.get("vol_demand_ratio", 1.0) if tf15.get("ready") else 1.0
    vdr_1d = tf1d.get("vol_demand_ratio", 1.0) if tf1d.get("ready") else 1.0
    if vdr_15 >= 1.35:
        vol_price_zh = f"🟢 需求占优（15m 涨量/跌量 {vdr_15}x · 回调缩量洗盘特征）"
    elif vdr_15 <= 0.72:
        vol_price_zh = f"🔴 抛压占优（15m 涨量/跌量 {vdr_15}x · 下跌放量/反抽无量）"
    else:
        vol_price_zh = f"🟡 量价均衡（15m 涨跌量比 {vdr_15}x · 日线 {vdr_1d}x）"

    # 4. Qullamaggie Episodic Pivot (EP) Catalyst Detector
    prev_close = bars_1d[-2]["c"] if len(bars_1d) >= 2 else price
    today_open = bars_1d[-1]["o"] if bars_1d else price
    gap_pct = round((today_open / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else 0.0
    rvol_1d = tf1d.get("rvol", 1.0) if tf1d.get("ready") else 1.0

    ep_status = None
    if gap_pct >= 5.0 and rvol_1d >= 1.6 and (not ctx.get("orb_high") or price >= ctx["orb_high"]):
        ep_status = {
            "type": "EP_LONG",
            "badge": f"🚀 Qullamaggie EP 多头催化剂 (跳空 +{gap_pct}% · 量能 {rvol_1d}x)",
            "detail": "重大利好/财报跳空放量突破 ORB High，止损守当日低点（≤1.5×ADR），可博弈多日主升波段！",
        }
    elif gap_pct <= -5.0 and rvol_1d >= 1.6 and (not ctx.get("orb_low") or price <= ctx["orb_low"]):
        ep_status = {
            "type": "EP_SHORT",
            "badge": f"☄️ EP 重大利空破位 (跳空 {gap_pct}% · 量能 {rvol_1d}x)",
            "detail": "利空跳空放量跌破 ORB Low，止损守当日高点，加速下跌时按 Martin Luk 规则分批落袋！",
        }

    # 5. Martin Luk (2025 USIC +969.8%) Sniper Setups (1W EMA9/21 + 15m AVWAP/EMA9-21 Rejection)
    setups = []
    if ep_status:
        setups.append(ep_status["badge"])

    av_hi = avwap.get("swing_high")
    av_lo = avwap.get("swing_low")
    w_bear = tf1w.get("ready") and tf1w["close"] < tf1w["ema9"] and tf1w["close"] < tf1w["ema21"] and tf1w["ema9_slope"] <= 0
    w_bull = tf1w.get("ready") and tf1w["close"] > tf1w["ema9"] and tf1w["close"] > tf1w["ema21"] and tf1w["ema9_slope"] >= 0

    if tf15.get("ready"):
        near_av_hi = av_hi and (abs(tf15["high"] - av_hi) / max(0.01, av_hi) <= 0.012 or tf15["high"] >= av_hi >= tf15["close"])
        near_e9_21_15 = abs(tf15["high"] - tf15["ema21"]) / max(0.01, tf15["ema21"]) <= 0.01
        bear_candle = tf15["close"] < tf15["open"]
        if (w_bear or (tf1d.get("score", 0) <= -15)) and (near_av_hi or near_e9_21_15) and bear_candle:
            setups.append("🎯 Martin Luk 反抽做空狙击（大周期偏空 + 15m 触及 AVWAP/EMA21 受阻收阴）")

        near_av_lo = av_lo and (abs(tf15["low"] - av_lo) / max(0.01, av_lo) <= 0.012 or tf15["low"] <= av_lo <= tf15["close"])
        near_sup_15 = abs(tf15["low"] - tf15["ema21"]) / max(0.01, tf15["ema21"]) <= 0.01
        bull_candle = tf15["close"] > tf15["open"]
        if (w_bull or (tf1d.get("score", 0) >= 15)) and (near_av_lo or near_sup_15) and bull_candle:
            setups.append("🎯 Martin Luk 回踩做多狙击（大周期多头 + 15m 回踩 AVWAP/EMA21 企稳收阳）")

    if kell_phase == "WEDGE_POP":
        setups.append("🔥 Oliver Kell 楔形突破启动 (Wedge Pop)")
    elif kell_phase == "EMA_CROSSBACK":
        setups.append("🎯 Oliver Kell 均线回踩买区 (10/20 EMA Crossback)")
    elif kell_phase == "BEAR_CROSSBACK":
        setups.append("🎯 Oliver Kell 空头反抽阻力区 (10/20 EMA 压制)")

    # Champion Position Management Playbook (Asymmetric Risk 0.5% + Tailored Long vs Short)
    trail_10 = tf1d.get("ema10") if tf1d.get("ready") else None
    trail_20 = tf1d.get("ema20") if tf1d.get("ready") else None
    mgmt = {
        "champ_risk_pct": 0.5,
        "long_rule": (
            f"Qullamaggie/Kell 做多法：单笔风险压至 0.5%，涨 3–5 日或 1.5R 先落袋 40%，"
            f"余仓沿日线 10EMA (${trail_10:.2f}) / 20EMA (${trail_20:.2f}) 追踪大波段。"
            if (trail_10 and trail_20)
            else "单笔风险 0.5%，盈利达 1.5R 先锁 40%，余仓沿 10/20 EMA 追踪。"
        ),
        "short_rule": (
            "Martin Luk 做空铁律：单笔风险 0.5%、止损锁死 ≤1×ADR（绝不扛单）；"
            "空单通常只拿日内至 2–3 天，加速下跌或触及 TD买7–9 / 暴跌耗尽区即分批止盈，严防报复性轧空！"
        ),
    }

    return {
        "avwap": avwap,
        "adr20_pct": adr20_pct,
        "adr20_usd": adr20_usd,
        "adr_grade": adr_grade,
        "gap_pct": gap_pct,
        "kell_phase": kell_phase,
        "kell_zh": kell_zh,
        "vol_demand_15m": vdr_15,
        "vol_demand_1d": vdr_1d,
        "vol_price_zh": vol_price_zh,
        "ep": ep_status,
        "setups": setups,
        "mgmt": mgmt,
    }


def _evaluate_reversal_radars(price, tfs, ctx, avwap=None, champion=None):
    """
    核心诊股器（融合 5 大冠军策略模块）：
    回答「买跌后有没有反弹迹象 / 还是已经确认往反方向暴涨？」
    同时对称回答「买涨后有没有见顶回调迹象 / 还是确认破位下跌？」
    """
    tf5, tf15, tf30, tf1h, tf4h, tf1d = (
        tfs["5m"], tfs["15m"], tfs["30m"], tfs["1h"], tfs["4h"], tfs["1D"]
    )
    avwap = avwap or {}
    champion = champion or {}
    vwap = ctx.get("vwap") or price
    orb_h = ctx.get("orb_high")
    orb_l = ctx.get("orb_low")
    av_hi = avwap.get("swing_high")
    av_lo = avwap.get("swing_low")

    # 1. SHORT HOLDER RADAR (防买跌被反弹/暴涨轧空)
    s_risk = 0
    s_reasons = []
    # A. Higher TF bullish trap!
    hi_bull = sum(1 for x in (tf1h, tf4h, tf1d) if x.get("ready") and x["score"] >= 12)
    if hi_bull >= 2:
        s_risk += 26
        s_reasons.append(f"大周期(1h/4h/1D)有 {hi_bull}/3 偏多，小心下跌只是回踩支撑后暴涨")
    elif hi_bull == 1 and tf4h.get("score", 0) >= 20:
        s_risk += 14
        s_reasons.append("4h 大结构仍偏多，追空空间受限")

    # B. Champion AVWAP Trap Check (Brian Shannon / Martin Luk)
    if av_hi and price > av_hi:
        s_risk += 20
        s_reasons.append(f"⚓ 价格已站上近5日波段高点 AVWAP (${av_hi:.2f})，空头筹码整体被套易触发轧空！")

    # C. Champion Gajjala Volume-Price Divergence (下跌缩量 = 卖盘枯竭)
    vdr_15 = champion.get("vol_demand_15m", 1.0)
    if vdr_15 >= 1.35:
        s_risk += 15
        s_reasons.append(f"📊 Gajjala 量价背离：15m 涨量/跌量达 {vdr_15}x（下跌缩量抛压枯竭），谨防反手拉升！")

    # D. Oliver Kell Exhaustion Down (暴跌耗尽禁追空)
    if champion.get("kell_phase") == "EXHAUSTION_DOWN":
        s_risk += 18
        s_reasons.append("⚠️ Oliver Kell 暴跌耗尽区（偏离日线 20EMA >2.2×ADR），地板追空极易吃暴力反弹！")

    # E. Exhaustion: TD Buy 7-9 or SKSD Oversold
    td_b_hit = [x["label"] + f" TD买{x['td_buy']}" for x in (tf5, tf15, tf30) if x.get("ready") and x["td_buy"] >= 7]
    if td_b_hit:
        s_risk += 20
        s_reasons.append(f"空头动能耗尽预警：{', '.join(td_b_hit)}，易触发报复性反弹")

    sk_gold_hit = [x["label"] for x in (tf5, tf15, tf30) if x.get("ready") and x["sksd_gold"]]
    sk_os_hit = [x["label"] for x in (tf5, tf15, tf30) if x.get("ready") and x["sk"] < 22]
    if sk_gold_hit:
        s_risk += 22
        s_reasons.append(f"SKSD 超卖金叉已现 ({'/'.join(sk_gold_hit)})，短线买盘进场")
    elif sk_os_hit:
        s_risk += 12
        s_reasons.append(f"SKSD 处于超卖区 ({'/'.join(sk_os_hit)} < 22)，切勿在地板追空")

    # F. Reclaimed VWAP / 15m EMA20 / ORB High
    if price > vwap and (tf5.get("ready") and tf5["close"] > tf5["ema20"]):
        s_risk += 16
        s_reasons.append(f"价格已站上 VWAP (${vwap:.2f}) 与 5m EMA20，空头压制失效")
    if tf15.get("ready") and tf15["close"] > tf15["ema20"] and tf15["rsmacd_slope"] > 2:
        s_risk += 14
        s_reasons.append("15m 收盘收回 EMA20 且 RSMACD 拐头向上")
    if orb_h and price > orb_h:
        s_risk += 14
        s_reasons.append(f"突破日内 ORB High (${orb_h:.2f})，多头主导盘面")

    # G. Confirmed Golden Radar ★ BUY or 15m/30m full bull flip
    buy_conf = [x["label"] for x in (tf5, tf15, tf30, tf1h) if x.get("ready") and x["buy_sig"]]
    if buy_conf:
        s_risk += 26
        s_reasons.append(f"黄金雷达已触发 ★BUY 放量买入确认 ({'/'.join(buy_conf)})")
    if tf15.get("score", 0) >= 20 and tf30.get("score", 0) >= 15:
        s_risk += 20
        s_reasons.append("15m 与 30m 同步转多，已不是小反弹而是持续向上走")

    s_risk = min(100, s_risk)
    if s_risk >= 65:
        s_level = "REVERSAL_CONFIRMED"
        s_badge = "🔴 确认往反方向上涨（立刻止损/禁追空）"
        s_action = "多周期已翻多或站上机构 AVWAP 成本线，不是假反抽而是真反转，绝不要幻想跌回，严格按 SL1/SL2 止损！"
    elif s_risk >= 32:
        s_level = "BOUNCE_WARN"
        s_badge = "🟡 出现反弹迹象（防轧空/收紧止损）"
        s_action = "短周期出现空头衰竭或缩量反抽信号：手里有空单请立刻下移止损至 SL1 或分批落袋，空仓者切勿地板追空！"
    else:
        s_level = "SAFE_TREND"
        s_badge = "🟢 暂无反弹迹象（空头趋势健康）"
        s_action = "价格受压于 AVWAP 与均线下方且未见超卖衰竭，可按 SL2 防洗盘止损顺势持有（加速跌时分批止盈）。"

    # 2. LONG HOLDER RADAR (对称：防买涨后见顶回落/破位下跌)
    l_risk = 0
    l_reasons = []
    hi_bear = sum(1 for x in (tf1h, tf4h, tf1d) if x.get("ready") and x["score"] <= -12)
    if hi_bear >= 2:
        l_risk += 26
        l_reasons.append(f"大周期(1h/4h/1D)有 {hi_bear}/3 偏空，警惕上涨只是弱势反抽诱多")
    elif hi_bear == 1 and tf4h.get("score", 0) <= -20:
        l_risk += 14
        l_reasons.append("4h 趋势偏空，上方抛压较重")

    if av_lo and price < av_lo:
        l_risk += 20
        l_reasons.append(f"⚓ 价格已跌破近5日波段低点 AVWAP (${av_lo:.2f})，多头筹码整体被套易引发抛售！")

    if vdr_15 <= 0.72:
        l_risk += 15
        l_reasons.append(f"📊 Gajjala 量价背离：15m 涨量/跌量仅 {vdr_15}x（上涨无量/下跌放量），警惕诱多出货！")

    if champion.get("kell_phase") == "EXHAUSTION_UP":
        l_risk += 18
        l_reasons.append("⚠️ Oliver Kell 延伸耗尽区（偏离日线 20EMA >2.2×ADR），切勿高位追涨，宜分批锁利！")

    td_s_hit = [x["label"] + f" TD卖{x['td_sell']}" for x in (tf5, tf15, tf30) if x.get("ready") and x["td_sell"] >= 7]
    if td_s_hit:
        l_risk += 20
        l_reasons.append(f"多头动能衰竭预警：{', '.join(td_s_hit)}，谨防冲高回落")

    sk_death_hit = [x["label"] for x in (tf5, tf15, tf30) if x.get("ready") and x["sksd_death"]]
    sk_ob_hit = [x["label"] for x in (tf5, tf15, tf30) if x.get("ready") and x["sk"] > 78]
    if sk_death_hit:
        l_risk += 22
        l_reasons.append(f"SKSD 超买死叉已现 ({'/'.join(sk_death_hit)})，短线获利盘涌出")
    elif sk_ob_hit:
        l_risk += 12
        l_reasons.append(f"SKSD 处于超买区 ({'/'.join(sk_ob_hit)} > 78)，不建议高位追涨")

    if price < vwap and (tf5.get("ready") and tf5["close"] < tf5["ema20"]):
        l_risk += 16
        l_reasons.append(f"价格已跌破 VWAP (${vwap:.2f}) 与 5m EMA20，短线支撑失守")
    if tf15.get("ready") and tf15["close"] < tf15["ema20"] and tf15["rsmacd_slope"] < -2:
        l_risk += 14
        l_reasons.append("15m 收盘失守 EMA20 且 RSMACD 拐头向下")
    if orb_l and price < orb_l:
        l_risk += 14
        l_reasons.append(f"跌破日内 ORB Low (${orb_l:.2f})，空头主导盘面")

    sell_conf = [x["label"] for x in (tf5, tf15, tf30, tf1h) if x.get("ready") and x["sell_sig"]]
    if sell_conf:
        l_risk += 26
        l_reasons.append(f"黄金雷达已触发 ★SELL 破位出清 ({'/'.join(sell_conf)})")
    if tf15.get("score", 0) <= -20 and tf30.get("score", 0) <= -15:
        l_risk += 20
        l_reasons.append("15m 与 30m 同步转空，已确认往反方向下跌")

    l_risk = min(100, l_risk)
    if l_risk >= 65:
        l_level = "REVERSAL_CONFIRMED"
        l_badge = "🔴 确认往反方向下跌（立刻止损/禁追多）"
        l_action = "多周期已破位翻空或失守 AVWAP 成本线，不是正常回踩而是真下跌，严格按 SL1/SL2 止损保护本金！"
    elif l_risk >= 32:
        l_level = "BOUNCE_WARN"
        l_badge = "🟡 出现见顶回落迹象（锁盈/收紧止损）"
        l_action = "短周期出现超买衰竭或上涨缩量迹象：多单请将止损上移至 SL1 锁利，切勿追高！"
    else:
        l_level = "SAFE_TREND"
        l_badge = "🟢 暂无见顶迹象（多头趋势健康）"
        l_action = "短中周期支撑与 AVWAP 完好，可按 SL2 止损持有并沿 10/20 EMA 追踪大波段。"

    return {
        "for_short": {
            "risk_score": s_risk,
            "level": s_level,
            "badge": s_badge,
            "action": s_action,
            "reasons": s_reasons or ["短中周期均受压制，暂未出现明显反弹信号"],
        },
        "for_long": {
            "risk_score": l_risk,
            "level": l_level,
            "badge": l_badge,
            "action": l_action,
            "reasons": l_reasons or ["短中周期均线多头支撑完好，暂未出现明显见顶信号"],
        },
    }


def _fmt_vol_human(v):
    v = float(v or 0)
    if v >= 1e9:
        return f"{v / 1e9:.2f}B"
    if v >= 1e6:
        return f"{v / 1e6:.2f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{int(round(v))}"


def _compute_volume_profile(bars_5m, bars_1d, orderbook_lv3=None):
    """
    计算:
      1. 日线量比 (今日成交量 / 近20日均量) 与今日成交股数
      2. 最新 5m K线「同时段相对量能」(对比过去数日同一 HH:MM ET 时段平均量，远比全天均量精准!)
      3. Moomoo LV3 前10档买卖盘口统计 (含买盘占比、买一/卖一)
    """
    daily_rvol = 1.0
    today_vol = 0
    if bars_1d:
        today_vol = int(bars_1d[-1].get("v") or 0)
        hist_v = [float(b.get("v") or 0) for b in bars_1d[-21:-1] if (b.get("v") or 0) > 0]
        if hist_v:
            daily_rvol = round(today_vol / (sum(hist_v) / len(hist_v)), 2)

    daily_rvol_lbl = "放量" if daily_rvol >= 1.5 else ("缩量" if daily_rvol <= 0.7 else "正常")

    # Time-of-Day 5m relative volume (same HH:MM ET across prior trading days)
    tod_5m_rvol = 1.0
    if bars_5m and len(bars_5m) >= 5:
        last_b = bars_5m[-1]
        last_dt = datetime.datetime.fromtimestamp(last_b["t"], tz=ET)
        last_date = last_dt.strftime("%Y-%m-%d")
        last_hm = last_dt.strftime("%H:%M")
        same_slot = []
        for b in bars_5m[:-1]:
            dt = datetime.datetime.fromtimestamp(b["t"], tz=ET)
            if dt.strftime("%Y-%m-%d") != last_date and dt.strftime("%H:%M") == last_hm and (b.get("v") or 0) > 0:
                same_slot.append(float(b["v"]))
        if same_slot and (last_b.get("v") or 0) > 0:
            tod_5m_rvol = round(float(last_b["v"]) / (sum(same_slot) / len(same_slot)), 1)
        else:
            prev_vs = [float(b.get("v") or 0) for b in bars_5m[-21:-1] if (b.get("v") or 0) > 0]
            if prev_vs and (last_b.get("v") or 0) > 0:
                tod_5m_rvol = round(float(last_b["v"]) / (sum(prev_vs) / len(prev_vs)), 1)

    tod_lbl = "放量" if tod_5m_rvol >= 1.3 else ("缩量" if tod_5m_rvol <= 0.7 else "正常")

    ob_summary = None
    if isinstance(orderbook_lv3, dict):
        bv = int(orderbook_lv3.get("bid_vol") or 0)
        av = int(orderbook_lv3.get("ask_vol") or 0)
        tot = bv + av
        buy_pct = int(round((bv / tot) * 100.0)) if tot > 0 else 50
        side_lbl = "买盘较强" if buy_pct >= 58 else ("卖盘较强" if buy_pct <= 42 else "多空均衡")
        b1 = orderbook_lv3.get("best_bid")
        a1 = orderbook_lv3.get("best_ask")
        b1_s = f"{b1:.2f}" if b1 else "-"
        a1_s = f"{a1:.2f}" if a1 else "-"
        lvls = int(orderbook_lv3.get("levels") or 10)
        ob_summary = (
            f"盘口前 {min(lvls, 10)} 档：买 {_fmt_vol_human(bv)} / 卖 {_fmt_vol_human(av)}，"
            f"买盘占 {buy_pct}%（{side_lbl}）；买一 {b1_s} / 卖一 {a1_s}"
        )

    return {
        "daily_rvol": daily_rvol,
        "daily_rvol_lbl": daily_rvol_lbl,
        "today_vol": today_vol,
        "today_vol_str": f"{_fmt_vol_human(today_vol)} 股",
        "tod_5m_rvol": tod_5m_rvol,
        "tod_5m_lbl": tod_lbl,
        "ob_summary": ob_summary,
    }


def _build_conflict_synthesis(price, tfs, stops, ctx=None):
    """
    🧭 综合冲突拆解（全周期联动：5m–30m 短线 × 1h/4h 波段 × 1D/1W 宏观大势 × 4h/1h 高危反转预警）：
      - 自动识别「1D/1W 大空头中的弱势反抽 + 4h 放量长上影/死叉见顶」陷阱，绝不误报“多头共振”！
      - 自动识别「短周期跌、大周期涨」与「顺大势但 4h 已现高危反转」情形，给出清晰的大周期防守位与行动建议。
    """
    s_short = sum(tfs[k].get("score", 0) for k in ("5m", "15m", "30m") if tfs[k].get("ready"))
    s_high = sum(tfs[k].get("score", 0) for k in ("1h", "4h") if tfs[k].get("ready"))
    tf1h = tfs.get("1h") or {}
    tf4h = tfs.get("4h") or {}
    tf1d = tfs.get("1D") or {}
    tf1w = tfs.get("1W") or {}

    s1d = tf1d.get("score", 0) if tf1d.get("ready") else 0
    s1w = tf1w.get("score", 0) if tf1w.get("ready") else 0
    macro_bear = (s1d <= -12 and s1w <= -12) or (s1d <= -22)
    macro_bull = (s1d >= 12 and s1w >= 12) or (s1d >= 22)

    h4_high_pullback = tf4h.get("rev_severity") == "HIGH" and tf4h.get("rev_side") == "PULLBACK"
    h4_high_bounce = tf4h.get("rev_severity") == "HIGH" and tf4h.get("rev_side") == "BOUNCE"
    h4_reasons = "；".join((tf4h.get("rev_reasons") or [])[:2])

    h1_hi = round((tf1h.get("swing_high") or stops["SHORT"]["sl2"]["price"]) + 0.20 * (tf1h.get("atr14") or 0), 2)
    h1_lo = round(max(0.01, (tf1h.get("swing_low") or stops["LONG"]["sl2"]["price"]) - 0.20 * (tf1h.get("atr14") or 0)), 2)
    h1_hi_pct = round(((h1_hi - price) / max(0.01, price)) * 100.0, 1)
    h1_lo_pct = round(((h1_lo - price) / max(0.01, price)) * 100.0, 1)

    vwap = (ctx or {}).get("vwap")
    below_vwap_note = f"（且现价仍在 VWAP ${vwap:.2f} 下方受压）" if (vwap and price < vwap * 0.996) else ""
    above_vwap_note = f"（且现价仍在 VWAP ${vwap:.2f} 上方托举）" if (vwap and price > vwap * 1.004) else ""

    # 1. Classic Intraday vs Mid-TF Conflict (5m–30m fighting 1h/4h)
    if s_short <= -20 and (s_high >= 15 or tf4h.get("score", 0) >= 18):
        if macro_bear:
            return (
                f"⚠️ 弱势反抽转弱（4h 虽曾偏多，但 1D/1W 大趋势偏空且 5m–30m 已转跌）："
                f"切勿抄底接多！盯紧 1h 支撑 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%），放量跌破即确认反抽结束、回归大空头。"
            )
        return (
            f"短周期在跌、大周期在涨：这时做空最容易被反弹打止损。"
            f"更稳妥是等小周期出现反弹迹象后，顺大周期找做多机会；"
            f"如果一定要做空，仓位要减小，止损放在 1h 结构高点之上 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%），而不是 5m 的近高点。"
        )
    if s_short >= 20 and (s_high <= -15 or tf4h.get("score", 0) <= -18):
        if macro_bull:
            return (
                f"短周期反弹修复、1D/1W 大趋势仍偏多（但 1h/4h 尚未翻多）："
                f"此时追空极易被大趋势拉爆，追多又嫌 4h 压制。建议等放量站稳 1h 压制 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%）再顺大势做多。"
            )
        return (
            f"短周期在涨、大周期在跌：这时追多极易买在弱势反抽高点被套。"
            f"更稳妥是等小周期出现滞涨/阴包阳或顶背离后，顺大周期找做空机会；"
            f"如果一定要抢反弹，仓位减半，止损放在 1h 结构低点之下 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%）。"
        )

    # 2. Mid/Short Bullish — MUST cross-check against 1D/1W Bear Macro & 4h High-Risk Reversal!
    if s_short >= 12 and s_high >= 15:
        if macro_bear and h4_high_pullback:
            return (
                f"⚠️ 弱势反抽见顶高危（5m–4h 虽偏多，但 1D/1W 仍处大空头，且 4h 刚现高危回落信号：{h4_reasons}）{below_vwap_note}："
                f"严禁在此追高做多！首选空仓观望，若放量跌破 1h 支撑 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%）即确认反抽结束、回归大空头。"
            )
        if macro_bear:
            return (
                f"⚠️ 逆日/周线大势反抽（5m–4h 偏多，但 1D/1W 仍处空头下跌趋势）{below_vwap_note}："
                f"属大空头里的反弹，严禁重仓追多！若放量跌破 1h 支撑 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%）说明反抽结束；"
                f"若轻仓短多必须严守 ${h1_lo:.2f} 止损并逢阻力分批落袋。"
            )
        if h4_high_pullback:
            return (
                f"🟡 多头趋势但 4h 已现高危见顶回落迹象（{h4_reasons}）：切勿在此追高！"
                f"持有多单请收紧止损至 1h 结构低点 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%），空仓等 15m/1h 缩量回踩企稳再接更稳。"
            )
        return (
            f"大小周期多头共振（1D/4h/1h 与短周期同向偏多）：严禁逆势摸顶做空。"
            f"以顺势回踩 15m/1h EMA20 企稳做多为主，防洗盘止损锚定 1h 结构低点 ${h1_lo:.2f}（{h1_lo_pct:+.1f}%）。"
        )

    # 3. Mid/Short Bearish — MUST cross-check against 1D/1W Bull Macro & 4h High-Risk Bounce!
    if s_short <= -12 and s_high <= -15:
        if macro_bull and h4_high_bounce:
            return (
                f"⚠️ 逆大势回调见底高危（5m–4h 虽偏空，但 1D/1W 仍处大多头，且 4h 刚现高危反弹信号：{h4_reasons}）{above_vwap_note}："
                f"严禁地板追空！若放量站上 1h 压制 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%）即确认回调结束、重回大上升趋势。"
            )
        if macro_bull:
            return (
                f"⚠️ 逆日/周线大势短空（5m–4h 偏空，但 1D/1W 仍处多头上升趋势）{above_vwap_note}："
                f"属牛市趋势里的回调，切忌地板重仓追空！若反抽站回 1h 压制 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%）空单立刻撤退，顺大势找回踩企稳买点更稳。"
            )
        if h4_high_bounce:
            return (
                f"🟡 空头趋势但 4h 已现高危反弹迹象（{h4_reasons}）：切勿地板追空！"
                f"持有空单请收紧止损至 1h 结构高点 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%），空仓等 15m/1h 缩量反抽受阻再空更稳。"
            )
        return (
            f"大小周期空头共振（1D/4h/1h 与短周期同向偏空）：严禁盲目抄底接飞刀。"
            f"以反抽受阻轻仓顺势看空为主，防洗盘止损锚定 1h 结构高点 ${h1_hi:.2f}（{h1_hi_pct:+.1f}%）。"
        )

    return (
        f"大小周期多空拉锯震荡：最容易「买跌就涨、买涨就跌」。"
        f"建议耐心空仓等待 15m/1h 放量站稳或跌破关键结构位后再动手（上方 1h 压制 ${h1_hi:.2f} / 下方 1h 支撑 ${h1_lo:.2f}）。"
    )


def _compute_causal_first_hit_prob(bars_1h, direction, sl_pct, tp1_pct, tp2_pct, horizon_bars=32):
    """
    100% 真实历史因果概率（零编造！改良参考 Bot 的 4 小时过短缺陷）：
    用过去 ~45 个交易日的真实 1h K线，按 3–5 个交易日（32 根 1h 有效 K线）波段窗口，
    严格因果统计在未先触及 SL 的前提下，先到达 TP1 与 TP2 的真实历史比例及样本笔数 n。
    """
    if not bars_1h or len(bars_1h) < horizon_bars + 25 or sl_pct <= 0 or tp1_pct <= 0:
        return None
    closes = [b["c"] for b in bars_1h]
    e20 = _ema(closes, 20)
    n_total = len(bars_1h)
    sample = tp1_hits = tp2_hits = dir_wins = 0
    step = 2  # Sample every 2h to avoid hyper-overlapping duplicates while keeping rich sample n
    for k in range(20, n_total - horizon_bars, step):
        ek = e20[k]
        if ek is None:
            continue
        c = closes[k]
        # Filter to similar directional regime (above/below 1h EMA20)
        if direction == "LONG" and c < ek * 0.995:
            continue
        if direction == "SHORT" and c > ek * 1.005:
            continue
        sample += 1
        sl_p = c * (1.0 - sl_pct / 100.0) if direction == "LONG" else c * (1.0 + sl_pct / 100.0)
        tp1_p = c * (1.0 + tp1_pct / 100.0) if direction == "LONG" else c * (1.0 - tp1_pct / 100.0)
        tp2_p = c * (1.0 + tp2_pct / 100.0) if direction == "LONG" else c * (1.0 - tp2_pct / 100.0)

        h1 = h2 = False
        stopped = False
        for m in range(k + 1, min(k + 1 + horizon_bars, n_total)):
            bm = bars_1h[m]
            if direction == "LONG":
                # Conservative: SL checked before TP on the same bar
                if bm["l"] <= sl_p:
                    stopped = True
                    break
                if bm["h"] >= tp1_p:
                    h1 = True
                if bm["h"] >= tp2_p:
                    h2 = True
                    break
            else:
                if bm["h"] >= sl_p:
                    stopped = True
                    break
                if bm["l"] <= tp1_p:
                    h1 = True
                if bm["l"] <= tp2_p:
                    h2 = True
                    break
        if h1:
            tp1_hits += 1
        if h2:
            tp2_hits += 1
        end_c = closes[min(k + horizon_bars, n_total - 1)]
        if (direction == "LONG" and end_c > c) or (direction == "SHORT" and end_c < c):
            dir_wins += 1

    if sample < 5:
        return None
    return {
        "sample_n": sample,
        "tp1_prob": int(round((tp1_hits / sample) * 100.0)),
        "tp2_prob": int(round((tp2_hits / sample) * 100.0)),
        "dir_acc": int(round((dir_wins / sample) * 100.0)),
        "window_zh": "3–5个交易日",
    }


def _build_mtf_trade_plan(
    price, tfs, bars_1h, bars_1d, stops, vol_profile, equity=50000.0, risk_pct=1.0, stage_info=None, chip_info=None
):
    """
    🎯 交易计划（方向看 4h/1h，入场看 15m）+ 4 项硬检核 ✅/❌ + 中间阻力路障预警 + 口径 C+ 呼吸止损 + 真实历史先到概率。
    坚持零虚标原则：不满足条件敢直接给「⛔ 现在不做」，真实空间 < 3.5% 如实提示不画饼！
    """
    tf4h = tfs.get("4h") or {}
    tf1h = tfs.get("1h") or {}
    tf15 = tfs.get("15m") or {}
    s4 = tf4h.get("score", 0)
    s1 = tf1h.get("score", 0)
    s15 = tf15.get("score", 0)

    has_4h_dir = abs(s4) >= 12
    plan_dir = "LONG" if s4 >= 12 else ("SHORT" if s4 <= -12 else ("LONG" if s1 >= 12 else ("SHORT" if s1 <= -12 else "NONE")))
    h1_aligned = (plan_dir == "LONG" and s1 >= 12) or (plan_dir == "SHORT" and s1 <= -12)
    m15_aligned = (plan_dir == "LONG" and s15 >= 12) or (plan_dir == "SHORT" and s15 <= -12)
    vol_ok = (vol_profile.get("tod_5m_rvol", 0) >= 1.0) or ((tf15.get("rvol") or 0) >= 1.0)

    # Check if live price has already breached 15m invalidation in plan_dir
    m15_inval = tf15.get("inval_price")
    m15_breached_plan = False
    if plan_dir == "LONG" and m15_inval and tf15.get("inval_side") == "LONG" and price < m15_inval:
        m15_breached_plan = True
    elif plan_dir == "SHORT" and m15_inval and tf15.get("inval_side") == "SHORT" and price > m15_inval:
        m15_breached_plan = True

    checks = [
        {"label": "4h 有方向", "ok": bool(has_4h_dir)},
        {"label": "1h 同向", "ok": bool(h1_aligned)},
        {"label": "15m 回调结束", "ok": bool(m15_aligned and not m15_breached_plan)},
        {"label": "量能不低于平均", "ok": bool(vol_ok)},
    ]
    pass_cnt = sum(1 for c in checks if c["ok"])

    # Determine honest NO_TRADE vs WAIT_PULLBACK vs READY
    if plan_dir == "NONE" or (not has_4h_dir and not h1_aligned):
        return {
            "status": "NO_TRADE",
            "status_zh": "⛔ 现在不做：4h 与 1h 均无明确单边方向（多空震荡），空仓等待结构突破再看。",
            "direction": "NONE",
            "checks": checks,
            "confidence_zh": "低",
        }
    if has_4h_dir and not h1_aligned:
        d_zh = "偏多" if plan_dir == "LONG" else "偏空"
        return {
            "status": "NO_TRADE",
            "status_zh": f"⛔ 现在不做：4h 虽{d_zh}，但 1h 尚未同向共振（大小周期打架），等 1h 走顺后再看。",
            "direction": plan_dir,
            "checks": checks,
            "confidence_zh": "低",
        }
    if m15_breached_plan:
        d_zh = "偏多" if plan_dir == "LONG" else "偏空"
        side_zh = "做多" if plan_dir == "LONG" else "做空"
        return {
            "status": "NO_TRADE",
            "status_zh": f"⛔ 现在不做：大方向{d_zh}，但现价 ${price:.2f} 已越过 15m {side_zh}失效位 ${m15_inval:.2f}，等 15m 重新站稳再看。",
            "direction": plan_dir,
            "checks": checks,
            "confidence_zh": "低",
        }

    st = stops[plan_dir]
    tf1d = tfs.get("1D") or {}
    d_atr = tf1d.get("atr14") or (price * 0.03)
    # Match SL horizon to swing TP1 (use 4h/SL3 or >= 0.70×Daily ATR so a 0.9% 15m stop isn't paired with a 7% swing target!)
    base_sl = st["sl3"]["price"]
    max_swing_r = min(price * 0.068, 1.15 * d_atr)
    min_swing_r = min(max_swing_r, max(price * 0.018, 0.70 * d_atr))
    raw_r = abs(price - base_sl)
    r_val = max(min_swing_r, min(raw_r, max_swing_r))
    sl_price = round((price - r_val) if plan_dir == "LONG" else (price + r_val), 2)
    sl_pct = round((r_val / max(0.01, price)) * 100.0, 2)

    # Honest structural TP1 (also respect 1D resistance/invalidation wall if counter-1D!)
    tp1_price = st["tp1"]
    tp1_basis = st.get("tp1_basis_zh", "")
    d_score = tf1d.get("score", 0)
    counter_1d = (plan_dir == "LONG" and d_score <= -12) or (plan_dir == "SHORT" and d_score >= 12)
    if counter_1d and tf1d.get("inval_price"):
        d_wall = float(tf1d["inval_price"])
        if plan_dir == "LONG" and price * 1.015 < d_wall < tp1_price:
            tp1_price = round(d_wall, 2)
            tp1_basis = f"1D 空头结构阻力 (${d_wall:.2f})"
        elif plan_dir == "SHORT" and tp1_price < d_wall < price * 0.985:
            tp1_price = round(d_wall, 2)
            tp1_basis = f"1D 多头结构支撑 (${d_wall:.2f})"

    tp1_dist = max(0.05, abs(tp1_price - price))
    tp1_pct = round((tp1_dist / max(0.01, price)) * 100.0, 2)
    tp2_price = st["tp2"]
    if abs(tp2_price - price) < tp1_dist * 1.4:
        tp2_price = round((price + tp1_dist * 1.75) if plan_dir == "LONG" else max(0.01, price - tp1_dist * 1.75), 2)
    tp2_pct = round((abs(tp2_price - price) / max(0.01, price)) * 100.0, 2)
    tp1_rr = round(tp1_dist / max(0.01, r_val), 1)
    tp2_rr = round(abs(tp2_price - price) / max(0.01, r_val), 1)
    breathe_sl = round((price - 0.25 * r_val) if plan_dir == "LONG" else (price + 0.25 * r_val), 2)

    # Intermediate Obstacle Detection (real swing high/low strictly between entry and TP1!)
    obstacle_zh = None
    obs_cands = []
    if plan_dir == "LONG":
        for k_tf in ("1h", "4h"):
            sh = (tfs.get(k_tf) or {}).get("swing_high")
            if sh and price * 1.006 < sh < tp1_price * 0.992:
                obs_cands.append((sh, f"{k_tf} 前高阻力"))
        if bars_1d and len(bars_1d) >= 5:
            hi5 = max(b["h"] for b in bars_1d[-5:])
            if price * 1.006 < hi5 < tp1_price * 0.992:
                obs_cands.append((hi5, "5日高点阻力"))
        if obs_cands:
            op, olbl = min(obs_cands, key=lambda x: x[0])
            op_pct = round(((op - price) / price) * 100.0, 1)
            obstacle_zh = f"注意：到 TP1 之前还有{olbl} ${op:.2f}（+{op_pct}%），可能先在这里卡一下"
    else:
        for k_tf in ("1h", "4h"):
            sl_w = (tfs.get(k_tf) or {}).get("swing_low")
            if sl_w and tp1_price * 1.008 < sl_w < price * 0.994:
                obs_cands.append((sl_w, f"{k_tf} 前低支撑"))
        if bars_1d and len(bars_1d) >= 5:
            lo5 = min(b["l"] for b in bars_1d[-5:])
            if tp1_price * 1.008 < lo5 < price * 0.994:
                obs_cands.append((lo5, "5日低点支撑"))
        if obs_cands:
            op, olbl = max(obs_cands, key=lambda x: x[0])
            op_pct = round(((price - op) / price) * 100.0, 1)
            obstacle_zh = f"注意：到 TP1 之前还有{olbl} ${op:.2f}（-{op_pct}%），可能先在这里卡一下"

    # Real causal 3-5D first-hit probability on 1h history (matched to swing SL & TP1!)
    hist_prob = _compute_causal_first_hit_prob(bars_1h, plan_dir, sl_pct, tp1_pct, tp2_pct, horizon_bars=32)

    # Account sizing: enforce forced 0.5x half-position on Stage 4 counter-trend LONG or counter-1D/Stage-2 SHORT!
    stage_code = (stage_info or {}).get("stage")
    stage4_counter_long = bool(plan_dir == "LONG" and stage_code == "STAGE_4")
    stage2_counter_short = bool(plan_dir == "SHORT" and stage_code == "STAGE_2")
    is_counter_macro = bool(counter_1d or stage4_counter_long or stage2_counter_short)

    eff_risk_pct = round(float(risk_pct) * (0.5 if is_counter_macro else 1.0), 2)
    risk_usd = round(float(equity) * (eff_risk_pct / 100.0), 0)
    qty = int(math.floor(risk_usd / max(0.01, r_val)))

    stage4_half_note = None
    if stage4_counter_long:
        stage4_half_note = "🚨 Stage 4 逆势强制半仓 (0.5×)：最长持有 ≤ 5 个交易日，冲到 1.5R–2R 分批清仓、绝不留长尾仓！"
    elif stage2_counter_short:
        stage4_half_note = "🚨 Stage 2 逆势短空强制半仓 (0.5×)：快进快出，止损绝不扛单！"

    chip_warnings = []
    if isinstance(chip_info, dict):
        si_v = chip_info.get("si_pct")
        dtc_v = chip_info.get("dtc")
        if plan_dir == "SHORT" and si_v is not None and si_v >= 25.0:
            dtc_s = f" · DTC {dtc_v:.1f}天" if dtc_v else ""
            chip_warnings.append(f"⚠️ 高空头比例（SI% {si_v:.1f}%{dtc_s}），严防空头踩踏轧空，切忌地板追空！")

    has_1h_exhaust = (plan_dir == "LONG" and (tf1h.get("td_sell", 0) >= 8 or tf1h.get("sk", 50) >= 85 or tf1h.get("has_reversal_sign"))) or (
        plan_dir == "SHORT" and (tf1h.get("td_buy", 0) >= 8 or tf1h.get("sk", 50) <= 15 or tf1h.get("has_reversal_sign"))
    )
    has_4h_high_rev = (
        tf4h.get("rev_severity") == "HIGH"
        and ((plan_dir == "LONG" and tf4h.get("rev_side") == "PULLBACK") or (plan_dir == "SHORT" and tf4h.get("rev_side") == "BOUNCE"))
    )
    low_hist_acc = bool(hist_prob and hist_prob.get("sample_n", 0) >= 20 and hist_prob.get("dir_acc", 50) < 45)

    if not st.get("big_meat_ok", True) or tp1_pct < 3.5:
        status = "NO_TRADE"
        status_zh = f"⛔ 空间不足不建议做大肉单：真实结构 TP1 仅 +{tp1_pct:.1f}%（低于 3.5% 门槛，如实展示不虚标）。"
        conf_zh = "低（空间不足）"
    elif is_counter_macro and (has_4h_high_rev or low_hist_acc):
        status = "NO_TRADE"
        extra_why = []
        if has_4h_high_rev:
            extra_why.append("4h 已现高危反转信号")
        if low_hist_acc:
            extra_why.append(f"近45日同类方向胜率仅 {hist_prob['dir_acc']}%")
        act_zh = "做多追反弹" if plan_dir == "LONG" else "地板追空"
        macro_lbl = "Stage 4 大空头" if stage4_counter_long else ("Stage 2 大多头" if stage2_counter_short else "1D 反方向趋势")
        status_zh = f"⛔ 现在不做（逆大势高危）：仍处 {macro_lbl} 且{'、'.join(extra_why)}，严禁{act_zh}，建议空仓观望或等顺大势破位信号。"
        conf_zh = "极低（逆大势高危）"
    elif stage4_counter_long:
        status = "WAIT_PULLBACK"
        status_zh = "⚠️ Stage 4 逆势反抽（强制半仓 0.5×）：仅限快进快出 ≤ 5 交易日，到 1.5R–2R 分批清仓不留长尾"
        conf_zh = "低（Stage 4 逆势半仓）"
    elif counter_1d:
        status = "WAIT_PULLBACK"
        status_zh = "⚠️ 逆日线大势反弹/反抽（强制半仓 0.5×）：1D 仍处反方向趋势，严禁重仓追单"
        conf_zh = "低（逆日线）"
    elif has_4h_high_rev:
        status = "WAIT_PULLBACK"
        if plan_dir == "SHORT":
            status_zh = "⏳ 4h 已现高危反弹信号：切勿地板追空，等反抽受阻确认再空更稳"
        else:
            status_zh = "⏳ 4h 已现高危见顶回落信号：切勿追高，等 15m/1h 缩量回踩企稳再接更稳"
        conf_zh = "中（4h 见顶/底预警）"
    elif has_1h_exhaust:
        status = "WAIT_PULLBACK"
        if plan_dir == "SHORT":
            status_zh = "⏳ 短中周期已现超卖/反弹预警：勿地板追空，等 15m/1h 缩量反抽受阻再空更稳"
        else:
            status_zh = "⏳ 短中周期已现见顶/超买预警：勿追高，等 15m/1h 缩量回踩企稳再接更稳"
        conf_zh = "中"
    elif m15_aligned:
        status = "READY"
        status_zh = "✅ 多周期共振已就绪：可按口径 C+ 计划执行（到达 TP1 先锁 40% 推呼吸止损）"
        conf_zh = "高" if pass_cnt == 4 else "中"
    else:
        status = "WAIT_PULLBACK"
        if plan_dir == "SHORT":
            status_zh = "⏳ 15m 还在反抽：现价最多极轻仓试探，等 15m 受阻转跌再加仓更稳"
        else:
            status_zh = "⏳ 15m 还在回调：现价最多极轻仓试探，等 15m 转回上涨再加仓更稳"
        conf_zh = "中"

    return {
        "status": status,
        "status_zh": status_zh,
        "direction": plan_dir,
        "dir_zh": "做多" if plan_dir == "LONG" else "做空",
        "confidence_zh": conf_zh,
        "checks": checks,
        "entry": round(price, 2),
        "sl": sl_price,
        "sl_pct": sl_pct,
        "r_val": round(r_val, 2),
        "breathe_sl": breathe_sl,
        "tp1": tp1_price,
        "tp1_pct": tp1_pct,
        "tp1_rr": tp1_rr,
        "tp1_basis_zh": tp1_basis,
        "tp2": tp2_price,
        "tp2_pct": tp2_pct,
        "tp2_rr": tp2_rr,
        "big_meat_ok": bool(st.get("big_meat_ok", True) and tp1_pct >= 3.5),
        "counter_1d": is_counter_macro,
        "stage4_counter_long": stage4_counter_long,
        "stage4_half_note": stage4_half_note,
        "chip_warnings": chip_warnings,
        "obstacle_zh": obstacle_zh,
        "hist_prob": hist_prob,
        "qty": qty,
        "equity": float(equity),
        "risk_pct": eff_risk_pct,
    }


def _detect_squeeze_coil(bars_15m, bars_5m, tfs):
    """
    4 维波动压缩蓄力箱体检测器（Minervini VCP × Bollinger Band Squeeze × Weinstein Box）：
      1. 波动收缩：当前 ATR14 < 0.85 × 近20根均ATR
      2. 布林带收窄：当前 20周期 BB宽度 处于近 40 根最低 30% 分位（或 <= 0.82×中位数）
      3. 区间压缩：近 8 根 K 线高低点箱体宽度 <= max(1.5%, 1.8×ATR%) 且 <= 2.5%
      4. 均线黏合：EMA9 / EMA20 / (EMA50) 极差 <= max(0.8%, 0.75×ATR%)
    """
    bars = bars_15m if (bars_15m and len(bars_15m) >= 24) else (bars_5m if (bars_5m and len(bars_5m) >= 24) else [])
    if len(bars) < 24:
        return {"score": 0, "total": 4, "ready": False, "matched": []}

    closes = [b["c"] for b in bars]
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    n = len(bars)
    c = closes[-1]
    if c <= 0:
        return {"score": 0, "total": 4, "ready": False, "matched": []}

    atr_arr = _rma_atr(bars, 14)
    atr_now = atr_arr[-1] or (c * 0.005)
    atr_pct = atr_now / c

    matched = []

    # 1. 波动收缩 (ATR Contraction)
    atr_win = [a for a in atr_arr[-20:] if a is not None and a > 0]
    if atr_win:
        atr_avg = sum(atr_win) / len(atr_win)
        if atr_now <= atr_avg * 0.85:
            matched.append("波动收缩")

    # 2. 布林带收窄 (Bollinger Band Width Squeeze)
    sma20 = _sma(closes, 20)
    bbw_list = []
    for idx in range(max(19, n - 40), n):
        m = sma20[idx]
        if not m or m <= 0:
            continue
        sl = closes[idx - 19 : idx + 1]
        var = sum((x - m) ** 2 for x in sl) / 20.0
        sd = math.sqrt(max(0.0, var))
        bbw_list.append((4.0 * sd) / m)
    if len(bbw_list) >= 10:
        cur_bbw = bbw_list[-1]
        sorted_bbw = sorted(bbw_list)
        p30 = sorted_bbw[max(0, int(len(sorted_bbw) * 0.30) - 1)]
        med = sorted_bbw[len(sorted_bbw) // 2]
        if cur_bbw <= p30 or cur_bbw <= med * 0.82:
            matched.append("布林带收窄")

    # 3. 区间压缩 (Tight Consolidation Box over last 8 bars)
    box_bars = bars[-8:]
    box_hi = max(b["h"] for b in box_bars)
    box_lo = min(b["l"] for b in box_bars)
    box_width = (box_hi - box_lo) / c
    if 0.001 <= box_width <= min(0.025, max(0.015, 1.8 * atr_pct)):
        matched.append("区间压缩")

    # 4. 均线黏合 (EMA Convergence)
    e9 = _ema(closes, 9)[-1] or c
    e20 = _ema(closes, 20)[-1] or c
    ma_vals = [e9, e20]
    if n >= 50:
        e50 = _ema(closes, 50)[-1]
        if e50:
            ma_vals.append(e50)
    ma_spread = (max(ma_vals) - min(ma_vals)) / c
    if ma_spread <= max(0.008, 0.75 * atr_pct):
        matched.append("均线黏合")

    # Directional bias from 4h / 1h higher-TF momentum
    s4 = (tfs.get("4h") or {}).get("score", 0)
    s1 = (tfs.get("1h") or {}).get("score", 0)
    bias_score = s4 * 0.55 + s1 * 0.45
    if bias_score >= 12:
        bias_dir, bias_zh = "UP", "偏向上方"
    elif bias_score <= -12:
        bias_dir, bias_zh = "DOWN", "偏向下方"
    else:
        bias_dir, bias_zh = "NEUTRAL", "方向待定"

    score = len(matched)
    return {
        "score": score,
        "total": 4,
        "ready": score >= 3,
        "matched": matched,
        "box_low": round(box_lo, 2),
        "box_high": round(box_hi, 2),
        "box_width_pct": round(box_width * 100.0, 1),
        "bias_dir": bias_dir,
        "bias_zh": bias_zh,
    }


# ================= Options Wall / Max Pain / DTE / Short Interest (SI%) + Stage 4 =================
_YAHOO_CRUMB_LOCK = threading.Lock()
_YAHOO_OPENER = None
_YAHOO_CRUMB = ""
_YAHOO_CRUMB_TS = 0.0
_CHIP_CACHE = {}  # sym -> (ts, dict)
_CHIP_CACHE_LOCK = threading.Lock()


def _get_yahoo_crumb_cached(force_refresh=False):
    """Thread-safe 30-minute cached Yahoo Finance cookie opener + crumb."""
    global _YAHOO_OPENER, _YAHOO_CRUMB, _YAHOO_CRUMB_TS
    now = time.time()
    with _YAHOO_CRUMB_LOCK:
        if not force_refresh and _YAHOO_OPENER is not None and _YAHOO_CRUMB and (now - _YAHOO_CRUMB_TS) < 1800.0:
            return _YAHOO_OPENER, _YAHOO_CRUMB
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        opener.addheaders = [("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36")]
        crumb = ""
        try:
            try:
                opener.open("https://fc.yahoo.com", timeout=5)
            except Exception:
                pass
            crumb = opener.open("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=5).read().decode().strip()
        except Exception:
            crumb = ""
        _YAHOO_OPENER = opener
        _YAHOO_CRUMB = crumb
        _YAHOO_CRUMB_TS = now
        return opener, crumb


def fetch_options_and_short_chips(symbol, spot=None, ttl_sec=900):
    """
    Fetch real-time Options Call/Put Wall, Max Pain, DTE, Short Interest (SI%), DTC & Beta
    via Yahoo Finance v7/options + v10/quoteSummary (zero API key, 15-min per-symbol cache).
    """
    sym = str(symbol or "").strip().upper()
    if not sym or sym.startswith("^") or "=" in sym:
        return {}
    now = time.time()
    with _CHIP_CACHE_LOCK:
        cached = _CHIP_CACHE.get(sym)
        if cached and (now - cached[0]) < ttl_sec:
            return dict(cached[1])

    opener, crumb = _get_yahoo_crumb_cached()
    if not crumb or opener is None:
        return {}

    out = {
        "expiry": None,
        "dte": None,
        "call_wall": None,
        "put_wall": None,
        "max_pain": None,
        "pc_oi_ratio": None,
        "net_gex_m": None,
        "si_pct": None,
        "dtc": None,
        "beta": None,
    }

    # 1. Options chain: Call Wall / Put Wall / Max Pain / DTE
    try:
        opt_url = f"https://query1.finance.yahoo.com/v7/finance/options/{urllib.parse.quote(sym)}?crumb={urllib.parse.quote(crumb)}"
        raw_opt = json.loads(opener.open(opt_url, timeout=6).read().decode())
        res_list = (raw_opt.get("optionChain") or {}).get("result") or []
        if res_list and res_list[0].get("options"):
            q_spot = float(((res_list[0].get("quote") or {}).get("regularMarketPrice")) or 0)
            ref_spot = float(spot or q_spot or 0)
            opt_blk = res_list[0]["options"][0]
            exp_ts = opt_blk.get("expirationDate") or 0
            calls = opt_blk.get("calls") or []
            puts = opt_blk.get("puts") or []
            if exp_ts:
                exp_dt_obj = datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc).date()
                today_et = datetime.datetime.now(tz=ET).date()
                out["expiry"] = exp_dt_obj.strftime("%Y-%m-%d")
                out["dte"] = max(0, (exp_dt_obj - today_et).days)
            if ref_spot > 0 and (calls or puts):
                lo_s, hi_s = ref_spot * 0.70, ref_spot * 1.30
                c_oi = {}
                p_oi = {}
                tot_c = tot_p = 0
                for c in calls:
                    k = float(c.get("strike") or 0)
                    oi = int(c.get("openInterest") or 0)
                    if k > 0:
                        tot_c += oi
                        if lo_s <= k <= hi_s:
                            c_oi[k] = c_oi.get(k, 0) + oi
                for p in puts:
                    k = float(p.get("strike") or 0)
                    oi = int(p.get("openInterest") or 0)
                    if k > 0:
                        tot_p += oi
                        if lo_s <= k <= hi_s:
                            p_oi[k] = p_oi.get(k, 0) + oi
                above_c = [(k, oi) for k, oi in c_oi.items() if k >= ref_spot * 0.98 and oi > 0]
                below_p = [(k, oi) for k, oi in p_oi.items() if k <= ref_spot * 1.02 and oi > 0]
                if above_c:
                    out["call_wall"] = round(max(above_c, key=lambda x: x[1])[0], 2)
                if below_p:
                    out["put_wall"] = round(max(below_p, key=lambda x: x[1])[0], 2)
                strikes = sorted(set(c_oi.keys()) | set(p_oi.keys()))
                if strikes:
                    best_pain = float("inf")
                    mp = None
                    for tk in strikes:
                        pain = sum(oi * max(0.0, tk - k) for k, oi in c_oi.items()) + sum(
                            oi * max(0.0, k - tk) for k, oi in p_oi.items()
                        )
                        if pain < best_pain:
                            best_pain = pain
                            mp = tk
                    if mp is not None:
                        out["max_pain"] = round(mp, 2)
                out["pc_oi_ratio"] = round(tot_p / max(tot_c, 1), 2)
    except Exception:
        pass

    # 2. Short Interest (SI%), Days to Cover (DTC) & Beta via defaultKeyStatistics
    try:
        ks_url = (
            f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}"
            f"?modules=defaultKeyStatistics&crumb={urllib.parse.quote(crumb)}"
        )
        raw_ks = json.loads(opener.open(ks_url, timeout=6).read().decode())
        ks_res = (raw_ks.get("quoteSummary") or {}).get("result") or []
        if ks_res:
            ks = ks_res[0].get("defaultKeyStatistics") or {}
            si_raw = (ks.get("shortPercentOfFloat") or {}).get("raw")
            dtc_raw = (ks.get("shortRatio") or {}).get("raw")
            beta_raw = (ks.get("beta") or {}).get("raw")
            if si_raw is not None and 0 <= float(si_raw) <= 3.0:
                out["si_pct"] = round(float(si_raw) * 100.0, 1)
            if dtc_raw is not None and float(dtc_raw) >= 0:
                out["dtc"] = round(float(dtc_raw), 1)
            if beta_raw is not None:
                out["beta"] = round(float(beta_raw), 2)
    except Exception:
        pass

    with _CHIP_CACHE_LOCK:
        _CHIP_CACHE[sym] = (now, dict(out))
    return out


def _enrich_chip_with_spot(chip_raw, price):
    """Overlay live spot price onto cached options/short chip data to compute real-time breakout & pin flags."""
    c = dict(chip_raw or {})
    cw = c.get("call_wall")
    pw = c.get("put_wall")
    mp = c.get("max_pain")
    dte = c.get("dte")
    si = c.get("si_pct")
    dtc = c.get("dtc")

    wall_state = ""
    if price and price > 0:
        if cw and price > cw * 1.001:
            wall_state = f"⚡ 已站上 Call 墙 ${cw:.2f}（防做市商买股逼空）"
        elif pw and price < pw * 0.999:
            wall_state = f"🔴 已跌破 Put 墙 ${pw:.2f}（防做市商砸盘加速）"
        elif cw and abs(cw - price) / price <= 0.015:
            wall_state = f"⚠️ 紧贴 Call 墙阻力 ${cw:.2f}"
        elif pw and abs(price - pw) / price <= 0.015:
            wall_state = f"🛡️ 贴近 Put 墙支撑 ${pw:.2f}"

    pin_note = None
    if dte is not None and dte <= 2 and mp and price and price > 0:
        dist_mp = abs(price - mp) / price
        if dist_mp <= 0.08:
            pin_note = f"⚠️ 临近到期(DTE={dte}天)，现价距 Max Pain ${mp:.2f} 较近，防到期钉住震荡、冲高及时锁利"

    squeeze_tag = None
    if si is not None:
        if si >= 25.0 and (dtc is not None and dtc >= 5.0):
            squeeze_tag = "🔥 高危逼空火药桶（禁放量追空）"
        elif si >= 20.0:
            squeeze_tag = "⚡ 空头扎堆（放量转强禁追空）"
        else:
            squeeze_tag = "正常"

    c["wall_state_note"] = wall_state
    c["pin_risk_note"] = pin_note
    c["squeeze_tag"] = squeeze_tag
    c["has_any"] = any(c.get(k) is not None for k in ("call_wall", "put_wall", "max_pain", "si_pct"))
    return c


def _compute_weinstein_stage(price, bars_1d, tfs):
    """
    Weinstein 4-Stage Macro Regime (50MA vs 150MA):
      - STAGE_2: 50MA > 150MA & price >= 50MA -> 多头主升期（顺多正常仓）
      - STAGE_4: 50MA < 150MA & price <= 150MA -> 大空头主跌期（逆势做多强制半仓 0.5× · ≤5日 · 不留长尾）
      - STAGE_3: 50MA >= 150MA & price < 50MA -> 高位震荡/派发
      - STAGE_1: 筑底修复过渡期
    """
    tf1d = tfs.get("1D") or {}
    m50 = tf1d.get("ma50")
    m150 = tf1d.get("ma150")
    e20 = tf1d.get("ema20")
    if m50 is None and bars_1d and len(bars_1d) >= 50:
        m50 = round(sum(b["c"] for b in bars_1d[-50:]) / 50.0, 2)
    if m150 is None and bars_1d and len(bars_1d) >= 150:
        m150 = round(sum(b["c"] for b in bars_1d[-150:]) / 150.0, 2)

    if m50 is not None and m150 is not None:
        if m50 > m150 and price >= m50 * 0.985:
            stage, zh = "STAGE_2", "📈 Stage 2 多头主升"
        elif m50 < m150 and price <= m150 * 1.02:
            stage, zh = "STAGE_4", "📉 Stage 4 大空头主跌"
        elif m50 >= m150 and price < m50 * 0.985:
            stage, zh = "STAGE_3", "🟡 Stage 3 高位震荡/派发"
        else:
            stage, zh = "STAGE_1", "🟡 Stage 1 筑底修复"
        ma_str = f"50MA ${m50:.2f} / 150MA ${m150:.2f}"
    elif m50 is not None:
        if price >= m50 and (e20 is None or e20 >= m50):
            stage, zh = "STAGE_2", "📈 Stage 2 偏多主升"
        elif price < m50 * 0.96 and (e20 is None or e20 < m50):
            stage, zh = "STAGE_4", "📉 Stage 4 空头主跌"
        else:
            stage, zh = "STAGE_1", "🟡 Stage 1 筑底观察"
        ma_str = f"50MA ${m50:.2f} (上市未满150日)"
    else:
        stage, zh = "STAGE_1", "🟡 阶段数据不足"
        ma_str = ""

    return {
        "stage": stage,
        "stage_zh": zh,
        "ma50": m50,
        "ma150": m150,
        "ma_str": ma_str,
        "stage4_rule_zh": "🚨 逆势做多强制半仓 0.5× · 最长≤5日 · 1.5R–2R清仓不留长尾" if stage == "STAGE_4" else "",
    }


def _build_plain_verdict(sym, price, tfs, stage_info, chip_info, trade_plan, squeeze=None):
    """Build ONE crystal-clear, stock-specific plain-Chinese summary sentence at the bottom of every query."""
    st_code = (stage_info or {}).get("stage", "STAGE_1")
    tp_status = (trade_plan or {}).get("status", "NO_TRADE")
    tp_dir = (trade_plan or {}).get("direction", "NONE")
    cw = (chip_info or {}).get("call_wall")
    pw = (chip_info or {}).get("put_wall")
    mp = (chip_info or {}).get("max_pain")
    dte = (chip_info or {}).get("dte")
    si = (chip_info or {}).get("si_pct")
    dtc = (chip_info or {}).get("dtc")
    tf1h = tfs.get("1h") or {}
    h1_inv = tf1h.get("inval_price")
    sl_p = (trade_plan or {}).get("sl") or h1_inv

    stage_txt = {
        "STAGE_2": "Stage 2 多头主升",
        "STAGE_4": "Stage 4 大空头",
        "STAGE_3": "Stage 3 高位震荡",
        "STAGE_1": "Stage 1 筑底修复",
    }.get(st_code, "震荡期")

    chip_bits = []
    if si is not None and si >= 20.0:
        chip_bits.append(f"空头扎堆(SI {si:.1f}%" + (f"/DTC {dtc:.1f}天" if dtc else "") + ")")
    if cw and price > cw * 1.001:
        chip_bits.append(f"已站上 ${cw:.2f} Call墙")
    elif pw and price < pw * 0.999:
        chip_bits.append(f"已跌破 ${pw:.2f} Put墙")
    elif cw and tp_dir == "LONG":
        chip_bits.append(f"上方 ${cw:.2f} Call墙压制")
    elif pw and tp_dir == "SHORT":
        chip_bits.append(f"下方 ${pw:.2f} Put墙支撑")
    if dte is not None and dte <= 2 and mp:
        chip_bits.append(f"临近到期(DTE={dte}天·Max Pain ${mp:.2f})")
    chip_str = ("，叠加" + "、".join(chip_bits[:2])) if chip_bits else ""

    if tp_status == "NO_TRADE":
        if "逆大势高危" in (trade_plan or {}).get("status_zh", "") or "逆日线高危" in (trade_plan or {}).get("status_zh", ""):
            key_p = f"跌破 ${h1_inv:.2f} 确认转空" if (tp_dir == "LONG" and h1_inv) else "大周期走顺"
            return f"{sym} 处在 {stage_txt}{chip_str}，目前属于高危逆势反抽/低胜率陷阱，现在别乱追，耐心空仓等{key_p}再看。"
        if "空间不足" in (trade_plan or {}).get("status_zh", ""):
            return f"{sym} 处在 {stage_txt}{chip_str}，但当前真实结构空间不够吃大肉（TP1 低于 3.5%），宁缺毋滥先观望。"
        return f"{sym} 处在 {stage_txt}{chip_str}，眼下大小周期还在打架没走顺，最容易左右挨耳光，先管住手空仓等 1h/15m 同向共振再动。"

    if tp_dir == "LONG":
        if st_code == "STAGE_4":
            sl_s = f"严守 ${sl_p:.2f} 止损" if sl_p else "带好硬止损"
            return f"{sym} 大趋势还在 {stage_txt}{chip_str}，属于逆势逼空反抽；千万别重仓格局，等 15m 站稳只用强制半仓快打，{sl_s}，冲到 1.5R–2R 就分批落袋！"
        if tp_status == "READY":
            sl_s = f"止损放 ${sl_p:.2f}" if sl_p else "守好硬止损"
            return f"{sym} 处于 {stage_txt} 且多周期已共振就绪{chip_str}，可顺势按口径 C+ 计划做多，{sl_s}，到 TP1 先锁 40% 再搏波段。"
        return f"{sym} 处于 {stage_txt} 且中大周期偏多{chip_str}，但短线还在回调/蓄力中，别急着追高，等 15m 缩量回踩企稳或放量突破再顺势接多更稳。"

    # SHORT
    if st_code == "STAGE_2":
        return f"{sym} 大趋势仍在 {stage_txt}{chip_str}，现在做空属于逆势短空，若参与必须强制半仓快进快出，站回 ${sl_p:.2f} 立刻认错离场。"
    if si is not None and si >= 25.0:
        return f"{sym} 虽在 {stage_txt} 偏空{chip_str}，但空头比例极高极易触发暴力反弹，切忌地板追空，只等缩量反抽阻力受阻收阴再轻仓空、严守 ${sl_p:.2f}。"
    if tp_status == "READY":
        return f"{sym} 处于 {stage_txt} 且多周期空头共振就绪{chip_str}，严禁盲目抄底，可顺势按计划做空并严守 ${sl_p:.2f} 止损，到 TP1 先锁 40%。"
    return f"{sym} 处于 {stage_txt} 偏空{chip_str}，严禁抄底接飞刀，但短线已超卖/还在反抽，等 15m/1h 反抽受阻再顺势做空盈亏比最香。"


def analyze_symbol_mtf(symbol, daily_bias=None, equity=50000.0, risk_pct=1.0):
    """
    一次性并发拉取 4 个周期源 + 实时报价（含 Moomoo LV3 盘前/盘后/24h夜盘）+ 实时期权墙/MaxPain/DTE/空头SI%，
    合成 7 周期 (5m–1W) 深度诊断 + 温斯坦 Stage 1–4 + 5大冠军策略 + 4维蓄力箱体 + 口径C+交易计划 + 白话解读。
    """
    sym = str(symbol or "").strip().upper()
    has_live_q = market_data_provider is not None and hasattr(market_data_provider, "fetch_live_quotes")
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        f_5m = ex.submit(fetch_yahoo_bars, sym, "5d", "5m", True)
        f_1h = ex.submit(fetch_yahoo_bars, sym, "60d", "60m", True)
        f_1d = ex.submit(fetch_yahoo_bars, sym, "1y", "1d", False)
        f_1w = ex.submit(fetch_yahoo_bars, sym, "3y", "1wk", False)
        f_q = ex.submit(market_data_provider.fetch_live_quotes, [sym]) if has_live_q else None
        f_chip = ex.submit(fetch_options_and_short_chips, sym)
        r_5m, r_1h, r_1d, r_1w = f_5m.result(), f_1h.result(), f_1d.result(), f_1w.result()
        live_q = None
        if f_q is not None:
            try:
                q_res = f_q.result() or {}
                live_q = (q_res.get("quotes") or {}).get(sym)
            except Exception:
                live_q = None
        try:
            chip_raw = f_chip.result() or {}
        except Exception:
            chip_raw = {}

    bars_5m = r_5m["bars"]
    bars_1h = r_1h["bars"]
    bars_1d = r_1d["bars"]
    bars_1w = r_1w["bars"]

    if not bars_5m and not bars_1d:
        return {"symbol": sym, "error": r_5m.get("error") or r_1d.get("error") or "无法获取行情数据"}

    meta_1d = r_1d.get("meta") or {}
    meta_5m = r_5m.get("meta") or {}
    company_name = (
        (daily_bias or {}).get("name")
        or (live_q or {}).get("name")
        or meta_1d.get("shortName")
        or meta_1d.get("longName")
        or meta_5m.get("shortName")
        or sym
    )

    bars_15m = resample_bars(bars_5m, "15m")
    bars_30m = resample_bars(bars_5m, "30m")
    bars_4h = resample_bars(bars_1h, "4h")

    tfs = {
        "5m": analyze_single_tf("5m", bars_5m),
        "15m": analyze_single_tf("15m", bars_15m),
        "30m": analyze_single_tf("30m", bars_30m),
        "1h": analyze_single_tf("1h", bars_1h),
        "4h": analyze_single_tf("4h", bars_4h),
        "1D": analyze_single_tf("1D", bars_1d),
        "1W": analyze_single_tf("1W", bars_1w),
    }

    ctx = _compute_today_orb_and_vwap(bars_5m)
    avwap = _compute_anchored_vwaps(bars_5m)
    price = ctx.get("price") or (bars_1d[-1]["c"] if bars_1d else 0.0)
    prev_close = bars_1d[-2]["c"] if len(bars_1d) >= 2 else price
    chg_pct = round((price / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else 0.0
    session_tag = ctx.get("session_tag", "⚡ 盘中 RTH")
    last_hm_et = ctx.get("last_hm_et", "")
    data_source = r_5m.get("source") or r_1d.get("source") or "YAHOO"
    sess_code = "RTH"

    # Overlay live real-time tick (crucial for US 24h Night Market / Pre / Post via Moomoo LV3!)
    if isinstance(live_q, dict) and (live_q.get("price") or 0) > 0:
        q_sess = str(live_q.get("session") or "").upper()
        q_src = str(live_q.get("source") or "")
        sess_label_map = {
            "OVERNIGHT": "🌙 夜盘 OVERNIGHT",
            "PRE": "🌅 盘前 PRE",
            "RTH": "⚡ 盘中 RTH",
            "POST": "🌙 盘后 POST",
            "CLOSED": "休市 CLOSED",
        }
        if q_src == "MOOMOO_LV3" or q_sess in ("OVERNIGHT", "PRE", "RTH", "POST"):
            price = float(live_q["price"])
            if live_q.get("chg_pct") is not None:
                chg_pct = float(live_q["chg_pct"])
            sess_code = q_sess or sess_code
            session_tag = sess_label_map.get(q_sess, session_tag)
            last_hm_et = datetime.datetime.now(tz=ET).strftime("%H:%M")
            if q_src == "MOOMOO_LV3":
                data_source = "MOOMOO_OPEND"
    else:
        if "夜盘" in session_tag:
            sess_code = "OVERNIGHT"
        elif "盘前" in session_tag:
            sess_code = "PRE"
        elif "盘后" in session_tag:
            sess_code = "POST"

    # Extended-hours / Night Market honest liquidity & slippage warning
    session_warning = ""
    if sess_code in ("OVERNIGHT", "PRE", "POST"):
        s_name = "夜盘" if sess_code == "OVERNIGHT" else ("盘前" if sess_code == "PRE" else "盘后")
        session_warning = f"⏰ {s_name}成交量小，信号可靠性较低，价差和滑点也更大；开盘后 30 分钟内结果可能大幅改变。"

    # Dynamically verify per-TF invalidation breach against live price!
    for k_tf, tf_obj in tfs.items():
        if not tf_obj.get("ready") or not tf_obj.get("inval_price"):
            continue
        inv_p = float(tf_obj["inval_price"])
        tf_obj["inval_pct"] = round(((inv_p - price) / max(0.01, price)) * 100.0, 1)
        if tf_obj.get("inval_side") == "SHORT" and price > inv_p:
            tf_obj["inval_breached"] = True
        elif tf_obj.get("inval_side") == "LONG" and price < inv_p:
            tf_obj["inval_breached"] = True
        else:
            tf_obj["inval_breached"] = False

    # Weighted 5-TF Intraday/Swing forecast (5m, 15m, 30m, 1h, 4h) & All 7-TF forecast
    def weighted_score(weights):
        num = den = 0.0
        for k, w in weights.items():
            if tfs[k].get("ready"):
                num += tfs[k]["score"] * w
                den += w
        return int(round(num / den)) if den > 0 else 0

    score_5tf = weighted_score(INTRADAY_5TF_WEIGHTS)
    score_7tf = weighted_score(ALL_7TF_WEIGHTS)

    bull_5 = sum(1 for k in ("5m", "15m", "30m", "1h", "4h") if tfs[k].get("ready") and tfs[k]["score"] >= 12)
    bear_5 = sum(1 for k in ("5m", "15m", "30m", "1h", "4h") if tfs[k].get("ready") and tfs[k]["score"] <= -12)
    bull_7 = sum(1 for k in TF_ORDER if tfs[k].get("ready") and tfs[k]["score"] >= 12)
    bear_7 = sum(1 for k in TF_ORDER if tfs[k].get("ready") and tfs[k]["score"] <= -12)

    if score_5tf >= 32 and bull_5 >= 4:
        pred_dir, pred_zh = "STRONG_UP", "🚀 强多共振 (5周期看涨)"
    elif score_5tf >= 12:
        pred_dir, pred_zh = "UP", "📈 偏多走势 (顺势看涨)"
    elif score_5tf <= -32 and bear_5 >= 4:
        pred_dir, pred_zh = "STRONG_DOWN", "🔻 强空共振 (5周期看跌)"
    elif score_5tf <= -12:
        pred_dir, pred_zh = "DOWN", "📉 偏空走势 (顺势看跌)"
    else:
        pred_dir, pred_zh = "CHOP", "⚖️ 多空分化 / 震荡洗盘（慎追单）"

    stops = _build_stop_ladders(price, tfs, ctx)
    champion = _compute_champion_analytics(price, bars_1d, bars_5m, tfs, ctx, stops, avwap)
    reversals = _evaluate_reversal_radars(price, tfs, ctx, avwap=avwap, champion=champion)

    # Clear plain-Chinese forecast summary tailored to user's core question
    macro_bull = (tfs["1D"].get("score", 0) >= 12) or (tfs["1W"].get("score", 0) >= 15)
    macro_bear = (tfs["1D"].get("score", 0) <= -12) or (tfs["1W"].get("score", 0) <= -15)

    if pred_dir in ("STRONG_DOWN", "DOWN"):
        if reversals["for_short"]["level"] == "REVERSAL_CONFIRMED":
            verdict_zh = f"虽曾偏空，但短周期已确认反转向上！切勿追空，空单请按 SL1 (${stops['SHORT']['sl1']['price']:.2f}) 止损。"
        elif reversals["for_short"]["level"] == "BOUNCE_WARN":
            verdict_zh = f"5周期虽偏空 ({bear_5}/5 空)，但已现反弹预警！不建议此刻追空；已有空单建议止损收紧至 ${stops['SHORT']['sl1']['price']:.2f}。"
        elif macro_bull:
            verdict_zh = f"短中周期偏空 ({bear_5}/5 空)，但日/周线背景仍偏多，属逆大势短空，快进快出并严守止损 ${stops['SHORT']['sl1']['price']:.2f}。"
        else:
            verdict_zh = f"大小周期空头共振 ({bear_7}/7 偏空)，暂无明显反弹迹象；可顺势看跌，防洗盘止损锚定 ${stops['SHORT']['sl2']['price']:.2f} ({stops['SHORT']['sl2']['adr_grade']})。"
    elif pred_dir in ("STRONG_UP", "UP"):
        if reversals["for_long"]["level"] == "REVERSAL_CONFIRMED":
            verdict_zh = f"虽曾偏多，但短周期已确认破位向下！切勿追涨，多单请按 SL1 (${stops['LONG']['sl1']['price']:.2f}) 止损。"
        elif reversals["for_long"]["level"] == "BOUNCE_WARN":
            verdict_zh = f"5周期虽偏多 ({bull_5}/5 多)，但出现超买见顶迹象，勿追高；已有仓位止损上移至 ${stops['LONG']['sl1']['price']:.2f}。"
        elif macro_bear:
            verdict_zh = f"短中周期偏多 ({bull_5}/5 多)，但日/周线背景仍偏空，谨防弱势反抽后砸盘，严格以 ${stops['LONG']['sl1']['price']:.2f} 防守。"
        else:
            verdict_zh = f"大小周期多头共振 ({bull_7}/7 偏多)，暂无明显见顶迹象；可顺势看涨，防洗盘止损锚定 ${stops['LONG']['sl2']['price']:.2f} ({stops['LONG']['sl2']['adr_grade']})。"
    else:
        verdict_zh = (
            f"5m–4h 方向打架（{bull_5}多 / {bear_5}空），最容易「买跌就涨、买涨就跌」！"
            f"建议空仓等待放量突破 ORB/AVWAP 再动；做空止损参考 ${stops['SHORT']['sl1']['price']:.2f}，做多止损参考 ${stops['LONG']['sl1']['price']:.2f}。"
        )

    orderbook_lv3 = None
    if market_data_provider is not None and hasattr(market_data_provider, "fetch_orderbook_lv3"):
        try:
            orderbook_lv3 = market_data_provider.fetch_orderbook_lv3(sym)
        except Exception:
            orderbook_lv3 = None

    volume_profile = _compute_volume_profile(bars_5m, bars_1d, orderbook_lv3=orderbook_lv3)
    squeeze = _detect_squeeze_coil(bars_15m, bars_5m, tfs)
    chip_info = _enrich_chip_with_spot(chip_raw, price)
    stage_info = _compute_weinstein_stage(price, bars_1d, tfs)
    conflict_zh = _build_conflict_synthesis(price, tfs, stops, ctx=ctx)
    trade_plan = _build_mtf_trade_plan(
        price,
        tfs,
        bars_1h,
        bars_1d,
        stops,
        volume_profile,
        equity=equity,
        risk_pct=risk_pct,
        stage_info=stage_info,
        chip_info=chip_info,
    )
    plain_verdict_zh = _build_plain_verdict(sym, price, tfs, stage_info, chip_info, trade_plan, squeeze=squeeze)

    return {
        "symbol": sym,
        "company_name": company_name,
        "error": None,
        "data_source": data_source,
        "updated_at_myt": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
        "price": round(price, 2),
        "chg_pct": round(chg_pct, 2),
        "session_code": sess_code,
        "session_tag": session_tag,
        "session_warning": session_warning,
        "last_hm_et": last_hm_et,
        "live_quote": live_q,
        "vwap": ctx.get("vwap"),
        "orb_high": ctx.get("orb_high"),
        "orb_low": ctx.get("orb_low"),
        "pmh": ctx.get("pmh"),
        "pml": ctx.get("pml"),
        "daily_bias": daily_bias,
        "score_5tf": score_5tf,
        "score_7tf": score_7tf,
        "bull_5": bull_5,
        "bear_5": bear_5,
        "bull_7": bull_7,
        "bear_7": bear_7,
        "pred_dir": pred_dir,
        "pred_zh": pred_zh,
        "verdict_zh": verdict_zh,
        "conflict_zh": conflict_zh,
        "plain_verdict_zh": plain_verdict_zh,
        "volume_profile": volume_profile,
        "squeeze": squeeze,
        "chips": chip_info,
        "stage_info": stage_info,
        "trade_plan": trade_plan,
        "tfs": tfs,
        "stops": stops,
        "reversals": reversals,
        "champion": champion,
        "orderbook_lv3": orderbook_lv3,
    }


def scan_mtf_batch(symbols, picks_map=None, max_workers=6):
    picks_map = picks_map or {}
    clean = []
    for s in symbols:
        cs = str(s or "").strip().upper()
        if cs and cs not in clean:
            clean.append(cs)
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, max(1, len(clean)))) as ex:
        futs = {ex.submit(analyze_symbol_mtf, sym, picks_map.get(sym)): sym for sym in clean}
        for fut in concurrent.futures.as_completed(futs):
            sym = futs[fut]
            try:
                results[sym] = fut.result()
            except Exception as e:
                results[sym] = {"symbol": sym, "error": str(e)}
    ordered = [results[s] for s in clean if s in results and not results[s].get("error")]
    ordered.sort(key=lambda x: (
        0 if (x.get("champion") or {}).get("ep") else 1,
        -abs(x.get("score_5tf", 0)),
    ))
    return ordered


def format_mtf_telegram(res, pos=None):
    """
    把 7 周期深度结构诊断（阶段/波幅/EMA乖离/RSI背离/吞没/独立失效位）+ 大小周期冲突拆解
    + 同时段量能与10档盘口 + 4维蓄力箱体 + 期权墙/MaxPain/DTE/空头SI%/Stage 4强制半仓
    + 4项硬检核口径C+交易计划 + 一句白话解读 + 3句话实战口诀 融合成手机一眼看懂的 Telegram HTML 报告。
    """
    if not res or res.get("error"):
        return f"⚠️ 无法诊断 <b>{res.get('symbol', '?')}</b>：{res.get('error', '无数据')}"

    sym = res["symbol"]
    cname = res.get("company_name") or sym
    px = res["price"]
    tfs = res["tfs"]
    ch = res.get("champion") or {}
    av = ch.get("avwap") or {}
    vp = res.get("volume_profile") or {}
    sq = res.get("squeeze") or {}
    chips = res.get("chips") or {}
    stg = res.get("stage_info") or {}
    tp = res.get("trade_plan") or {}
    s_rev = res["reversals"]["for_short"]
    l_rev = res["reversals"]["for_long"]
    st_s = res["stops"]["SHORT"]
    st_l = res["stops"]["LONG"]

    src_badge = "moomoo·含夜盘" if res.get("data_source") == "MOOMOO_OPEND" else "公开实时行情"
    now_myt_hm = datetime.datetime.now(tz=MYT).strftime("%H:%M MYT")
    sess_warn = (f"\n{res['session_warning']}") if res.get("session_warning") else ""

    # Per-timeframe 4-line structured blocks (5m / 15m / 30m / 1h / 4h / 1D / 1W)
    tf_blocks = []
    for k in TF_ORDER:
        t = tfs.get(k) or {}
        if not t.get("ready"):
            continue
        k_disp = k.lower() if k in ("1D", "1W") else k
        far_s = f" · {t['ema20_far_warn']}" if t.get("ema20_far_warn") else ""
        line1 = f"<b>{k_disp}</b> {t.get('stage_zh', '')} · {t.get('wave_summary', '')}{far_s}"
        rsi_s = f" · RSI {t.get('rsi14', 50):.0f}" + (f" · {t['rsi_state']}" if t.get("rsi_state") else "")
        gr_tags = [a for a in (t.get("alerts") or []) if ("★" in a or "TD" in a or "SKSD" in a or "GVR" in a)][:2]
        gr_s = f" · <i>{'/'.join(gr_tags)}</i>" if gr_tags else ""
        line2 = f"现在：{t.get('now_zh', t['dir_zh'])}{rsi_s}{gr_s}"
        line3 = t.get("reversal_hint", "")
        inv_p = t.get("inval_price")
        inv_pct = t.get("inval_pct", 0.0)
        inv_side = t.get("inval_side", "LONG")
        if inv_p:
            if t.get("inval_breached"):
                if inv_side == "SHORT":
                    line4 = f"⛔ 现价已在做空失效位 <code>${inv_p:.2f}</code> 之上：下跌判断已失效"
                else:
                    line4 = f"⛔ 现价已在做多失效位 <code>${inv_p:.2f}</code> 之下：上涨判断已失效"
            else:
                lbl = "做空失效位" if inv_side == "SHORT" else "做多失效位"
                line4 = f"{lbl} <code>${inv_p:.2f}</code> ({inv_pct:+.1f}%)"
        else:
            line4 = ""
        tf_blocks.append("\n".join(x for x in (line1, line2, line3, line4) if x))

    # Active position watchdog block (if user set /pos)
    pos_block = ""
    if pos:
        pdir = pos["direction"]
        entry = float(pos["entry"])
        pnl = ((px - entry) / entry * 100.0) if pdir == "LONG" else ((entry - px) / entry * 100.0)
        rel_rev = l_rev if pdir == "LONG" else s_rev
        rel_st = st_l if pdir == "LONG" else st_s
        pos_block = (
            f"\n📌 <b>你的持仓监控 ({pdir} @ ${entry:.2f} | 浮盈 {pnl:+.2f}%)</b>\n"
            f"• 风险判定: {rel_rev['badge']} ({rel_rev['risk_score']}/100)\n"
            f"• 止损阶梯: SL1 <code>${rel_st['sl1']['price']:.2f}</code> | SL2 <code>${rel_st['sl2']['price']:.2f}</code> | 底线 <code>${rel_st['sl3']['price']:.2f}</code>\n"
        )

    # Volume & 10-Level Orderbook block
    vol_lines = []
    if vp:
        vol_lines.append(f"• 量比 <code>{vp.get('daily_rvol', 1.0):.2f}</code>（{vp.get('daily_rvol_lbl', '正常')}；今日成交 {vp.get('today_vol_str', '-')}）")
        vol_lines.append(f"• 最新 5m 成交量 = 同时段平均的 <code>{vp.get('tod_5m_rvol', 1.0):.1f}</code> 倍（{vp.get('tod_5m_lbl', '正常')}）")
        if vp.get("ob_summary"):
            vol_lines.append(f"• {vp['ob_summary']}\n  <i>挂单可随时撤，盘口仅作辅助参考</i>")
    if sq.get("ready"):
        vol_lines.append(
            f"• 🧰 蓄力压缩: <b>{sq['score']}/{sq['total']}（{sq['bias_zh']}）</b>"
            f" · 箱体 <code>${sq['box_low']:.2f}–${sq['box_high']:.2f}</code>（宽 {sq['box_width_pct']}%）"
        )
    if av:
        vol_lines.append(f"• ⚓ AVWAP 高/低/昨收: <code>${av.get('swing_high','-')}</code> / <code>${av.get('swing_low','-')}</code> / <code>${av.get('prev_close','-')}</code>")
    if ch:
        setup_s = f" · <b>{' | '.join(ch['setups'][:2])}</b>" if ch.get("setups") else ""
        vol_lines.append(f"• 🏆 冠军维度: ADR <code>{ch.get('adr20_pct', 0)}%</code> | {ch.get('kell_zh', '-')}{setup_s}")

    # Options Wall / Max Pain / DTE / Short Interest SI% / Weinstein Stage 4 block
    chip_lines = []
    if chips.get("call_wall") or chips.get("put_wall") or chips.get("max_pain"):
        cw_s = f"${chips['call_wall']:.2f}" if chips.get("call_wall") else "-"
        pw_s = f"${chips['put_wall']:.2f}" if chips.get("put_wall") else "-"
        mp_s = f"${chips['max_pain']:.2f}" if chips.get("max_pain") else "-"
        dte_s = f" · DTE <b>{chips['dte']}天</b>" if chips.get("dte") is not None else ""
        exp_s = f" ({chips['expiry']})" if chips.get("expiry") else ""
        chip_lines.append(f"• 期权墙: Call <code>{cw_s}</code> / Put <code>{pw_s}</code> / Max Pain <code>{mp_s}</code>{dte_s}{exp_s}")
        if chips.get("wall_state_note"):
            chip_lines.append(f"  {chips['wall_state_note']}")
        if chips.get("pin_risk_note"):
            chip_lines.append(f"  {chips['pin_risk_note']}")
    if chips.get("si_pct") is not None or chips.get("dtc") is not None:
        si_s = f"<code>{chips['si_pct']:.1f}%</code>" if chips.get("si_pct") is not None else "N/A"
        dtc_s = f" · DTC <code>{chips['dtc']:.1f}天</code>" if chips.get("dtc") is not None else ""
        beta_s = f" · Beta <code>{chips['beta']:.2f}</code>" if chips.get("beta") is not None else ""
        sq_tag = f" · <b>{chips['squeeze_tag']}</b>" if chips.get("squeeze_tag") and chips["squeeze_tag"] != "正常" else ""
        chip_lines.append(f"• 空头筹码: SI% {si_s}{dtc_s}{beta_s}{sq_tag}")
    if stg.get("stage_zh"):
        ma_s = f"（{stg['ma_str']}）" if stg.get("ma_str") else ""
        chip_lines.append(f"• 温斯坦阶段: <b>{stg['stage_zh']}</b>{ma_s}")
        if stg.get("stage4_rule_zh"):
            chip_lines.append(f"  <b>{stg['stage4_rule_zh']}</b>")
    chip_block = ("\n\n🧱 <b>期权筹码与阶段（Call/Put墙 · DTE · SI% · Stage）</b>\n" + "\n".join(chip_lines)) if chip_lines else ""

    # Trade Plan block (4-check gate + Stage 4 Forced Half-Pos + Caliber C+ + Obstacle + Real 3-5D Causal First-Hit Prob)
    checks_str = " ".join(f"{'✅' if c['ok'] else '❌'}{c['label']}" for c in (tp.get("checks") or []))
    plan_lines = [f"<b>{tp.get('status_zh', '⛔ 观望')}</b>"]
    if checks_str:
        plan_lines.append(checks_str)
    if tp.get("status") in ("READY", "WAIT_PULLBACK") or (tp.get("tp1") and tp.get("direction") in ("LONG", "SHORT")):
        hp = tp.get("hist_prob")
        acc_str = f"（近45日同类因果回测方向对约 {hp['dir_acc']}% · n={hp['sample_n']}）" if hp else ""
        plan_lines.append(f"方向：{tp.get('dir_zh', '-')} · 确认度 {tp.get('confidence_zh', '-')}{acc_str}")
        if tp.get("status") != "NO_TRADE":
            p1_prob = f" · {hp['window_zh']}先到机会约 <b>{hp['tp1_prob']}%</b>" if hp else ""
            p2_prob = f" · 先到机会约 <b>{hp['tp2_prob']}%</b>" if hp else ""
            plan_lines.append(f"• 参考入场 <code>${tp['entry']:.2f}</code>（现价）")
            plan_lines.append(f"• 硬止损 SL <code>${tp['sl']:.2f}</code>（-{tp['sl_pct']:.2f}%，1R=${tp['r_val']:.2f}）")
            plan_lines.append(
                f"• TP1 <code>${tp['tp1']:.2f}</code>（+{tp['tp1_pct']:.1f}% · {tp['tp1_rr']}R）依据：{tp.get('tp1_basis_zh','')}{p1_prob}\n"
                f"  <i>口径C+：达 TP1 先平 40%，剩余止损推至呼吸位 ${tp['breathe_sl']:.2f}（-0.25R）</i>"
            )
            plan_lines.append(f"• TP2 <code>${tp['tp2']:.2f}</code>（+{tp['tp2_pct']:.1f}% · {tp['tp2_rr']}R）{p2_prob}")
            plan_lines.append(f"• 建议股数 <b>{tp['qty']} 股</b>（资金 ${tp['equity']:,.0f} × {tp['risk_pct']:.1f}% 风险）")
            if tp.get("stage4_half_note"):
                plan_lines.append(f"• <b>{tp['stage4_half_note']}</b>")
            for cw_warn in (tp.get("chip_warnings") or []):
                plan_lines.append(f"• {cw_warn}")
            if tp.get("obstacle_zh"):
                plan_lines.append(f"• ⚠️ {tp['obstacle_zh']}")
            if hp:
                plan_lines.append(f"<i>先到机会 = 过去约 45 个交易日同类情况下，{hp['window_zh']}内先到目标、没先碰止损的真实比例（n={hp['sample_n']}）</i>")

    header_extra = []
    if res.get("orb_high"):
        header_extra.append(f"ORB <code>${res['orb_low']:.2f}-${res['orb_high']:.2f}</code>")
    if res.get("vwap"):
        header_extra.append(f"VWAP <code>${res['vwap']:.2f}</code>")
    extra_line = (" | ".join(header_extra) + "\n") if header_extra else ""

    plain_verdict = res.get("plain_verdict_zh") or res.get("conflict_zh") or res.get("verdict_zh") or ""
    mantra_block = (
        f"\n\n🗣️ <b>一句白话解读：</b>{plain_verdict}\n\n"
        f"📌 <b>3 句话实战口诀：</b>\n"
        f"1. <b>顺大势拿波段，逆大势砍半仓</b>（Stage 2 顺多 / Stage 4 顺空正常仓；Stage 4 抢逼空多一律半仓、≤5天、1.5R–2R清仓）。\n"
        f"2. <b>破 Call 墙看逼空多，破 Put 墙看加速空</b>（墙没破当阻力/支撑，放量破了反过来当加速开关）。\n"
        f"3. <b>高空头（SI%&gt;25%）不地板追空，临到期（DTE≤2）不跟 Max Pain 较劲！</b>"
    )

    return (
        f"📊 <b>{sym} 多周期趋势</b> 现价 <code>${px:.2f}</code>（{res['chg_pct']:+.2f}% · {res['session_tag']} {res['last_hm_et']} ET · {src_badge} · {now_myt_hm}）\n"
        f"🏷️ 代号确认：<code>US.{sym}</code> = {cname}{sess_warn}\n"
        f"{extra_line}"
        f"<i>每周期：第一行=阶段与波幅；「现在」=已收盘K线评分与黄金雷达（非预测）；下方=反转苗头与失效位</i>\n"
        f"{pos_block}\n"
        + "\n\n".join(tf_blocks)
        + f"\n\n🧭 <b>综合</b>\n{res.get('conflict_zh') or res.get('verdict_zh', '')}\n"
        f"\n📈 <b>量能与盘口 · 冠军维度</b>\n"
        + "\n".join(vol_lines)
        + chip_block
        + f"\n\n🎯 <b>交易计划（方向看 4h/1h，入场看 15m · 零虚标）</b>\n"
        + "\n".join(plan_lines)
        + mantra_block
        + f"\n\n<i>失效位 = 最近摆动高/低点外加 0.2×ATR：收盘越过说明原方向判断已错。仅供参考，不构成投资建议。</i>"
    )


def _alert_session_bracket(res):
    sc = str(res.get("session_code") or "RTH").upper()
    return {"OVERNIGHT": "夜盘", "PRE": "盘前", "POST": "盘后", "RTH": "盘中"}.get(sc, "盘中")


def _alert_vol_ob_footer(res):
    vp = res.get("volume_profile") or {}
    lines = []
    sc = str(res.get("session_code") or "RTH").upper()
    if sc in ("OVERNIGHT", "PRE", "POST"):
        s_zh = _alert_session_bracket(res)
        lines.append(f"⚠️ {s_zh}成交量小，假信号较多")
    if vp:
        lines.append(f"• 量比 <code>{vp.get('daily_rvol', 1.0):.2f}</code>（{vp.get('daily_rvol_lbl', '正常')}；今日成交 {vp.get('today_vol_str', '-')}）")
        lines.append(f"• 最新 5m 成交量 = 同时段平均的 <code>{vp.get('tod_5m_rvol', 1.0):.1f}</code> 倍（{vp.get('tod_5m_lbl', '正常')}）")
        if vp.get("ob_summary"):
            lines.append(f"• {vp['ob_summary']}")
    now_myt = datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M")
    now_et = datetime.datetime.now(tz=ET).strftime("%H:%M")
    lines.append(f"🕒 {now_myt} MYT（美东 {now_et}）")
    return "\n".join(lines)


def format_tf_reversal_alert(res, tf_key):
    """Proactive alert: ↗️ / ↘️ <SYM> <TF> 下跌中出现反弹迹象 / 上涨中出现回落迹象."""
    sym = res["symbol"]
    px = res["price"]
    tfs = res["tfs"]
    t = tfs.get(tf_key) or {}
    sess_zh = _alert_session_bracket(res)
    is_bounce = t.get("rev_side") == "BOUNCE"
    icon = "↗️" if is_bounce else "↘️"
    title_act = "下跌中出现反弹迹象" if is_bounce else "上涨中出现回落迹象"
    reasons_s = "；".join(t.get("rev_reasons") or [])
    inv_p = t.get("inval_price")
    inv_pct = t.get("inval_pct", 0.0)
    inv_lbl = "做空失效位" if is_bounce else "做多失效位"

    # Big-TF context note
    s4 = (tfs.get("4h") or {}).get("score", 0)
    s1d = (tfs.get("1D") or {}).get("score", 0)
    if is_bounce:
        ctx_note = "大周期也在跌，可能只是技术性反弹" if (s4 <= -12 or s1d <= -12) else "大周期偏多，小周期止跌可顺大势关注"
    else:
        ctx_note = "大周期也在涨，可能只是技术性回调" if (s4 >= 12 or s1d >= 12) else "大周期偏空，小心反弹结束继续下探"

    lines = [
        f"{icon} <b>{sym} {tf_key} {title_act}【{sess_zh}】</b>",
        f"现价 <code>${px:.2f}</code> · {t.get('now_zh', t.get('dir_zh', ''))}",
        f"• 迹象：{reasons_s}",
    ]
    if inv_p:
        lines.append(f"• {inv_lbl} <code>${inv_p:.2f}</code> ({inv_pct:+.1f}%)")
    lines.append(f"• {ctx_note}")
    lines.append(f"发送 <code>/trend {sym}</code> 看全部周期")
    lines.append(_alert_vol_ob_footer(res))
    return "\n".join(lines)


def format_squeeze_coil_alert(res):
    """Proactive alert: 🧰 <SYM> 正在蓄力 4/4（偏向下方/上方）— Box Breakout/Breakdown Watch."""
    sym = res["symbol"]
    sq = res.get("squeeze") or {}
    sess_zh = _alert_session_bracket(res)
    matched_s = "、".join(sq.get("matched") or [])
    lo = sq.get("box_low", res["price"])
    hi = sq.get("box_high", res["price"])
    w = sq.get("box_width_pct", 0.0)
    lines = [
        f"🧰 <b>{sym} 正在蓄力 {sq.get('score', 0)}/{sq.get('total', 4)}（{sq.get('bias_zh', '方向待定')}）【{sess_zh}】</b>",
        f"• 符合：{matched_s}",
        f"• 箱体区间 <code>${lo:.2f} – ${hi:.2f}</code>（宽度 {w:.1f}%）",
        f"• 向上突破 <code>${hi:.2f}</code> 看涨；向下跌破 <code>${lo:.2f}</code> 看跌",
        f"👉 现在不追，等放量突破箱体再顺方向跟。发 <code>/trend {sym}</code> 看结构",
        _alert_vol_ob_footer(res),
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    sym = sys.argv[1] if len(sys.argv) > 1 else "TSLA"
    r = analyze_symbol_mtf(sym)
    print(format_mtf_telegram(r))
