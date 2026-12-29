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
import json
import math
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

try:
    import market_data_provider
except ImportError:
    market_data_provider = None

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
        alerts.append(f"GVR放量({rvol[i]}x)")

    win = min(12, n)
    swing_high = max(highs[-win:])
    swing_low = min(lows[-win:])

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


def analyze_symbol_mtf(symbol, daily_bias=None):
    """
    一次性并发拉取 4 个周期源 + 实时报价（含 Moomoo LV3 盘前/盘后/24h夜盘）并合成 7 个周期 (5m/15m/30m/1h/4h/1D/1W)，
    融合 5 大冠军策略模块，输出多周期趋势预测、防买反陷阱警告、反弹/反转温度计与三级精准止损价。
    """
    sym = str(symbol or "").strip().upper()
    has_live_q = market_data_provider is not None and hasattr(market_data_provider, "fetch_live_quotes")
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        f_5m = ex.submit(fetch_yahoo_bars, sym, "5d", "5m", True)
        f_1h = ex.submit(fetch_yahoo_bars, sym, "60d", "60m", True)
        f_1d = ex.submit(fetch_yahoo_bars, sym, "1y", "1d", False)
        f_1w = ex.submit(fetch_yahoo_bars, sym, "3y", "1wk", False)
        f_q = ex.submit(market_data_provider.fetch_live_quotes, [sym]) if has_live_q else None
        r_5m, r_1h, r_1d, r_1w = f_5m.result(), f_1h.result(), f_1d.result(), f_1w.result()
        live_q = None
        if f_q is not None:
            try:
                q_res = f_q.result() or {}
                live_q = (q_res.get("quotes") or {}).get(sym)
            except Exception:
                live_q = None

    bars_5m = r_5m["bars"]
    bars_1h = r_1h["bars"]
    bars_1d = r_1d["bars"]
    bars_1w = r_1w["bars"]

    if not bars_5m and not bars_1d:
        return {"symbol": sym, "error": r_5m.get("error") or r_1d.get("error") or "无法获取行情数据"}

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
        # Always trust Moomoo LV3 live quote (including 24h Overnight) or any active extended/RTH live quote
        if q_src == "MOOMOO_LV3" or q_sess in ("OVERNIGHT", "PRE", "RTH", "POST"):
            price = float(live_q["price"])
            if live_q.get("chg_pct") is not None:
                chg_pct = float(live_q["chg_pct"])
            session_tag = sess_label_map.get(q_sess, session_tag)
            last_hm_et = datetime.datetime.now(tz=ET).strftime("%H:%M")
            if q_src == "MOOMOO_LV3":
                data_source = "MOOMOO_OPEND"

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

    return {
        "symbol": sym,
        "error": None,
        "data_source": data_source,
        "updated_at_myt": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
        "price": round(price, 2),
        "chg_pct": round(chg_pct, 2),
        "session_tag": session_tag,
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
    """把 7 周期预测 + 5 大冠军策略指标 + 反弹/反转预警 + 三级止损格式化成手机一眼看懂的 Telegram HTML 消息."""
    if not res or res.get("error"):
        return f"⚠️ 无法诊断 <b>{res.get('symbol', '?')}</b>：{res.get('error', '无数据')}"

    sym = res["symbol"]
    px = res["price"]
    tfs = res["tfs"]
    ch = res.get("champion") or {}
    av = ch.get("avwap") or {}

    tf_lines = []
    for k in TF_ORDER:
        t = tfs[k]
        if not t.get("ready"):
            continue
        extra = f" · {'/'.join(t['alerts'][:2])}" if t.get("alerts") else ""
        tf_lines.append(
            f"  <code>{k:>3}</code> {t['dir_zh']} ({t['score']:+d}) | RS:{t['rsmacd']:.0f} SK:{t['sk']:.0f}{extra}"
        )

    s_rev = res["reversals"]["for_short"]
    l_rev = res["reversals"]["for_long"]
    st_s = res["stops"]["SHORT"]
    st_l = res["stops"]["LONG"]

    pos_block = ""
    if pos:
        pdir = pos["direction"]
        entry = float(pos["entry"])
        pnl = ((px - entry) / entry * 100.0) if pdir == "LONG" else ((entry - px) / entry * 100.0)
        rel_rev = l_rev if pdir == "LONG" else s_rev
        rel_st = st_l if pdir == "LONG" else st_s
        pos_block = (
            f"\n📌 <b>你的持仓监控 ({pdir} @ ${entry:.2f} | 浮盈 {pnl:+.2f}%)</b>\n"
            f"• 风险判定: {rel_rev['badge']} (风险度 {rel_rev['risk_score']}/100)\n"
            f"• 操作建议: {rel_rev['action']}\n"
            f"• SL1: <code>${rel_st['sl1']['price']:.2f}</code> ({rel_st['sl1'].get('adr_grade','')}) | SL2: <code>${rel_st['sl2']['price']:.2f}</code> | 底线: <code>${rel_st['sl3']['price']:.2f}</code>\n"
        )

    champ_block = ""
    if ch:
        av_str = (
            f"高点AVWAP <code>${av.get('swing_high','-')}</code> / 低点 <code>${av.get('swing_low','-')}</code> / 昨收 <code>${av.get('prev_close','-')}</code>"
            if av else "-"
        )
        setup_str = ("\n• 🏆 冠军狙击信号: <b>" + " | ".join(ch["setups"]) + "</b>") if ch.get("setups") else ""
        champ_block = (
            f"\n🏆 <b>冠军策略指标（AVWAP / ADR% / Kell / Gajjala）：</b>\n"
            f"• ⚓ 机构成本线: {av_str}\n"
            f"• 📏 20日 ADR%: <code>{ch.get('adr20_pct', 0)}%</code> (${ch.get('adr20_usd', 0)}) · {ch.get('adr_grade', '')}\n"
            f"• 🌀 Kell 周期: {ch.get('kell_zh', '-')}\n"
            f"• 📊 量价需求: {ch.get('vol_price_zh', '-')}{setup_str}\n"
        )

    ob_block = ""
    ob = res.get("orderbook_lv3")
    if ob:
        bw = ob.get("bid_wall")
        aw = ob.get("ask_wall")
        bw_str = f"买墙 <code>${bw['price']:.2f}</code> ({bw['vol']:,}股)" if bw else ""
        aw_str = f"卖墙 <code>${aw['price']:.2f}</code> ({aw['vol']:,}股)" if aw else ""
        wall_line = " | ".join(x for x in (bw_str, aw_str) if x)
        ob_block = f"• 📘 <b>Moomoo LV3 盘口:</b> {ob.get('bias_zh', '')}" + (f" · {wall_line}" if wall_line else "") + "\n"

    src_badge = "⚡Moomoo LV3" if res.get("data_source") == "MOOMOO_OPEND" else "Yahoo"
    orb_str = f"ORB <code>${res['orb_low']:.2f}-${res['orb_high']:.2f}</code> | " if res.get("orb_high") else ""
    vwap_str = f"VWAP <code>${res['vwap']:.2f}</code>" if res.get("vwap") else ""
    now_myt_hm = datetime.datetime.now(tz=MYT).strftime("%H:%M MYT")

    lq = res.get("live_quote") or {}
    ext_line = ""
    if lq.get("session") == "OVERNIGHT":
        rng = f"区间 <code>${lq['session_low']:.2f}-${lq['session_high']:.2f}</code> · " if (lq.get("session_low") and lq.get("session_high")) else ""
        reg = f"常规收盘 <code>${lq['regular_price']:.2f}</code>" if lq.get("regular_price") else ""
        vol = f" · 夜盘量 {lq['volume']:,}" if lq.get("volume") else ""
        if rng or reg:
            ext_line = f"🌙 <b>美股24h夜盘实时:</b> {rng}{reg}{vol}\n"
    elif lq.get("overnight_price") and lq.get("overnight_price") != px:
        ext_line = f"🌙 夜盘参考: <code>${lq['overnight_price']:.2f}</code>\n"

    bm_note = (
        f"🥩 真实大肉空间达标 (1D ATR <code>{st_l.get('daily_atr_pct', 0)}%</code> · 真实结构 TP1 ≥ 3.5%)"
        if (st_l.get("big_meat_ok") or st_s.get("big_meat_ok"))
        else f"⚠️ <b>真实空间不足提示</b> (1D ATR 仅 <code>{st_l.get('daily_atr_pct', 0)}%</code>，结构目标不足 3.5%，如实展示不虚标)"
    )

    return (
        f"🔮 <b>[{sym}] 7周期黄金雷达 × 冠军策略诊断</b> ({src_badge})\n"
        f"现价 <code>${px:.2f}</code> ({res['chg_pct']:+.2f}%) · {res['session_tag']} {res['last_hm_et']} ET ({now_myt_hm})\n"
        f"{ext_line}"
        f"{orb_str}{vwap_str}\n"
        f"{bm_note}\n"
        f"{ob_block}"
        f"━━━━━━━━━━━━━━━\n"
        f"<b>{res['pred_zh']}</b> (5周期分 <code>{res['score_5tf']:+d}</code> · 7周期 <code>{res['bull_7']}多/{res['bear_7']}空</code>)\n"
        f"💡 {res['verdict_zh']}\n"
        f"{pos_block}{champ_block}\n"
        f"📊 <b>5m–1W 各周期脚本信号：</b>\n"
        + "\n".join(tf_lines)
        + f"\n\n📉 <b>若做空(买跌)防暴涨检查：</b> {s_rev['badge']} ({s_rev['risk_score']}/100)\n"
        f"  • SL1 紧止损: <code>${st_s['sl1']['price']:.2f}</code> (+{st_s['sl1']['pct']}% · {st_s['sl1'].get('adr_grade','')})\n"
        f"  • SL2 防洗盘: <code>${st_s['sl2']['price']:.2f}</code> (+{st_s['sl2']['pct']}% · {st_s['sl2'].get('adr_grade','')})\n"
        f"  • SL3 反转底线: <code>${st_s['sl3']['price']:.2f}</code> (+{st_s['sl3']['pct']}%)\n"
        f"  • 🎯 真实结构目标: TP1 <code>${st_s['tp1']:.2f}</code> (+{st_s.get('tp1_pct', 0)}% · {st_s.get('tp1_basis_zh','')}) | TP2 <code>${st_s['tp2']:.2f}</code> (+{st_s.get('tp2_pct', 0)}%)\n"
        f"\n📈 <b>若做多(买涨)防破位检查：</b> {l_rev['badge']} ({l_rev['risk_score']}/100)\n"
        f"  • SL1 紧止损: <code>${st_l['sl1']['price']:.2f}</code> (-{st_l['sl1']['pct']}% · {st_l['sl1'].get('adr_grade','')})\n"
        f"  • SL2 防洗盘: <code>${st_l['sl2']['price']:.2f}</code> (-{st_l['sl2']['pct']}% · {st_l['sl2'].get('adr_grade','')})\n"
        f"  • SL3 破位底线: <code>${st_l['sl3']['price']:.2f}</code> (-{st_l['sl3']['pct']}%)\n"
        f"  • 🎯 真实结构目标: TP1 <code>${st_l['tp1']:.2f}</code> (+{st_l.get('tp1_pct', 0)}% · {st_l.get('tp1_basis_zh','')}) | TP2 <code>${st_l['tp2']:.2f}</code> (+{st_l.get('tp2_pct', 0)}%)"
    )


if __name__ == "__main__":
    import sys
    sym = sys.argv[1] if len(sys.argv) > 1 else "TSLA"
    r = analyze_symbol_mtf(sym)
    print(format_mtf_telegram(r))
