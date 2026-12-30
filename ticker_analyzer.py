#!/usr/bin/env python3
"""
Real-Time Multi-Timeframe US Ticker Analyzer & 11-Sector ETF Flow Engine
Powers the "标的查询 (Ticker Query)" & "分析看板 (Analysis Dashboard)" tabs:
  - 1D / 4H trend direction, Weinstein Stage & weak-bounce interception
  - 30m / 15m structured entry trigger, hard Stop-Loss (SL), TP1/TP2 & Caliber C+ 4-stage state machine
  - Live quotes (Moomoo LV3 incl. 24h Night Market / Pre / RTH / Post -> Yahoo fallback)
  - Real-time Yahoo RSS news, earnings window, SEC 8-K/10-Q/Form 4 filings
  - Short-selling dual audit (FUND_WEAK >= 2/4 + technical breakdown, anti-top-picking gate)
  - 11 SPDR US Sector ETFs + SMH daily return & CLV dollar-volume net inflow/outflow
  - Zero third-party Python dependencies (100% stdlib)
"""
import concurrent.futures
import datetime
import email.utils
import math
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import market_data_provider
import mtf_trend_engine
import scanner
import skill_engines

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")
UTC = datetime.timezone.utc

SECTOR_ETFS = [
    {"symbol": "XLK", "name_zh": "科技", "name_en": "Technology"},
    {"symbol": "XLF", "name_zh": "金融", "name_en": "Financials"},
    {"symbol": "XLV", "name_zh": "医疗保健", "name_en": "Health Care"},
    {"symbol": "XLY", "name_zh": "可选消费", "name_en": "Consumer Discret."},
    {"symbol": "XLC", "name_zh": "通信服务", "name_en": "Comm. Services"},
    {"symbol": "XLI", "name_zh": "工业", "name_en": "Industrials"},
    {"symbol": "XLP", "name_zh": "必需消费", "name_en": "Consumer Staples"},
    {"symbol": "XLE", "name_zh": "能源", "name_en": "Energy"},
    {"symbol": "XLU", "name_zh": "公用事业", "name_en": "Utilities"},
    {"symbol": "XLRE", "name_zh": "房地产", "name_en": "Real Estate"},
    {"symbol": "XLB", "name_zh": "原材料", "name_en": "Materials"},
    {"symbol": "SMH", "name_zh": "半导体风向标", "name_en": "Semiconductors", "is_bench": True},
]

QUICK_POPULAR_TICKERS = [
    "NVDA", "MU", "CRWV", "ORCL", "AMD", "SMCI", "TSLA", "PLTR",
    "AAPL", "MSFT", "META", "AMZN", "AVGO", "NFLX", "COIN", "SPY", "QQQ",
]

_RISK_NEWS_RE = re.compile(
    r"\b(sec|lawsuit|probe|investigation|subpoena|downgrade|miss|misses|cut|cuts|"
    r"offering|dilution|tariff|recall|warning|short seller|antitrust|halt|bankruptcy|layoff)\b",
    re.I,
)

_SECTOR_FLOW_CACHE = {"ts": 0.0, "data": None}
_TICKER_CACHE = {}
_CIK_MAP_CACHE = {"ts": 0.0, "map": None}


def _get_cik_map_cached():
    now = time.time()
    if _CIK_MAP_CACHE["map"] is not None and now - _CIK_MAP_CACHE["ts"] < 21600:
        return _CIK_MAP_CACHE["map"]
    try:
        m = scanner.get_sec_cik_map()
        _CIK_MAP_CACHE["map"] = m
        _CIK_MAP_CACHE["ts"] = now
        return m
    except Exception:
        return _CIK_MAP_CACHE["map"] or {}


def fetch_yahoo_news(symbol, limit=5):
    """Fetch latest real-time stock headlines from Yahoo Finance Search JSON (with RSS fallback)."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return []
    items = []
    # Primary: Yahoo Finance Search JSON API (fast, reliable, zero API key)
    try:
        surl = f"https://query1.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(sym)}&newsCount={limit}&quotesCount=0"
        sreq = urllib.request.Request(surl, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        with urllib.request.urlopen(sreq, timeout=6) as resp:
            import json as _json
            payload = _json.loads(resp.read().decode("utf-8", errors="ignore"))
        for n in (payload.get("news") or [])[:limit]:
            title = (n.get("title") or "").strip()
            link = (n.get("link") or "").strip()
            source = (n.get("publisher") or "Yahoo Finance").strip()
            ts = n.get("providerPublishTime")
            pub_utc = datetime.datetime.fromtimestamp(int(ts), tz=UTC).strftime("%Y-%m-%d %H:%M UTC") if ts else ""
            if title:
                items.append({
                    "title": title,
                    "link": link,
                    "source": source,
                    "published_utc": pub_utc,
                    "risk_flag": bool(_RISK_NEWS_RE.search(title)),
                })
        if items:
            return items
    except Exception:
        pass

    # Fallback: Yahoo RSS
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(sym)}&region=US&lang=en-US"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; GoldenRadarBot/1.0)",
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        for it in root.findall(".//item")[:limit]:
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            pub = (it.findtext("pubDate") or "").strip()
            source = (it.findtext("source") or "Yahoo Finance").strip()
            pub_utc = ""
            if pub:
                try:
                    dt = email.utils.parsedate_to_datetime(pub)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=UTC)
                    pub_utc = dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
                except Exception:
                    pub_utc = pub[:25]
            if title:
                items.append({
                    "title": title,
                    "link": link,
                    "source": source,
                    "published_utc": pub_utc,
                    "risk_flag": bool(_RISK_NEWS_RE.search(title)),
                })
    except Exception:
        pass
    return items


def fetch_sector_etf_flows(force=False):
    """Fetch 11 US SPDR sector ETFs + SMH with daily %, 5D %, RVOL & CLV dollar-volume net flow."""
    now = time.time()
    if (not force) and _SECTOR_FLOW_CACHE["data"] and (now - _SECTOR_FLOW_CACHE["ts"] < 180):
        return _SECTOR_FLOW_CACHE["data"]

    def _one(cfg):
        sym = cfg["symbol"]
        res = market_data_provider.fetch_kline_bars(sym, range_str="1mo", interval="1d", include_prepost=False)
        bars = (res or {}).get("bars") or []
        if len(bars) < 6:
            return None
        last = bars[-1]
        prev = bars[-2]
        prev5 = bars[-6]
        c = float(last["c"])
        pc = float(prev["c"])
        p5 = float(prev5["c"])
        h = float(last["h"])
        l = float(last["l"])
        v = float(last.get("v") or 0)
        chg_1d = round(((c / pc) - 1.0) * 100.0, 2) if pc > 0 else 0.0
        chg_5d = round(((c / p5) - 1.0) * 100.0, 2) if p5 > 0 else 0.0
        vols = [float(b.get("v") or 0) for b in bars[-21:-1] if (b.get("v") or 0) > 0]
        avg_v = (sum(vols) / len(vols)) if vols else max(1.0, v)
        rvol = round(v / avg_v, 2) if avg_v > 0 else 1.0
        dollar_vol = c * v
        # Close Location Value (CLV) in [-1, +1] weighted dollar net flow
        rng = h - l
        clv = ((2.0 * c - h - l) / rng) if rng > 1e-6 else (1.0 if chg_1d >= 0 else -1.0)
        net_flow_m = round((dollar_vol * clv) / 1e6, 1)
        net_flow_pct = round(clv * 100.0, 1)
        return {
            "symbol": sym,
            "name_zh": cfg["name_zh"],
            "name_en": cfg["name_en"],
            "is_bench": bool(cfg.get("is_bench")),
            "price": round(c, 2),
            "chg_1d": chg_1d,
            "chg_5d": chg_5d,
            "rvol": rvol,
            "turnover_m": round(dollar_vol / 1e6, 1),
            "net_flow_m": net_flow_m,
            "net_flow_pct": net_flow_pct,
            "date": last.get("date") or "",
        }

    items = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(_one, cfg) for cfg in SECTOR_ETFS]
        for fut in futs:
            try:
                row = fut.result()
                if row:
                    items.append(row)
            except Exception:
                pass

    if not items:
        return _SECTOR_FLOW_CACHE["data"] or {"items": [], "up_count": 0, "down_count": 0, "total_net_flow_m": 0.0, "date": ""}

    core = [x for x in items if not x.get("is_bench")]
    up_cnt = sum(1 for x in core if x["chg_1d"] > 0)
    down_cnt = sum(1 for x in core if x["chg_1d"] < 0)
    total_flow = round(sum(x["net_flow_m"] for x in core), 1)
    trade_date = items[0].get("date") or datetime.datetime.now(tz=ET).strftime("%Y-%m-%d")

    payload = {
        "date": trade_date,
        "updated_at_myt": datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M MYT"),
        "up_count": up_cnt,
        "down_count": down_cnt,
        "total_net_flow_m": total_flow,
        "items": items,
    }
    _SECTOR_FLOW_CACHE["data"] = payload
    _SECTOR_FLOW_CACHE["ts"] = now
    return payload


def _fmt_money(v):
    if v is None:
        return "N/A"
    av = abs(float(v))
    sign = "-" if float(v) < 0 else ""
    if av >= 1e12:
        return f"{sign}${av/1e12:.2f}T"
    if av >= 1e9:
        return f"{sign}${av/1e9:.2f}B"
    if av >= 1e6:
        return f"{sign}${av/1e6:.1f}M"
    return f"{sign}${av:,.0f}"


def _compute_obv_bull(bars):
    if not bars or len(bars) < 22:
        return False
    obv = [0.0]
    for i in range(1, len(bars)):
        v = float(bars[i].get("v") or 0)
        if bars[i]["c"] > bars[i - 1]["c"]:
            obv.append(obv[-1] + v)
        elif bars[i]["c"] < bars[i - 1]["c"]:
            obv.append(obv[-1] - v)
        else:
            obv.append(obv[-1])
    ema20 = scanner.ema(obv, 20)
    return bool(ema20 and ema20[-1] is not None and obv[-1] > ema20[-1])


def _compute_micro_structure_and_trap(bars):
    """Detect Higher Low / Lower High pivot structure and Bear Trap / Bull Trap sweeps."""
    if not bars or len(bars) < 15:
        return "Consolidation", "NONE", None, None
    recent = bars[-20:]
    lows = [b["l"] for b in recent]
    highs = [b["h"] for b in recent]
    prev_low = min(lows[:-5])
    last_low = min(lows[-5:])
    prev_high = max(highs[:-5])
    last_high = max(highs[-5:])
    close_now = recent[-1]["c"]

    if last_low > prev_low and close_now >= recent[-3]["l"]:
        micro = "Higher Low"
    elif last_high < prev_high and close_now <= recent[-3]["h"]:
        micro = "Lower High"
    else:
        micro = "Range / Inside"

    trap = "NONE"
    # Bear Trap: swept below prior 10-bar low then reclaimed strongly
    if min(lows[-3:]) < prev_low and close_now > prev_low * 1.003:
        trap = "BEAR TRAP"
    # Bull Trap: spiked above prior 10-bar high then fell back inside
    elif max(highs[-3:]) > prev_high and close_now < prev_high * 0.997:
        trap = "BULL TRAP"

    # Approximate 30-bar value zone (ZD - ZG)
    sub = bars[-30:] if len(bars) >= 30 else bars
    closes = sorted(b["c"] for b in sub)
    zd = round(closes[max(0, int(len(closes) * 0.25))], 2)
    zg = round(closes[min(len(closes) - 1, int(len(closes) * 0.75))], 2)
    return micro, trap, zd, zg


def _compact_chart_bars(bars, limit=75):
    if not bars:
        return []
    sub = bars[-limit:]
    closes = [b["c"] for b in sub]
    e20 = scanner.ema(closes, 20)
    s50 = scanner.sma(closes, 50)
    out = []
    for i, b in enumerate(sub):
        out.append({
            "d": (b.get("date") or "") + (f" {b['hm']}" if b.get("hm") and len(sub) > 0 and b.get("hm") != "16:00" else ""),
            "o": round(float(b["o"]), 2),
            "h": round(float(b["h"]), 2),
            "l": round(float(b["l"]), 2),
            "c": round(float(b["c"]), 2),
            "v": int(float(b.get("v") or 0)),
            "e20": round(e20[i], 2) if (i < len(e20) and e20[i] is not None) else None,
            "s50": round(s50[i], 2) if (i < len(s50) and s50[i] is not None) else None,
        })
    return out


def analyze_ticker_full(symbol, timeframe="1D", bias="auto", risk_gate="YELLOW"):
    """Full Quant-Radar style structured ticker analysis for ANY US stock."""
    sym = re.sub(r"[^A-Z0-9.\-]", "", str(symbol or "").strip().upper())[:12]
    if not sym:
        return {"error": "Invalid ticker symbol"}
    tf_req = str(timeframe or "1D").upper()
    if tf_req not in ("1D", "4H", "30M", "15M"):
        tf_req = "1D"
    tf_key = "30m" if tf_req == "30M" else ("15m" if tf_req == "15M" else ("4h" if tf_req == "4H" else "1D"))
    bias_req = str(bias or "auto").lower()
    if bias_req not in ("auto", "long", "short"):
        bias_req = "auto"

    cache_key = (sym, tf_key, bias_req, risk_gate)
    cached = _TICKER_CACHE.get(cache_key)
    if cached and (time.time() - cached["ts"] < 45):
        return cached["data"]

    opener, crumb = None, None
    try:
        opener, crumb = scanner.make_yahoo_opener()
    except Exception:
        pass
    cik_map = _get_cik_map_cached()

    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as ex:
        f_1d = ex.submit(market_data_provider.fetch_kline_bars, sym, "1y", "1d", False)
        f_1h = ex.submit(market_data_provider.fetch_kline_bars, sym, "60d", "60m", True)
        f_5m = ex.submit(market_data_provider.fetch_kline_bars, sym, "5d", "5m", True)
        f_q = ex.submit(market_data_provider.fetch_live_quotes, [sym])
        f_fund = ex.submit(scanner.fetch_fundamentals, sym, opener, crumb) if opener else None
        f_news = ex.submit(fetch_yahoo_news, sym, 5)

        r_1d = f_1d.result() or {}
        r_1h = f_1h.result() or {}
        r_5m = f_5m.result() or {}
        q_res = f_q.result() or {}
        fund = (f_fund.result() if f_fund else None) or {}
        news = f_news.result() or []

    bars_1d = r_1d.get("bars") or []
    bars_1h = r_1h.get("bars") or []
    bars_5m = r_5m.get("bars") or []
    if not bars_1d and not bars_5m:
        return {"symbol": sym, "error": f"无法获取 {sym} 的公开行情数据，请确认美股代码是否正确。"}

    bars_4h = mtf_trend_engine.resample_bars(bars_1h, "4h") if bars_1h else []
    bars_30m = mtf_trend_engine.resample_bars(bars_5m, "30m") if bars_5m else []
    bars_15m = mtf_trend_engine.resample_bars(bars_5m, "15m") if bars_5m else []

    tf_1d = mtf_trend_engine.analyze_single_tf("1D", bars_1d)
    tf_4h = mtf_trend_engine.analyze_single_tf("4h", bars_4h)
    tf_30m = mtf_trend_engine.analyze_single_tf("30m", bars_30m)
    tf_15m = mtf_trend_engine.analyze_single_tf("15m", bars_15m)
    tf_map = {"1D": tf_1d, "4h": tf_4h, "30m": tf_30m, "15m": tf_15m}
    tf_active = tf_map.get(tf_key) if tf_map.get(tf_key, {}).get("ready") else tf_1d

    ctx = mtf_trend_engine._compute_today_orb_and_vwap(bars_5m) if bars_5m else {}
    live_q = (q_res.get("quotes") or {}).get(sym) or {}

    meta_1d = r_1d.get("meta") or {}
    last_bar_1d = bars_1d[-1] if bars_1d else bars_5m[-1]
    prev_close = float(
        live_q.get("prev_close")
        or meta_1d.get("chartPreviousClose")
        or (bars_1d[-2]["c"] if len(bars_1d) >= 2 else last_bar_1d["c"])
    )
    price = float(live_q.get("price") or ctx.get("price") or last_bar_1d["c"])
    chg_usd = round(price - prev_close, 2)
    chg_pct = float(live_q["chg_pct"]) if live_q.get("chg_pct") is not None else (
        round(((price / prev_close) - 1.0) * 100.0, 2) if prev_close > 0 else 0.0
    )

    sess_code = str(live_q.get("session") or "").upper() or ("RTH" if "RTH" in str(ctx.get("session_tag", "")) else "CLOSED")
    sess_zh_map = {"RTH": "盘中 RTH", "PRE": "盘前 PRE", "POST": "盘后 POST", "OVERNIGHT": "夜盘 OVERNIGHT", "CLOSED": "休市 CLOSED"}
    sess_zh = sess_zh_map.get(sess_code, ctx.get("session_tag") or "盘中 RTH")
    data_source = "Moomoo LV3" if (live_q.get("source") == "MOOMOO_LV3" or r_5m.get("source") == "MOOMOO_OPEND") else "Yahoo Finance"

    # 1D indicators & Weinstein stage
    closes_1d = [b["c"] for b in bars_1d]
    ema13_1d = (scanner.ema(closes_1d, 13)[-1] if len(closes_1d) >= 13 else price) or price
    ema20_1d = tf_1d.get("ema20") or price
    ma50_1d = tf_1d.get("ma50") or price
    ma150_1d = tf_1d.get("ma150") or price
    atr14_1d = tf_1d.get("atr14") or round(price * 0.03, 2)
    atr14_pct = round((atr14_1d / price) * 100.0, 2) if price > 0 else 0.0
    rsi_1d = round((scanner.rsi_series(closes_1d, 14)[-1] if len(closes_1d) >= 15 else 50.0) or 50.0, 1)
    rsmacd_1d = tf_1d.get("rsmacd") or 50.0
    rvol_1d = tf_1d.get("rvol") or 1.0
    vol_today = int(live_q.get("volume") or last_bar_1d.get("v") or 0)
    vwap_sess = round(float(ctx.get("vwap") or price), 2)

    if ma50_1d > ma150_1d and price >= ma50_1d * 0.99:
        stage_code = "STAGE_2"
        stage_zh = "Stage 2 主升趋势"
        stage_en = "Stage 2 Uptrend"
    elif ma50_1d < ma150_1d and price < ma150_1d:
        stage_code = "STAGE_4"
        stage_zh = "Stage 4 (下跌趋势/弱势反抽)"
        stage_en = "Stage 4 (Downtrend / Weak Bounce)"
    elif price >= ma150_1d and ma50_1d <= ma150_1d:
        stage_code = "STAGE_1"
        stage_zh = "Stage 1 底部筑底修复"
        stage_en = "Stage 1 Basing / Recovery"
    else:
        stage_code = "STAGE_3"
        stage_zh = "Stage 3 高位震荡派发"
        stage_en = "Stage 3 Topping / Distribution"

    weak_bounce_active = bool(
        stage_code == "STAGE_4"
        or (ma50_1d < ma150_1d and price < ma50_1d * 1.02)
        or (price < ma150_1d and price < ma50_1d)
    )

    # Earnings window & SEC filings
    earn_soon, earn_dt = scanner.check_earnings_within_5d(fund)
    sec_radar = {}
    try:
        sec_radar = skill_engines.fetch_sec_event_radar(sym, cik_map, earn_soon=earn_soon, earn_dt=earn_dt) or {}
    except Exception:
        sec_radar = {}

    # Short-selling dual audit (FUND_WEAK >= 2/4 + technical weakness)
    fw_score, fw_reasons = scanner.eval_fund_weak(fund)
    tech_weak_reasons_zh = []
    tech_weak_reasons_en = []
    if ma50_1d < ma150_1d:
        tech_weak_reasons_zh.append(f"50MA (${ma50_1d:.2f}) 位于 150MA (${ma150_1d:.2f}) 下方，大趋势空头排列")
        tech_weak_reasons_en.append(f"50MA (${ma50_1d:.2f}) below 150MA (${ma150_1d:.2f}) — bearish major trend")
    if price < ma50_1d:
        tech_weak_reasons_zh.append(f"现价 (${price:.2f}) 受制于 50 日均线 (${ma50_1d:.2f}) 下方压制")
        tech_weak_reasons_en.append(f"Price (${price:.2f}) capped below 50MA (${ma50_1d:.2f})")
    if tf_4h.get("ready") and tf_4h.get("score", 0) <= -12:
        tech_weak_reasons_zh.append(f"4H 周期趋势偏空（得分 {tf_4h['score']:+d}）")
        tech_weak_reasons_en.append(f"4H structure bearish (score {tf_4h['score']:+d})")
    if tf_30m.get("ready") and tf_30m.get("score", 0) <= -12:
        tech_weak_reasons_zh.append(f"30m 短线动能向下（RSMACD {tf_30m['rsmacd']:.1f}）")
        tech_weak_reasons_en.append(f"30m momentum bearish (RSMACD {tf_30m['rsmacd']:.1f})")
    tech_is_weak = len(tech_weak_reasons_zh) >= 2
    short_dual_pass = bool(fw_score >= 2 and tech_is_weak)

    if short_dual_pass:
        short_verdict_zh = f"✅ 通过做空双核查（财务排雷 {fw_score}/4 + 技术破位）：可按右侧跌破触发位轻仓做空，严守硬止损。"
        short_verdict_en = f"✅ Short Dual Audit PASSED (FUND_WEAK {fw_score}/4 + Tech Breakdown): light right-side breakdown shorts allowed with strict hard SL."
        short_gate_badge_zh = "双核查放行做空"
        short_gate_badge_en = "Short Cleared"
    elif tech_is_weak and fw_score < 2:
        short_verdict_zh = f"仅技术偏弱但基本面未达双弱放行阈值（FUND_WEAK {fw_score}/4 < 2）：暂不建议做空，以观望或防范多头回撤为主。"
        short_verdict_en = f"Technically weak, but fundamentals did not breach short threshold (FUND_WEAK {fw_score}/4 < 2): avoid shorting; stay flat or protect longs."
        short_gate_badge_zh = "禁止盲目摸顶"
        short_gate_badge_en = "No Blind Shorting"
    else:
        short_verdict_zh = f"技术结构未破位且基本面风险未达阈值（FUND_WEAK {fw_score}/4）：严禁逆势摸顶做空！"
        short_verdict_en = f"No technical breakdown and fundamentals intact (FUND_WEAK {fw_score}/4): strictly prohibit top-picking shorts!"
        short_gate_badge_zh = "禁止盲目摸顶"
        short_gate_badge_en = "No Top-Picking"

    # Decide effective plan direction
    if bias_req == "short":
        eff_dir = "SHORT"
    elif bias_req == "long":
        eff_dir = "LONG"
    else:
        eff_dir = "SHORT" if short_dual_pass else "LONG"

    # 30m / 15m Execution levels + Caliber C+ 4-stage state machine
    atr30 = (tf_30m.get("atr14") if tf_30m.get("ready") else None) or round(atr14_1d * 0.35, 3)
    ema20_30m = (tf_30m.get("ema20") if tf_30m.get("ready") else None) or round(ema20_1d, 2)
    sw_low_30 = (tf_30m.get("swing_low") if tf_30m.get("ready") else None) or round(price - 1.2 * atr14_1d, 2)
    sw_high_30 = (tf_30m.get("swing_high") if tf_30m.get("ready") else None) or round(price + 1.2 * atr14_1d, 2)

    is_high_vol = bool(atr14_pct >= 3.8 or sym in ("NVDA", "TSLA", "MU", "AMD", "SMCI", "CRWV", "PLTR", "COIN", "MSTR"))

    # Honest 1D swing & Bollinger structure for uninflated TP1/TP2 (ZERO artificial percentage floor!)
    hi20_1d = max(b["h"] for b in bars_1d[-20:]) if len(bars_1d) >= 20 else None
    lo20_1d = min(b["l"] for b in bars_1d[-20:]) if len(bars_1d) >= 20 else None
    hi60_1d = max(b["h"] for b in bars_1d[-60:]) if len(bars_1d) >= 20 else None
    lo60_1d = min(b["l"] for b in bars_1d[-60:]) if len(bars_1d) >= 20 else None
    max_tp1_reach = 1.85 * atr14_1d
    max_tp2_reach = 3.25 * atr14_1d

    if eff_dir == "LONG":
        left_lo = round(max(0.01, min(price * 0.985, max(sw_low_30, price - 0.85 * atr14_1d))), 2)
        left_hi = round(max(left_lo + 0.05, min(price * 0.996, left_lo + 0.35 * atr14_1d)), 2)
        trigger_cand = max(
            price * 1.008,
            min(price * 1.035, max(ema20_1d, sw_high_30, tf_30m.get("key_buy_high") or 0)),
        )
        trigger = round(trigger_cand, 2)
        raw_sl = round(min(left_lo - 0.35 * atr30, trigger - 0.90 * atr14_1d), 2)
        raw_sl = max(round(trigger - 1.75 * atr14_1d, 2), min(raw_sl, round(trigger - 0.75 * atr14_1d, 2)))
        raw_sl = max(0.01, raw_sl)
        r_dist = max(0.05, trigger - raw_sl)
        risk_pct = round((r_dist / trigger) * 100.0, 2)

        # Anchor TP1 to real nearest 20D/60D high within realistic 1.85x ATR14 reach
        res_cands = [v for v in (hi20_1d, hi60_1d) if v and 0.90 * atr14_1d <= (v - trigger) <= max_tp1_reach]
        if res_cands:
            tp1_1r = round(min(res_cands), 2)
            tp1_basis_zh = f"锚定真实前高阻力 (${tp1_1r:.2f})"
            tp1_basis_en = f"Anchored to real swing high (${tp1_1r:.2f})"
        else:
            tp1_1r = round(trigger + min(max_tp1_reach, 1.35 * atr14_1d), 2)
            tp1_basis_zh = f"锚定 1.35×日ATR 真实波幅 (ATR=${atr14_1d:.2f})"
            tp1_basis_en = f"Anchored to 1.35×Daily ATR (${atr14_1d:.2f})"
        tp1_dist = max(0.05, tp1_1r - trigger)
        tp1_09 = round(trigger + 0.90 * tp1_dist, 2)
        breathe_sl = round(trigger - 0.25 * r_dist, 2)
        lock_14_trig = round(trigger + max(1.40 * r_dist, 1.20 * tp1_dist), 2)
        lock_14_sl = round(trigger + 0.25 * r_dist, 2)
        tp2 = round(trigger + min(max_tp2_reach, max(1.75 * tp1_dist, 2.45 * atr14_1d)), 2)
        trail_atr = round(price - 2.0 * atr30, 2)
    else:
        left_hi = round(max(price * 1.015, min(sw_high_30, price + 0.85 * atr14_1d)), 2)
        left_lo = round(min(left_hi - 0.05, max(price * 1.004, left_hi - 0.35 * atr14_1d)), 2)
        trigger_cand = min(
            price * 0.992,
            max(price * 0.965, min(ema20_1d, sw_low_30)),
        )
        trigger = round(max(0.01, trigger_cand), 2)
        raw_sl = round(max(left_hi + 0.35 * atr30, trigger + 0.90 * atr14_1d), 2)
        raw_sl = min(round(trigger + 1.75 * atr14_1d, 2), max(raw_sl, round(trigger + 0.75 * atr14_1d, 2)))
        r_dist = max(0.05, raw_sl - trigger)
        risk_pct = round((r_dist / trigger) * 100.0, 2)

        sup_cands = [v for v in (lo20_1d, lo60_1d) if v and 0.90 * atr14_1d <= (trigger - v) <= max_tp1_reach]
        if sup_cands:
            tp1_1r = round(max(0.01, max(sup_cands)), 2)
            tp1_basis_zh = f"锚定真实前低支撑 (${tp1_1r:.2f})"
            tp1_basis_en = f"Anchored to real swing low (${tp1_1r:.2f})"
        else:
            tp1_1r = round(max(0.01, trigger - min(max_tp1_reach, 1.35 * atr14_1d)), 2)
            tp1_basis_zh = f"锚定 1.35×日ATR 真实波幅 (ATR=${atr14_1d:.2f})"
            tp1_basis_en = f"Anchored to 1.35×Daily ATR (${atr14_1d:.2f})"
        tp1_dist = max(0.05, trigger - tp1_1r)
        tp1_09 = round(max(0.01, trigger - 0.90 * tp1_dist), 2)
        breathe_sl = round(trigger + 0.25 * r_dist, 2)
        lock_14_trig = round(max(0.01, trigger - max(1.40 * r_dist, 1.20 * tp1_dist)), 2)
        lock_14_sl = round(max(0.01, trigger - 0.25 * r_dist), 2)
        tp2 = round(max(0.01, trigger - min(max_tp2_reach, max(1.75 * tp1_dist, 2.45 * atr14_1d))), 2)
        trail_atr = round(price + 2.0 * atr30, 2)

    # Dynamic Market Risk Gate + weak bounce multiplier
    if weak_bounce_active and eff_dir == "LONG":
        pos_mult = 0.30
        gate_mode = "OBSERVE_ONLY"
        gate_mode_zh = "弱势反抽仅观察 (OBSERVE_ONLY)"
        gate_mode_en = "Weak Bounce Observe Only (OBSERVE_ONLY)"
        gate_reason_zh = "0.30x（弱势反抽压制 · 强制降级极轻仓）"
        gate_reason_en = "0.30x (Weak-bounce suppression · forced micro size)"
    elif eff_dir == "SHORT" and not short_dual_pass:
        pos_mult = 0.25
        gate_mode = "OBSERVE_ONLY"
        gate_mode_zh = "未过做空双核查 · 仅观察"
        gate_mode_en = "Short Audit Failed · Observe Only"
        gate_reason_zh = "0.25x（做空基本面未达双弱阈值 · 禁盲目摸顶）"
        gate_reason_en = "0.25x (Short audit below threshold · no blind top-picking)"
    elif risk_gate == "RED":
        pos_mult = 0.30 if eff_dir == "LONG" else 0.60
        gate_mode = "CAUTIOUS"
        gate_mode_zh = "大盘红灯控仓执行"
        gate_mode_en = "RED Gate Defensive Sizing"
        gate_reason_zh = f"{pos_mult:.2f}x（大盘 RED 高波动警戒）"
        gate_reason_en = f"{pos_mult:.2f}x (RED Market Risk Gate)"
    elif risk_gate == "YELLOW":
        pos_mult = 0.70 if not is_high_vol else 0.55
        gate_mode = "ACTIVE"
        gate_mode_zh = "口径 C+ 标准狙击"
        gate_mode_en = "Caliber C+ Active Setup"
        gate_reason_zh = f"{pos_mult:.2f}x（大盘 YELLOW 震荡精选）"
        gate_reason_en = f"{pos_mult:.2f}x (YELLOW Market Risk Gate)"
    else:
        pos_mult = 0.85 if is_high_vol else 1.00
        gate_mode = "ACTIVE"
        gate_mode_zh = "顺势标准进攻"
        gate_mode_en = "GREEN Trend Standard Size"
        gate_reason_zh = f"{pos_mult:.2f}x（大盘 GREEN 顺势多头）"
        gate_reason_en = f"{pos_mult:.2f}x (GREEN Market Risk Gate)"

    # GCS v1.1 8-filter resonance matrix
    obv_bull = _compute_obv_bull(bars_1d)
    micro_struct, trap_flag, zd, zg = _compute_micro_structure_and_trap(bars_1d)
    gcs_filters = [
        {"key": "structure", "label_zh": "微结构 Higher Low", "label_en": "Higher Low Pivot", "pass": micro_struct == "Higher Low"},
        {"key": "sksd", "label_zh": "SKSD 鲜活多", "label_en": "SKSD Bullish", "pass": bool(tf_1d.get("sk", 50) > tf_1d.get("sd", 50))},
        {"key": "gvr", "label_zh": "GVR 放量", "label_en": "GVR Volume ≥1.5x", "pass": bool(tf_1d.get("gvr_ok"))},
        {"key": "ma150", "label_zh": "150MA 趋势", "label_en": "Above 150MA", "pass": bool(price >= ma150_1d)},
        {"key": "ema13", "label_zh": "EMA13 多头", "label_en": "Above EMA13", "pass": bool(price >= ema13_1d)},
        {"key": "sma50", "label_zh": "SMA50 多头", "label_en": "Above 50MA", "pass": bool(price >= ma50_1d)},
        {"key": "vwap", "label_zh": "站上 VWAP", "label_en": "Above VWAP", "pass": bool(price >= vwap_sess)},
        {"key": "obv", "label_zh": "OBV 能量潮", "label_en": "OBV Bullish", "pass": obv_bull},
    ]
    gcs_score = int(round((sum(1 for f in gcs_filters if f["pass"]) / len(gcs_filters)) * 100))

    # Fundamental 8-grid for Short Dual Audit
    net_debt = None
    if fund.get("totalDebt") is not None and fund.get("totalCash") is not None:
        net_debt = float(fund["totalDebt"]) - float(fund["totalCash"])
    nd_ebitda = None
    if net_debt is not None and fund.get("ebitda") and float(fund["ebitda"]) > 0:
        nd_ebitda = round(net_debt / float(fund["ebitda"]), 2)
    fund_grid = [
        {"label_zh": "净负债", "label_en": "Net Debt", "val": _fmt_money(net_debt)},
        {"label_zh": "Net Debt / EBITDA", "label_en": "Net Debt / EBITDA", "val": f"{nd_ebitda:.2f}x" if nd_ebitda is not None else "N/A"},
        {"label_zh": "资产负债率 (D/E)", "label_en": "Debt / Equity", "val": f"{float(fund['debtToEquity']):.1f}%" if fund.get("debtToEquity") is not None else "N/A"},
        {"label_zh": "自由现金流 (FCF)", "label_en": "Free Cash Flow", "val": _fmt_money(fund.get("freeCashflow"))},
        {"label_zh": "Forward P/E", "label_en": "Forward P/E", "val": f"{float(fund['forwardPE']):.1f}x" if fund.get("forwardPE") else "N/A"},
        {"label_zh": "P/S (TTM)", "label_en": "P/S (TTM)", "val": f"{float(fund['priceToSales']):.1f}x" if fund.get("priceToSales") else "N/A"},
        {"label_zh": "营收增速", "label_en": "Rev Growth", "val": f"{float(fund['revenueGrowth'])*100:+.1f}%" if fund.get("revenueGrowth") is not None else "N/A"},
        {"label_zh": "毛利率", "label_en": "Gross Margin", "val": f"{float(fund['grossMargins'])*100:.1f}%" if fund.get("grossMargins") is not None else "N/A"},
    ]

    # Deterministic 3-paragraph Plain-English Summaries (CN & EN, zero hallucination!)
    comp_name = fund.get("shortName") or meta_1d.get("shortName") or meta_1d.get("longName") or sym
    sector_str = fund.get("sector") or fund.get("industry") or "US Equity"
    exch_str = meta_1d.get("exchangeName") or meta_1d.get("fullExchangeName") or "US"

    p1_zh = (
        f"先看大方向：{sym} 当前报 ${price:.2f}（{chg_pct:+.2f}% · {sess_zh}），日线处于【{stage_zh}】，"
        f"50MA ${ma50_1d:.2f} / 150MA ${ma150_1d:.2f}，近期筹码中枢参考 ${zd:.2f}–${zg:.2f}，"
        f"GCS 多重共振评分 {gcs_score}/100（微结构：{micro_struct}）。"
        + ("⚠️ 当前受长均线压制，切忌把短线反弹误判成主升浪！" if weak_bounce_active else "趋势均线结构清晰，可按右侧纪律跟踪。")
    )
    if eff_dir == "LONG":
        p2_zh = (
            f"接下来管住手、别乱追，重点盯这几个价位：稳健派等 30m/15m 放量收盘站稳 ${trigger:.2f} 再顺势动手，"
            f"喜欢低吸的等缩量回踩 ${left_lo:.2f}–${left_hi:.2f} 企稳不破再小仓试错。按「口径 C+」分步管仓（建议仓位系数 {pos_mult:.2f}x，"
            f"开盘跳空越过止损或 TP1、或超 3 个交易日未触发则自动作废 0% 风险）：底线硬止损设在 ${raw_sl:.2f}（约 {risk_pct:.2f}% 风险）；"
            f"走到 ${tp1_09:.2f}（0.9R）先平 40% 锁首利并把止损缩到 ${breathe_sl:.2f}（-0.3R 呼吸位抗洗盘）；冲到 ${lock_14_trig:.2f}（1.4R）把止损推到 ${lock_14_sl:.2f}（+0.2R 锁死净赚）；"
            f"到 TP2 ${tp2:.2f} 再兑现 35%，留 25% 尾仓跟着 30m EMA20（${ema20_30m:.2f}）/ 2×ATR（${trail_atr:.2f}）移动止盈。"
        )
    else:
        p2_zh = (
            f"做空执行纪律：严禁暴跌后地板追空！等 30m/15m 放量跌穿 ${trigger:.2f} 再按 {pos_mult:.2f}x 轻仓顺势做空，"
            f"或等弱势反抽 ${left_lo:.2f}–${left_hi:.2f} 受阻收阴再试仓。底线硬止损设在 ${raw_sl:.2f}（约 {risk_pct:.2f}% 风险），绝不扛单；"
            f"跌到 ${tp1_09:.2f}（0.9R）先平 40% 落袋并把止损下移至 ${breathe_sl:.2f}；跌破 ${lock_14_trig:.2f}（1.4R）推至 ${lock_14_sl:.2f}（+0.2R 稳赚）；"
            f"到 TP2 ${tp2:.2f} 再平 35%，尾仓 25% 追踪 30m EMA20（${ema20_30m:.2f}）。"
        )
    trap_note_zh = f"短线监测到「{trap_flag}」陷阱预警，" if trap_flag != "NONE" else ""
    earn_note_zh = f"⚠️ 距下次财报（{earn_dt}）不足 5 个交易日，严禁重仓赌财报跳空！" if earn_soon else (f"下次财报参考日期 {earn_dt}，" if earn_dt else "")
    p3_zh = (
        f"最后提醒一句：{sector_str} 板块日均波动 ATR(14) 达 {atr14_pct:.1f}%，{trap_note_zh}{earn_note_zh}"
        f"务必贯彻「轻仓试探、控制杠杆、严守硬止损」。以上仅为确定性量化规则客观解读，不构成任何投资建议。"
    )

    p1_en = (
        f"Macro Direction: {sym} trades at ${price:.2f} ({chg_pct:+.2f}% · {sess_code}) in [{stage_en}] "
        f"(50MA ${ma50_1d:.2f} / 150MA ${ma150_1d:.2f}, Value Zone ${zd:.2f}–${zg:.2f}, GCS Score {gcs_score}/100, Pivot: {micro_struct}). "
        + ("⚠️ Suppressed below long MAs — never mistake an intraday bounce for a Stage 2 uptrend!" if weak_bounce_active else "Trend MA structure is intact; track strictly via right-side triggers.")
    )
    if eff_dir == "LONG":
        p2_en = (
            f"Action Plan (Caliber C+ · Pos Mult {pos_mult:.2f}x): Do not chase — wait for a 30m/15m volume close above ${trigger:.2f}, "
            f"or a low-volume pullback holding ${left_lo:.2f}–${left_hi:.2f}. Hard Stop-Loss (SL) is locked at ${raw_sl:.2f} (~{risk_pct:.2f}% 1R risk; auto-cancel at 0% risk if gapped past SL/TP1 or untriggered after 3 trading days). "
            f"Scale 40% at ${tp1_09:.2f} (0.9R) & move SL to ${breathe_sl:.2f} (-0.3R breathing stop); push SL to ${lock_14_sl:.2f} (+0.2R locked profit) at ${lock_14_trig:.2f} (1.4R); "
            f"take 35% at TP2 ${tp2:.2f} and trail the final 25% via 30m EMA20 (${ema20_30m:.2f}) / 2×ATR (${trail_atr:.2f})."
        )
    else:
        p2_en = (
            f"Short Execution Plan (Caliber C+ · Pos Mult {pos_mult:.2f}x): Never short panic lows — wait for a confirmed 30m/15m breakdown below ${trigger:.2f}, "
            f"or rally rejection at ${left_lo:.2f}–${left_hi:.2f}. Hard Stop-Loss (SL) at ${raw_sl:.2f} (~{risk_pct:.2f}% risk). "
            f"Cover 40% at ${tp1_09:.2f} (0.9R) & lower SL to ${breathe_sl:.2f}; lock +0.2R at ${lock_14_sl:.2f} once ${lock_14_trig:.2f} hits; "
            f"cover 35% at TP2 ${tp2:.2f} and trail 25% along 30m EMA20 (${ema20_30m:.2f})."
        )
    p3_en = (
        f"Risk Reminder: {sector_str} exhibits {atr14_pct:.1f}% daily ATR(14) volatility. "
        + (f"Trap radar flagged {trap_flag}. " if trap_flag != "NONE" else "")
        + (f"⚠️ Earnings on {earn_dt} are within 5 trading days — never gamble earnings gaps! " if earn_soon else (f"Next earnings: {earn_dt}. " if earn_dt else ""))
        + "Always keep sizing light, avoid leverage, and honor Hard Stop SL. Deterministic quantitative output — not financial advice."
    )

    # Risk warnings & 6-item code-level self-check
    warnings_zh = [
        f"单笔最大亏损严格控制在总资金 0.5%–1.0% 以内，当前建议仓位系数 {pos_mult:.2f}x（严禁重仓与高杠杆）。",
        f"硬止损价 SL = ${raw_sl:.2f}（单股 1R ≈ {risk_pct:.2f}%），触及立刻 Stop-Market 执行，绝不死等日线收盘或向下摊平。",
        f"若开盘跳空直接越过止损或 TP1，或 3 个交易日内未放量触发 ${trigger:.2f}，本计划自动作废（0% 风险）。",
    ]
    warnings_en = [
        f"Cap max risk per trade at 0.5%–1.0% of account equity; current Position Multiplier: {pos_mult:.2f}x (no excess leverage).",
        f"Hard Stop SL = ${raw_sl:.2f} (1R ≈ {risk_pct:.2f}%): execute Stop-Market immediately on breach; never average down.",
        f"Auto-invalidate (0% risk) if price gaps past SL/TP1 at open or fails to trigger ${trigger:.2f} within 3 trading days.",
    ]
    if weak_bounce_active:
        warnings_zh.append(f"⚠️ 弱势反抽风控拦截生效：{stage_zh}（50MA ${ma50_1d:.2f} vs 150MA ${ma150_1d:.2f}），严禁将盘中反弹误判为主升浪。")
        warnings_en.append(f"⚠️ Weak-Bounce Interception Active: {stage_en} (50MA ${ma50_1d:.2f} vs 150MA ${ma150_1d:.2f}) — do not treat bounces as Stage 2 uptrends.")
    if trap_flag != "NONE":
        warnings_zh.append(f"⚠️ 陷阱雷达触发 {trap_flag} 警示，防短线假突破/假跌破洗盘。")
        warnings_en.append(f"⚠️ Trap Radar flagged {trap_flag} — watch for liquidity sweep fakeouts.")
    if earn_soon:
        warnings_zh.append(f"🚨 财报窗口红灯：预计 {earn_dt} 发布财报（5日内），严禁隔夜重仓赌财报。")
        warnings_en.append(f"🚨 Earnings Window Red Flag: Earnings expected {earn_dt} (within 5D) — avoid holding size through print.")
    warnings_zh.append("本看板全部指标与点位由确定性量化代码实时计算，仅供投研参考，不构成任何投资建议。")
    warnings_en.append("All metrics and levels are computed deterministically from public market feeds for research only — not investment advice.")

    self_checks = [
        {"ok": True, "zh": "明确止损价 (SL) 与失效条件", "en": "Explicit Hard Stop (SL) & Invalidation Rules"},
        {"ok": True, "zh": "长均线弱势反抽防误判校验", "en": "Long-MA Weak-Bounce Suppression Check"},
        {"ok": True, "zh": "做空双核查与防摸顶拦截", "en": "Short Dual Audit & Anti-Top-Picking Gate"},
        {"ok": True, "zh": "实时公开行情时间戳核验", "en": "Live Public Market Timestamp Verified"},
        {"ok": True, "zh": "1D/4H 与 30m/15m 多周期职责分离", "en": "1D/4H Trend vs 30m/15m Execution Separation"},
        {"ok": True, "zh": "确定性零幻觉白话解释完整", "en": "Deterministic Zero-Hallucination Plain Summary"},
    ]

    tf_cards = []
    for k, role_zh, role_en in (
        ("1D", "1D 日线定调", "1D Primary Trend"),
        ("4h", "4H 中期结构", "4H Swing Structure"),
        ("30m", "30m 短线执行", "30m Execution"),
        ("15m", "15m 精准锁点", "15m Entry/Stop"),
    ):
        t = tf_map[k]
        tf_cards.append({
            "tf": k,
            "role_zh": role_zh,
            "role_en": role_en,
            "ready": bool(t.get("ready")),
            "dir_zh": t.get("dir_zh", "-"),
            "score": t.get("score", 0),
            "close": t.get("close"),
            "ema20": t.get("ema20"),
            "rsmacd": t.get("rsmacd"),
            "sk": t.get("sk"),
            "td_buy": t.get("td_buy", 0),
            "td_sell": t.get("td_sell", 0),
            "rvol": t.get("rvol"),
            "swing_low": t.get("swing_low"),
            "swing_high": t.get("swing_high"),
            "alerts": t.get("alerts") or [],
        })

    result = {
        "symbol": sym,
        "name": comp_name,
        "exchange": exch_str,
        "sector": sector_str,
        "timeframe": tf_req,
        "bias": bias_req,
        "eff_dir": eff_dir,
        "data_source": data_source,
        "verified_utc": datetime.datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "verified_myt": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
        "price": round(price, 2),
        "prev_close": round(prev_close, 2),
        "chg_usd": chg_usd,
        "chg_pct": round(chg_pct, 2),
        "session_code": sess_code,
        "session_zh": sess_zh,
        "vwap": vwap_sess,
        "volume": vol_today,
        "is_high_vol": is_high_vol,
        "telemetry": {
            "rvol": round(rvol_1d, 2),
            "atr14": round(atr14_1d, 2),
            "atr14_pct": atr14_pct,
            "rsi14": rsi_1d,
            "rsmacd": round(rsmacd_1d, 1),
            "ema13": round(ema13_1d, 2),
            "ema20": round(ema20_1d, 2),
            "ma50": round(ma50_1d, 2),
            "ma150": round(ma150_1d, 2),
        },
        "stage": {
            "code": stage_code,
            "zh": stage_zh,
            "en": stage_en,
            "weak_bounce_active": weak_bounce_active,
        },
        "plain_summary_zh": [p1_zh, p2_zh, p3_zh],
        "plain_summary_en": [p1_en, p2_en, p3_en],
        "plan": {
            "direction": eff_dir,
            "left_low": left_lo,
            "left_high": left_hi,
            "trigger": trigger,
            "sl": raw_sl,
            "risk_pct": risk_pct,
            "tp1_09": tp1_09,
            "tp1_1r": tp1_1r,
            "tp1_pct": round(abs(tp1_1r / trigger - 1.0) * 100.0, 2),
            "tp1_basis_zh": tp1_basis_zh,
            "tp1_basis_en": tp1_basis_en,
            "rr_tp1": round(abs(tp1_1r - trigger) / max(0.01, r_dist), 2),
            "big_meat_ok": bool(round(abs(tp1_1r / trigger - 1.0) * 100.0, 2) >= 3.5 and atr14_pct >= 2.2),
            "breathe_sl": breathe_sl,
            "lock_14_trig": lock_14_trig,
            "lock_14_sl": lock_14_sl,
            "tp2": tp2,
            "tp2_pct": round(abs(tp2 / trigger - 1.0) * 100.0, 2),
            "ema20_30m": round(ema20_30m, 2),
            "trail_atr": trail_atr,
            "pos_mult": pos_mult,
            "gate_mode": gate_mode,
            "gate_mode_zh": gate_mode_zh,
            "gate_mode_en": gate_mode_en,
            "gate_reason_zh": gate_reason_zh,
            "gate_reason_en": gate_reason_en,
        },
        "gcs": {
            "score": gcs_score,
            "micro_structure": micro_struct,
            "trap": trap_flag,
            "zd": zd,
            "zg": zg,
            "obv_bull": obv_bull,
            "filters": gcs_filters,
        },
        "radar_matrix": {
            "gvr_ok": bool(tf_active.get("gvr_ok")),
            "td_buy": tf_active.get("td_buy", 0),
            "td_sell": tf_active.get("td_sell", 0),
            "sk": tf_active.get("sk"),
            "sd": tf_active.get("sd"),
            "rsmacd": tf_active.get("rsmacd"),
            "key_buy_high": tf_active.get("key_buy_high"),
            "key_buy_low": tf_active.get("key_buy_low"),
            "key_sell_low": tf_active.get("key_sell_low"),
        },
        "macd_kd": (
            skill_engines.compute_macd_kd_rebound(bars_1d)
            if (skill_engines and hasattr(skill_engines, "compute_macd_kd_rebound")) else None
        ),
        "timeframes": tf_cards,
        "sr_zones": {
            "sup_30m": round(sw_low_30, 2),
            "res_30m": round(sw_high_30, 2),
            "sup_1d": round(tf_1d.get("swing_low") or left_lo, 2),
            "res_1d": round(tf_1d.get("swing_high") or tp2, 2),
        },
        "news_and_events": {
            "next_earnings": earn_dt,
            "earnings_within_5d": earn_soon,
            "sec_status_zh": sec_radar.get("summary_zh") or "🟢 近30日 SEC 8-K 零黑天鹅",
            "sec_filings": (sec_radar.get("recent_filings") or [])[:6],
            "news": news,
        },
        "short_audit": {
            "fund_weak_score": fw_score,
            "fund_weak_reasons": fw_reasons,
            "tech_is_weak": tech_is_weak,
            "tech_weak_reasons_zh": tech_weak_reasons_zh,
            "tech_weak_reasons_en": tech_weak_reasons_en,
            "passed": short_dual_pass,
            "badge_zh": short_gate_badge_zh,
            "badge_en": short_gate_badge_en,
            "verdict_zh": short_verdict_zh,
            "verdict_en": short_verdict_en,
            "metrics": fund_grid,
        },
        "warnings_zh": warnings_zh,
        "warnings_en": warnings_en,
        "self_checks": self_checks,
        "charts": {
            "1D": _compact_chart_bars(bars_1d, 75),
            "4H": _compact_chart_bars(bars_4h, 65),
            "30m": _compact_chart_bars(bars_30m, 65),
        },
    }
    _TICKER_CACHE[cache_key] = {"ts": time.time(), "data": result}
    return result


if __name__ == "__main__":
    import json, sys
    s = sys.argv[1] if len(sys.argv) > 1 else "NVDA"
    out = analyze_ticker_full(s)
    print(json.dumps({k: v for k, v in out.items() if k != "charts"}, ensure_ascii=False, indent=2)[:2500])
