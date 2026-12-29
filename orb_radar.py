#!/usr/bin/env python3
"""
美股日内 ORB 双向突破 + 防洗盘二次入场引擎 & Telegram 交互式监控雷达
零第三方依赖（纯 Python 3.12 标准库），与 golden-radar-us-sniper 深度联动：
  1. 严格按美东时间 (America/New_York) 09:30-09:45 截取 15m ORB 区间（修复 iloc[:3] 漂移与周末误触发）
  2. 严格限制同一标的每方向最多二次入场 1 次（修复原手册脚本重复触发漏洞）
  3. 计算当日 RTH VWAP、EMA9、EMA20、Wilder ATR(14)（跨 5 日 5m 预热，贴近 TradingView 口径）
  4. 自动联动 live_scan_min.json 今日黄金雷达精选多空标的与 Market Risk Gate 仓位风控
  5. 支持两种运行模式：
     - 模块调用 / CLI 一次性快照扫描：供 scanner.py 与 server.py /api/orb 实时调用
     - 独立 24/7 Telegram 监控雷达：python3 orb_radar.py --bot（需配置 TG_BOT_TOKEN & TG_CHAT_ID）
"""
import argparse
import concurrent.futures
import datetime
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

try:
    import mtf_trend_engine
except ImportError:
    mtf_trend_engine = None

try:
    import market_data_provider
except ImportError:
    market_data_provider = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "watchlist_config.json")
SCAN_DATA_FILE = os.path.join(BASE_DIR, "live_scan_min.json")


def _load_local_dotenv():
    env_path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ and v:
                    os.environ[k] = v
    except Exception:
        pass


_load_local_dotenv()

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")

DEFAULT_CORE_WATCHLIST = ["SPY", "QQQ", "NVDA", "TSLA"]
DEFAULT_EQUITY = 50000.0
DEFAULT_RISK_PCT = 1.0  # 1.0% per trade
DEFAULT_ATR_LEN = 14
DEFAULT_ATR_MULT1 = 0.5
DEFAULT_ATR_MULT2 = 0.2
DEFAULT_SWEEP_MAX_BARS = 3
DEFAULT_RR_RATIO = 2.0

TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")

state_lock = threading.Lock()


def sanitize_ticker(raw):
    s = str(raw or "").strip().upper()
    if s and TICKER_RE.match(s):
        return s
    return None


def load_golden_radar_context(scan_data=None):
    """读取黄金雷达当日精选多空与大盘 Risk Gate，用于自动联动与共振判断。"""
    data = scan_data
    if data is None and os.path.exists(SCAN_DATA_FILE):
        try:
            with open(SCAN_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None
    if not isinstance(data, dict):
        return {
            "market_date": None,
            "risk_gate": "YELLOW",
            "gate_label": "未同步",
            "picks_map": {},
            "pick_symbols": [],
        }

    market = data.get("market") or {}
    risk_gate = market.get("risk_gate", "YELLOW")
    picks_map = {}
    pick_symbols = []
    for direction, arr in (("LONG", data.get("longs") or []), ("SHORT", data.get("shorts") or [])):
        for p in arr:
            sym = sanitize_ticker(p.get("symbol"))
            if not sym:
                continue
            if sym not in picks_map:
                pick_symbols.append(sym)
            picks_map[sym] = {
                "direction": direction,
                "sector": p.get("sector", ""),
                "playbook": p.get("playbook", ""),
                "score": p.get("score"),
                "est_win_rate": p.get("est_win_rate"),
                "pos_mult": (p.get("plan") or {}).get("pos_mult", 1.0),
                "trigger": (p.get("plan") or {}).get("trigger"),
                "sl": (p.get("plan") or {}).get("sl"),
            }
    return {
        "market_date": data.get("market_date"),
        "risk_gate": risk_gate,
        "gate_label": market.get("gate_label", ""),
        "picks_map": picks_map,
        "pick_symbols": pick_symbols,
    }


def load_orb_config(default_symbols=None):
    cfg = {
        "equity": DEFAULT_EQUITY,
        "risk_pct": DEFAULT_RISK_PCT,
        "apply_risk_gate": True,
        "push_mode": "full",  # "full" = 04:00-20:00 ET (ETH+RTH), "rth" = 09:30-16:00 ET
        "watchlist": list(default_symbols or DEFAULT_CORE_WATCHLIST),
        "positions": {},  # {sym: {"direction": "SHORT"|"LONG", "entry": float, "added_at": str}}
        "updated_at": None,
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                if raw.get("equity") is not None:
                    cfg["equity"] = max(100.0, float(raw["equity"]))
                if raw.get("risk_pct") is not None:
                    cfg["risk_pct"] = max(0.1, min(5.0, float(raw["risk_pct"])))
                if raw.get("apply_risk_gate") is not None:
                    cfg["apply_risk_gate"] = bool(raw["apply_risk_gate"])
                if raw.get("push_mode") in ("full", "rth"):
                    cfg["push_mode"] = raw["push_mode"]
                wl = raw.get("watchlist")
                if isinstance(wl, list) and wl:
                    cleaned = []
                    for item in wl:
                        s = sanitize_ticker(item)
                        if s and s not in cleaned:
                            cleaned.append(s)
                    if cleaned:
                        cfg["watchlist"] = cleaned
                pos_raw = raw.get("positions")
                if isinstance(pos_raw, dict):
                    clean_pos = {}
                    for k, v in pos_raw.items():
                        ks = sanitize_ticker(k)
                        if ks and isinstance(v, dict) and v.get("direction") in ("LONG", "SHORT"):
                            try:
                                clean_pos[ks] = {
                                    "direction": v["direction"],
                                    "entry": round(float(v["entry"]), 4),
                                    "added_at": str(v.get("added_at") or ""),
                                }
                            except (TypeError, ValueError):
                                pass
                    cfg["positions"] = clean_pos
                cfg["updated_at"] = raw.get("updated_at")
        except Exception:
            pass
    return cfg


def save_orb_config(cfg):
    clean_pos = {}
    for k, v in (cfg.get("positions") or {}).items():
        if len(clean_pos) >= 15:
            break
        ks = sanitize_ticker(k)
        if ks and isinstance(v, dict) and v.get("direction") in ("LONG", "SHORT"):
            try:
                ev = float(v["entry"])
                if 0 < ev < 1_000_000:
                    clean_pos[ks] = {
                        "direction": v["direction"],
                        "entry": round(ev, 4),
                        "added_at": str(v.get("added_at") or datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M MYT"))[:32],
                    }
            except (TypeError, ValueError):
                pass
    out = {
        "equity": round(max(100.0, min(100_000_000.0, float(cfg.get("equity", DEFAULT_EQUITY)))), 2),
        "risk_pct": round(max(0.1, min(5.0, float(cfg.get("risk_pct", DEFAULT_RISK_PCT)))), 2),
        "apply_risk_gate": bool(cfg.get("apply_risk_gate", True)),
        "push_mode": cfg.get("push_mode") if cfg.get("push_mode") in ("full", "rth") else "full",
        "watchlist": [s for s in (sanitize_ticker(x) for x in cfg.get("watchlist", [])) if s],
        "positions": clean_pos,
        "updated_at": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
    }
    # Deduplicate preserving order and enforce safe cap (<= 30 symbols)
    dedup = []
    for s in out["watchlist"]:
        if s not in dedup and len(dedup) < 30:
            dedup.append(s)
    out["watchlist"] = dedup or list(DEFAULT_CORE_WATCHLIST)
    try:
        tmp_path = CONFIG_FILE + f".tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, CONFIG_FILE)
    except Exception as e:
        print(f"[ORB] Failed to save config: {e}")
    return out


def get_session_status(now_utc=None):
    """计算当前美东与马来西亚全时段交易阶段（覆盖盘前 04:00 至盘后 20:00 ET，自动处理夏/冬令时）。"""
    now_u = now_utc or datetime.datetime.now(tz=datetime.timezone.utc)
    now_et = now_u.astimezone(ET)
    now_myt = now_u.astimezone(MYT)
    is_dst = bool(now_et.dst() and now_et.dst() != datetime.timedelta(0))
    t = now_et.time()
    wd = now_et.weekday()  # 0=Mon .. 6=Sun

    pre_myt = "16:00" if is_dst else "17:00"
    open_myt = "21:30" if is_dst else "22:30"
    orb_end_myt = "21:45" if is_dst else "22:45"
    close_myt = "04:00" if is_dst else "05:00"
    post_end_myt = "08:00" if is_dst else "09:00"

    if wd == 5 or (wd == 6 and t < datetime.time(20, 0)) or (wd == 4 and t >= datetime.time(20, 0)):
        phase = "WEEKEND"
        label = "美股周末休市（24h 支持 /check 查股与复盘快照）"
        tone = "muted"
    elif t < datetime.time(4, 0) or t >= datetime.time(20, 0):
        phase = "OVERNIGHT"
        label = f"🌙 美股 24h 夜盘交易中（Moomoo LV3 实时夜盘报价在线 · 盘前 {pre_myt} MYT / 04:00 ET 接续）"
        tone = "warning"
    elif t < datetime.time(9, 30):
        phase = "PRE_MARKET"
        label = f"🌅 盘前 ETH 监控中（04:00–09:30 ET · 追踪跳空、PMH/PML 与 7周期共振）"
        tone = "warning"
    elif t < datetime.time(9, 45):
        phase = "ORB_BUILD"
        label = f"⏳ 开盘 ORB 构建期（09:30–09:45 ET / {open_myt}–{orb_end_myt} MYT 锁定 15m 区间）"
        tone = "warning"
    elif t < datetime.time(12, 0):
        phase = "PRIME_WINDOW"
        label = f"🔥 早盘主战场（09:45–12:00 ET · ORB 突破 + 7周期共振 + 防反弹盯盘）"
        tone = "success"
    elif t < datetime.time(16, 0):
        phase = "RTH_AFTERNOON"
        label = f"⚡ 午盘/尾盘全时段监控（12:00–16:00 ET · 至 {close_myt} MYT 收盘，持续追踪 7周期反转与止损）"
        tone = "success"
    else:
        phase = "AFTER_HOURS"
        label = f"🌙 盘后 ETH 监控中（16:00–20:00 ET · 至 {post_end_myt} MYT，追踪盘后异动与财报波动）"
        tone = "warning"

    return {
        "et_time": now_et.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "et_date": now_et.strftime("%Y-%m-%d"),
        "myt_time": now_myt.strftime("%Y-%m-%d %H:%M:%S MYT"),
        "is_dst": is_dst,
        "dst_label": "夏令时 (21:30 MYT 开盘)" if is_dst else "冬令时 (22:30 MYT 开盘)",
        "pre_myt": pre_myt,
        "open_myt": open_myt,
        "orb_end_myt": orb_end_myt,
        "close_myt": close_myt,
        "post_end_myt": post_end_myt,
        "phase": phase,
        "label": label,
        "tone": tone,
        "is_trading_day_weekday": wd < 5,
    }


def fetch_5m_bars(symbol, range_str="5d"):
    """拉取 5m RTH K 线（优先 Moomoo OpenD 实时行情，未启用或断线时自动无感降级 Yahoo Finance）。"""
    if market_data_provider is not None:
        return market_data_provider.fetch_kline_bars(
            symbol, range_str=range_str, interval="5m", include_prepost=False
        )
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range={range_str}&interval=5m&includePrePost=false"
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
                return {"symbol": symbol, "bars": [], "meta": {}, "error": "empty result"}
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
                dt_et = datetime.datetime.fromtimestamp(ts[i], tz=ET)
                bars.append({
                    "t": int(ts[i]),
                    "date": dt_et.strftime("%Y-%m-%d"),
                    "hm": dt_et.strftime("%H:%M"),
                    "o": float(o),
                    "h": float(h),
                    "l": float(l),
                    "c": float(c),
                    "v": int(v or 0),
                })
            return {"symbol": symbol, "bars": bars, "meta": meta, "error": None}
        except Exception as e:
            if attempt == 0:
                time.sleep(0.4)
                continue
            return {"symbol": symbol, "bars": [], "meta": {}, "error": str(e)}


def _calc_ema(vals, length):
    out = [None] * len(vals)
    if not vals:
        return out
    k = 2.0 / (length + 1.0)
    ema = vals[0]
    out[0] = ema
    for i in range(1, len(vals)):
        ema = vals[i] * k + ema * (1.0 - k)
        out[i] = ema
    return out


def _calc_rma_atr(bars, length=14):
    """Wilder RMA ATR (与 TradingView ta.atr 一致)."""
    n = len(bars)
    if n == 0:
        return []
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            tr = b["h"] - b["l"]
        else:
            pc = bars[i - 1]["c"]
            tr = max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc))
        trs.append(tr)

    atr = [None] * n
    acc = 0.0
    for i, tr in enumerate(trs):
        if i < length:
            acc += tr
            atr[i] = acc / (i + 1)
        else:
            atr[i] = (atr[i - 1] * (length - 1) + tr) / length
    return atr


def _risk_gate_multiplier(risk_gate, direction, apply_risk_gate):
    if not apply_risk_gate:
        return 1.0
    rg = (risk_gate or "YELLOW").upper()
    if rg == "RED":
        return 0.30 if direction == "LONG" else 0.65
    if rg == "YELLOW":
        return 0.70
    return 1.0


def analyze_symbol_orb(
    symbol,
    equity=DEFAULT_EQUITY,
    risk_pct=DEFAULT_RISK_PCT,
    apply_risk_gate=True,
    risk_gate="YELLOW",
    daily_bias=None,
    atr_len=DEFAULT_ATR_LEN,
    atr_mult1=DEFAULT_ATR_MULT1,
    atr_mult2=DEFAULT_ATR_MULT2,
    sweep_max_bars=DEFAULT_SWEEP_MAX_BARS,
    rr_ratio=DEFAULT_RR_RATIO,
    live_mode=False,
    now_utc=None,
):
    """
    对单只标的执行 5m ORB 双向状态机分析（可同时用于日内实时与收盘回放）。
    严格执行：
      - 仅采用最新美股交易日 09:30-09:45 ET 的 3 根 5m K 线构建 ORB High/Low
      - 仅扫描 09:45-12:00 ET 黄金主战场内已收盘的 5m K 线
      - 同一方向最多 1 次首次突破 + 最多 1 次洗盘二次入场
    """
    fetched = fetch_5m_bars(symbol, range_str="5d")
    bars = fetched["bars"]
    if not bars:
        return {
            "symbol": symbol,
            "error": fetched.get("error") or "无 5m 行情数据",
            "status_code": "ERROR",
            "status_zh": "暂无 5m 数据",
            "daily_bias": daily_bias,
            "bars": [],
            "events": [],
        }

    now_u = now_utc or datetime.datetime.now(tz=datetime.timezone.utc)
    now_ts = int(now_u.timestamp())
    today_et_str = now_u.astimezone(ET).strftime("%Y-%m-%d")

    closes = [b["c"] for b in bars]
    ema9_all = _calc_ema(closes, 9)
    ema20_all = _calc_ema(closes, 20)
    atr_all = _calc_rma_atr(bars, atr_len)

    # Identify latest trading date present in bars
    latest_date = bars[-1]["date"]
    day_indices = [i for i, b in enumerate(bars) if b["date"] == latest_date]
    prev_day_bars = [b for b in bars if b["date"] != latest_date]
    prev_close = prev_day_bars[-1]["c"] if prev_day_bars else bars[day_indices[0]]["o"]

    # Compute intraday VWAP reset at RTH open (09:30 ET) of latest_date
    cum_pv = 0.0
    cum_v = 0.0
    day_rows = []
    for idx in day_indices:
        b = bars[idx]
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        v = b["v"]
        cum_pv += tp * v
        cum_v += v
        vwap = (cum_pv / cum_v) if cum_v > 0 else tp
        day_rows.append({
            "t": b["t"],
            "hm": b["hm"],
            "o": round(b["o"], 4),
            "h": round(b["h"], 4),
            "l": round(b["l"], 4),
            "c": round(b["c"], 4),
            "v": v,
            "vwap": round(vwap, 4),
            "ema9": round(ema9_all[idx], 4) if ema9_all[idx] is not None else None,
            "ema20": round(ema20_all[idx], 4) if ema20_all[idx] is not None else None,
            "atr": round(atr_all[idx], 4) if atr_all[idx] is not None else None,
        })

    # Strictly extract 09:30-09:45 ET bars for 15m ORB
    orb_bars = [r for r in day_rows if "09:30" <= r["hm"] < "09:45"]
    has_post_orb_bar = any(r["hm"] >= "09:45" for r in day_rows)
    orb_closed_by_clock = (latest_date != today_et_str) or (now_u.astimezone(ET).time() >= datetime.time(9, 45))
    orb_ready = bool(orb_bars) and (len(orb_bars) >= 3 or has_post_orb_bar or orb_closed_by_clock)

    orb_high = round(max(r["h"] for r in orb_bars), 4) if orb_bars else None
    orb_low = round(min(r["l"] for r in orb_bars), 4) if orb_bars else None
    orb_range_pct = round((orb_high - orb_low) / orb_low * 100.0, 2) if (orb_high and orb_low and orb_low > 0) else None

    # Dual state machine replay over confirmed 5m bars in 09:45-12:00 ET
    long_fired = False
    long_sweep_watch = False
    long_sweep_bars = 0
    sweep_low = None
    long_reentry_done = False  # Enforces max 1 re-entry per direction

    short_fired = False
    short_sweep_watch = False
    short_sweep_bars = 0
    sweep_high = None
    short_reentry_done = False  # Enforces max 1 re-entry per direction

    events = []
    active_signal = None
    last_confirmed_hm = None
    watch_note = None

    # Compute 5-day Average Daily Range (ADR%) from available 5m bars for Big-Meat elasticity check
    _by_date = {}
    for _b in bars:
        _d = _b["date"]
        if _d not in _by_date:
            _by_date[_d] = {"h": _b["h"], "l": _b["l"], "c": _b["c"]}
        else:
            _by_date[_d]["h"] = max(_by_date[_d]["h"], _b["h"])
            _by_date[_d]["l"] = min(_by_date[_d]["l"], _b["l"])
            _by_date[_d]["c"] = _b["c"]
    _day_ranges = [((v["h"] - v["l"]) / v["c"]) * 100.0 for v in _by_date.values() if v["c"] > 0]
    adr_pct = round(sum(_day_ranges) / len(_day_ranges), 2) if _day_ranges else 3.0

    def make_trade_plan(sig_type, direction, bar_row, stop_price, ref_note):
        entry = bar_row["c"]
        stop = round(stop_price, 2)
        risk_per_share = (entry - stop) if direction == "LONG" else (stop - entry)
        if risk_per_share <= 0:
            risk_per_share = max(0.01, (bar_row["atr"] or entry * 0.005) * 0.5)
            stop = round(entry - risk_per_share if direction == "LONG" else entry + risk_per_share, 2)
        mult = _risk_gate_multiplier(risk_gate, direction, apply_risk_gate)
        eff_risk_usd = round(equity * (risk_pct / 100.0) * mult, 2)
        qty = int(math.floor(eff_risk_usd / risk_per_share)) if risk_per_share > 0 else 0

        # 100% Honest Intraday ORB Target: bounded strictly by real 5-day ADR% (NEVER artificially inflated!)
        # If a stock only moves 0.7%–1.5%/day (e.g. SPY), show its real +0.7%–1.2% room and mark big_meat_ok=False!
        adr_usd = entry * (adr_pct / 100.0)
        tp1_dist = min(1.10 * adr_usd, max(rr_ratio * risk_per_share, 0.75 * adr_usd))
        tp2_dist = min(1.75 * adr_usd, max(1.50 * tp1_dist, 1.35 * adr_usd))
        tp1 = round(entry + tp1_dist if direction == "LONG" else max(0.01, entry - tp1_dist), 2)
        tp2 = round(entry + tp2_dist if direction == "LONG" else max(0.01, entry - tp2_dist), 2)
        tp_2r = tp1
        tp1_pct = round(abs(tp1 - entry) / entry * 100.0, 2) if entry > 0 else 0.0
        tp2_pct = round(abs(tp2 - entry) / entry * 100.0, 2) if entry > 0 else 0.0
        rr_tp1 = round(abs(tp1 - entry) / risk_per_share, 1) if risk_per_share > 0 else 2.0
        big_meat_ok = bool(tp1_pct >= 3.0 and adr_pct >= 3.0)

        risk_pct_price = round(risk_per_share / entry * 100.0, 2) if entry > 0 else 0.0
        pos_value = round(qty * entry, 2)

        bias_dir = (daily_bias or {}).get("direction")
        if bias_dir == direction:
            resonance = "ALIGNED"
            resonance_zh = "🔥 与日线黄金雷达同向共振"
        elif bias_dir in ("LONG", "SHORT"):
            resonance = "CONFLICT"
            resonance_zh = f"⚠️ 逆日线({bias_dir})方向，严控轻仓"
        else:
            resonance = "NEUTRAL"
            resonance_zh = "独立日内动量信号"

        return {
            "type": sig_type,
            "direction": direction,
            "hm": bar_row["hm"],
            "t": bar_row["t"],
            "entry": round(entry, 2),
            "stop": stop,
            "tp_2r": tp_2r,
            "tp1": tp1,
            "tp1_pct": tp1_pct,
            "tp2": tp2,
            "tp2_pct": tp2_pct,
            "rr_tp1": rr_tp1,
            "adr_pct": adr_pct,
            "big_meat_ok": big_meat_ok,
            "risk_per_share": round(risk_per_share, 2),
            "risk_pct_price": risk_pct_price,
            "pos_mult": mult,
            "risk_usd": eff_risk_usd,
            "qty": qty,
            "position_value": pos_value,
            "vwap": round(bar_row["vwap"], 2),
            "atr": round(bar_row["atr"] or 0.0, 2),
            "note": ref_note,
            "resonance": resonance,
            "resonance_zh": resonance_zh,
        }

    if orb_ready and orb_high is not None and orb_low is not None:
        for r in day_rows:
            if not ("09:45" <= r["hm"] < "16:00"):
                continue
            # Exclude still-forming 5m candle if live today
            if latest_date == today_et_str and (r["t"] + 300 > now_ts):
                continue

            last_confirmed_hm = r["hm"]
            c, h, l = r["c"], r["h"], r["l"]
            vwap = r["vwap"]
            atr = r["atr"] or max(h - l, c * 0.004)

            # A. Long branch
            if not long_fired and c > orb_high and c > vwap:
                long_fired = True
                ev = make_trade_plan(
                    "LONG_1", "LONG", r,
                    l - atr_mult1 * atr,
                    f"5m实体收盘站上 ORB High (${orb_high:.2f}) 且 > VWAP (${vwap:.2f})"
                )
                events.append(ev)
                active_signal = ev
                watch_note = None
            elif long_fired and not long_reentry_done and not long_sweep_watch and c < orb_high:
                long_sweep_watch = True
                long_sweep_bars = 0
                sweep_low = l
                watch_note = f"多头洗盘观察中（0/{sweep_max_bars} 根，低点 ${sweep_low:.2f}）"
            elif long_sweep_watch:
                long_sweep_bars += 1
                sweep_low = min(sweep_low, l)
                if long_sweep_bars > sweep_max_bars:
                    long_sweep_watch = False
                    long_reentry_done = True  # Timed out -> do not re-arm indefinitely
                    watch_note = "多头洗盘观察超时失效（本标的不再二次追多）"
                elif c > orb_high and c > vwap:
                    long_sweep_watch = False
                    long_reentry_done = True  # Strictly max 1 re-entry!
                    ev = make_trade_plan(
                        "LONG_2", "LONG", r,
                        sweep_low - atr_mult2 * atr,
                        f"假跌破洗盘(低点 ${sweep_low:.2f})后 {long_sweep_bars} 根K线内强势收回 ORB High & VWAP"
                    )
                    events.append(ev)
                    active_signal = ev
                    watch_note = None
                else:
                    watch_note = f"多头洗盘观察中（{long_sweep_bars}/{sweep_max_bars} 根，洗盘低点 ${sweep_low:.2f}）"

            # B. Symmetric Short branch
            if not short_fired and c < orb_low and c < vwap:
                short_fired = True
                ev = make_trade_plan(
                    "SHORT_1", "SHORT", r,
                    h + atr_mult1 * atr,
                    f"5m实体收盘跌破 ORB Low (${orb_low:.2f}) 且 < VWAP (${vwap:.2f})"
                )
                events.append(ev)
                active_signal = ev
                watch_note = None
            elif short_fired and not short_reentry_done and not short_sweep_watch and c > orb_low:
                short_sweep_watch = True
                short_sweep_bars = 0
                sweep_high = h
                watch_note = f"空头洗盘观察中（0/{sweep_max_bars} 根，高点 ${sweep_high:.2f}）"
            elif short_sweep_watch:
                short_sweep_bars += 1
                sweep_high = max(sweep_high, h)
                if short_sweep_bars > sweep_max_bars:
                    short_sweep_watch = False
                    short_reentry_done = True
                    watch_note = "空头洗盘观察超时失效（本标的不再二次追空）"
                elif c < orb_low and c < vwap:
                    short_sweep_watch = False
                    short_reentry_done = True  # Strictly max 1 re-entry!
                    ev = make_trade_plan(
                        "SHORT_2", "SHORT", r,
                        sweep_high + atr_mult2 * atr,
                        f"假突破诱多(高点 ${sweep_high:.2f})后 {short_sweep_bars} 根K线内跌回 ORB Low & VWAP"
                    )
                    events.append(ev)
                    active_signal = ev
                    watch_note = None
                else:
                    watch_note = f"空头洗盘观察中（{short_sweep_bars}/{sweep_max_bars} 根，诱多高点 ${sweep_high:.2f}）"

    latest_bar = day_rows[-1]
    price = round(latest_bar["c"], 2)
    chg_pct = round((latest_bar["c"] / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else 0.0
    gap_pct = round((day_rows[0]["o"] / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else 0.0

    # Derive current status code & readable label
    if not orb_ready:
        status_code = "BUILDING_ORB"
        status_zh = "等待 09:45 ET 锁定 15m ORB"
    elif long_sweep_watch:
        status_code = "WATCH_LONG_SWEEP"
        status_zh = f"👀 假跌破观察 ({long_sweep_bars}/{sweep_max_bars})"
    elif short_sweep_watch:
        status_code = "WATCH_SHORT_SWEEP"
        status_zh = f"👀 假突破观察 ({short_sweep_bars}/{sweep_max_bars})"
    elif active_signal:
        status_code = active_signal["type"]
        label_map = {
            "LONG_1": "🟢 首次突破做多 (LONG)",
            "LONG_2": "🔵 假跌破收回 · 二次做多",
            "SHORT_1": "🔴 首次跌破做空 (SHORT)",
            "SHORT_2": "🟣 假突破回落 · 二次做空",
        }
        status_zh = label_map.get(status_code, status_code)
    else:
        status_code = "WAITING"
        if orb_high and price > orb_high:
            status_zh = "接近上沿 · 等收盘+VWAP确认"
        elif orb_low and price < orb_low:
            status_zh = "接近下沿 · 等收盘+VWAP确认"
        else:
            status_zh = "区间内震荡 · 等待突破"

    # Evaluate live/replay PnL of active_signal across full RTH session (up to 16:00 ET close)
    sim_outcome = None
    if active_signal:
        sig_t = active_signal["t"]
        d_dir = active_signal["direction"]
        ent = active_signal["entry"]
        sl = active_signal["stop"]
        tp = active_signal["tp_2r"]
        post_bars = [r for r in day_rows if r["t"] > sig_t and r["hm"] <= "16:00"]
        hit = "OPEN"
        exit_px = latest_bar["c"]
        exit_hm = latest_bar["hm"]
        for pb in post_bars:
            if d_dir == "LONG":
                if pb["l"] <= sl:
                    hit = "STOPPED"
                    exit_px = sl
                    exit_hm = pb["hm"]
                    break
                if pb["h"] >= tp:
                    hit = "HIT_2R"
                    exit_px = tp
                    exit_hm = pb["hm"]
                    break
            else:
                if pb["h"] >= sl:
                    hit = "STOPPED"
                    exit_px = sl
                    exit_hm = pb["hm"]
                    break
                if pb["l"] <= tp:
                    hit = "HIT_2R"
                    exit_px = tp
                    exit_hm = pb["hm"]
                    break
        if hit == "OPEN" and post_bars and post_bars[-1]["hm"] >= "15:50":
            hit = "TIME_EXIT"
            exit_px = post_bars[-1]["c"]
            exit_hm = post_bars[-1]["hm"]
        pnl_pct = round(((exit_px - ent) / ent * 100.0) if d_dir == "LONG" else ((ent - exit_px) / ent * 100.0), 2)
        r_mult = round(((exit_px - ent) / active_signal["risk_per_share"]) if d_dir == "LONG" else ((ent - exit_px) / active_signal["risk_per_share"]), 2) if active_signal["risk_per_share"] > 0 else 0.0
        sim_outcome = {
            "state": hit,
            "exit_price": round(exit_px, 2),
            "exit_hm": exit_hm,
            "pnl_pct": pnl_pct,
            "r_mult": r_mult,
        }

    # Compact bars for web chart (full RTH session 09:30 - 16:00 ET = up to 78 bars)
    chart_bars = []
    ev_by_hm = {e["hm"]: e["type"] for e in events}
    for r in day_rows[:78]:
        chart_bars.append([
            r["hm"],
            round(r["o"], 2),
            round(r["h"], 2),
            round(r["l"], 2),
            round(r["c"], 2),
            r["v"],
            round(r["vwap"], 2),
            round(r["ema9"], 2) if r["ema9"] is not None else None,
            round(r["ema20"], 2) if r["ema20"] is not None else None,
            ev_by_hm.get(r["hm"], ""),
        ])

    # Qullamaggie Episodic Pivot (EP) Opening Volume Surge & Gap Catalyst Detection
    prev_vols = [b["v"] for b in prev_day_bars[-40:] if b["v"] > 0]
    avg_5m_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0.0
    orb_avg_vol = (sum(r["v"] for r in orb_bars) / len(orb_bars)) if orb_bars else 0.0
    open_rvol = round(orb_avg_vol / avg_5m_vol, 2) if avg_5m_vol > 0 else 1.0

    ep_tag = None
    if gap_pct >= 5.0 and open_rvol >= 1.6 and orb_high and price >= orb_high:
        ep_tag = {
            "type": "EP_LONG",
            "badge": f"🚀 EP 催化剂跳空 +{gap_pct}% (开盘量能 {open_rvol}x)",
        }
    elif gap_pct <= -5.0 and open_rvol >= 1.6 and orb_low and price <= orb_low:
        ep_tag = {
            "type": "EP_SHORT",
            "badge": f"☄️ EP 利空跳空 {gap_pct}% (开盘量能 {open_rvol}x)",
        }

    return {
        "symbol": symbol,
        "error": None,
        "trading_date": latest_date,
        "is_today_live": latest_date == today_et_str,
        "price": price,
        "chg_pct": chg_pct,
        "gap_pct": gap_pct,
        "open_rvol": open_rvol,
        "ep_tag": ep_tag,
        "vwap": round(latest_bar["vwap"], 2),
        "atr14": round(latest_bar["atr"] or 0.0, 2),
        "orb_ready": orb_ready,
        "orb_high": round(orb_high, 2) if orb_high is not None else None,
        "orb_low": round(orb_low, 2) if orb_low is not None else None,
        "orb_range_pct": orb_range_pct,
        "status_code": status_code,
        "status_zh": status_zh,
        "watch_note": watch_note,
        "last_confirmed_hm": last_confirmed_hm,
        "long_fired": long_fired,
        "long_reentry_done": long_reentry_done,
        "short_fired": short_fired,
        "short_reentry_done": short_reentry_done,
        "active_signal": active_signal,
        "sim_outcome": sim_outcome,
        "events": events,
        "daily_bias": daily_bias,
        "bars": chart_bars,
    }


def scan_orb_watchlist(
    symbols=None,
    equity=None,
    risk_pct=None,
    apply_risk_gate=None,
    scan_data=None,
    include_golden_picks=False,
    max_workers=8,
):
    """并发扫描整个 ORB Watchlist，返回完整看板数据结构。"""
    ctx = load_golden_radar_context(scan_data)
    cfg = load_orb_config()

    eq = float(equity) if equity is not None else cfg["equity"]
    rp = float(risk_pct) if risk_pct is not None else cfg["risk_pct"]
    use_gate = bool(apply_risk_gate) if apply_risk_gate is not None else cfg["apply_risk_gate"]

    target_syms = []
    base_list = symbols if symbols is not None else cfg["watchlist"]
    for s in base_list:
        cs = sanitize_ticker(s)
        if cs and cs not in target_syms:
            target_syms.append(cs)
    if include_golden_picks:
        for s in ctx["pick_symbols"]:
            if s not in target_syms:
                target_syms.append(s)

    if not target_syms:
        target_syms = list(DEFAULT_CORE_WATCHLIST)

    results_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, max(1, len(target_syms)))) as ex:
        futs = {
            ex.submit(
                analyze_symbol_orb,
                sym,
                equity=eq,
                risk_pct=rp,
                apply_risk_gate=use_gate,
                risk_gate=ctx["risk_gate"],
                daily_bias=ctx["picks_map"].get(sym),
            ): sym
            for sym in target_syms
        }
        for fut in concurrent.futures.as_completed(futs):
            sym = futs[fut]
            try:
                results_map[sym] = fut.result()
            except Exception as e:
                results_map[sym] = {
                    "symbol": sym,
                    "error": str(e),
                    "status_code": "ERROR",
                    "status_zh": "扫描异常",
                    "bars": [],
                    "events": [],
                }

    ordered = [results_map[s] for s in target_syms if s in results_map]

    # Sort priority: active resonance signals -> active signals -> sweep watch -> waiting -> error
    priority = {
        "LONG_2": 0, "SHORT_2": 0,
        "LONG_1": 1, "SHORT_1": 1,
        "WATCH_LONG_SWEEP": 2, "WATCH_SHORT_SWEEP": 2,
        "WAITING": 3, "BUILDING_ORB": 4, "ERROR": 5,
    }
    ordered.sort(key=lambda x: (
        0 if (x.get("active_signal") or {}).get("resonance") == "ALIGNED" else 1,
        priority.get(x.get("status_code"), 4),
        0 if x.get("daily_bias") else 1,
    ))

    session = get_session_status()
    triggered_cnt = sum(1 for x in ordered if x.get("active_signal"))
    aligned_cnt = sum(1 for x in ordered if (x.get("active_signal") or {}).get("resonance") == "ALIGNED")
    reentry_cnt = sum(1 for x in ordered if x.get("status_code") in ("LONG_2", "SHORT_2"))
    data_dates = [x.get("trading_date") for x in ordered if x.get("trading_date")]
    orb_date = max(data_dates) if data_dates else session["et_date"]

    return {
        "generated_at_myt": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
        "orb_date": orb_date,
        "session": session,
        "config": {
            "equity": eq,
            "risk_pct": rp,
            "apply_risk_gate": use_gate,
            "push_mode": cfg.get("push_mode", "full"),
            "watchlist": target_syms,
            "positions": cfg.get("positions", {}),
            "risk_gate": ctx["risk_gate"],
        },
        "golden_picks": ctx["pick_symbols"],
        "summary": {
            "total": len(ordered),
            "triggered": triggered_cnt,
            "aligned": aligned_cnt,
            "reentries": reentry_cnt,
            "max_daily_loss_usd": round(eq * 0.025, 2),
            "single_trade_risk_usd": round(eq * (rp / 100.0), 2),
        },
        "items": ordered,
    }


# ================= Telegram 全时段 24h 智能监控雷达（零依赖 urllib 版） =================

def _tg_request(bot_token, method, payload=None, params=None, timeout=15):
    base = f"https://api.telegram.org/bot{bot_token}/{method}"
    if params:
        base += "?" + urllib.parse.urlencode(params)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(base, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_telegram_configured(bot_token=None, chat_id=None):
    token = (bot_token or os.environ.get("TG_BOT_TOKEN") or "").strip()
    cid = str(chat_id or os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not cid or "填入你的" in token or "填入你的" in cid:
        return False
    if ":" not in token or not re.fullmatch(r"-?\d+", cid):
        return False
    return True


def send_telegram(text, bot_token=None, chat_id=None):
    token = (bot_token or os.environ.get("TG_BOT_TOKEN") or "").strip()
    cid = str(chat_id or os.environ.get("TG_CHAT_ID") or "").strip()
    print("\a" + text + "\n" + "-" * 45)
    if not is_telegram_configured(token, cid):
        return False
    try:
        _tg_request(token, "sendMessage", payload={
            "chat_id": cid,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }, timeout=8)
        return True
    except Exception as e:
        print(f"[Telegram] 发送失败: {e}")
        return False


class TelegramOrbBot:
    """
    全时段 24/7 黄金雷达 × 7周期趋势 × ORB × 持仓防轧空止损 Telegram 监控机器人：
      - 推送覆盖：盘前 04:00–09:30 ET + 盘中全天 09:30–16:00 ET + 盘后 16:00–20:00 ET (full 模式)
      - 休市期间低功耗待命，24 小时秒回 /check /pos /sync /list 等全部指令
      - 内置 20 分钟同类警报冷却，防刷屏
      - 严格校验唯一授权 TG_CHAT_ID，拒绝陌生账号指令并限制并发工作线程上限
    """

    def __init__(self, bot_token=None, chat_id=None, poll_interval=20, mtf_interval=90):
        self.bot_token = (bot_token or os.environ.get("TG_BOT_TOKEN") or "").strip()
        self.chat_id = str(chat_id or os.environ.get("TG_CHAT_ID") or "").strip()
        self.poll_interval = poll_interval
        self.mtf_interval = mtf_interval
        self.cfg = load_orb_config()
        self.pushed_keys = set()          # (date, sym, event_key)
        self.orb_announced = set()        # (date, sym)
        self.cooldown_map = {}            # (sym, alert_kind) -> unix timestamp
        self.last_reset_date = None
        self.pre_reset_date = None
        self.close_warned_date = None
        self.last_mtf_scan_ts = 0.0
        self._cmd_sem = threading.Semaphore(4)
        self._stop = threading.Event()

    def _send(self, html_text):
        send_telegram(html_text, self.bot_token, self.chat_id)

    def _can_alert(self, sym, kind, cooldown_sec=1200):
        now_t = time.time()
        key = (sym, kind)
        prev = self.cooldown_map.get(key, 0.0)
        if now_t - prev < cooldown_sec:
            return False
        self.cooldown_map[key] = now_t
        return True

    def _format_signal_msg(self, sym, ev, res, mtf_res=None):
        icons = {
            "LONG_1": "🟢 【ORB 首次突破做多 LONG】",
            "LONG_2": "🔵 【ORB 假跌破收回 · 二次做多】",
            "SHORT_1": "🔴 【ORB 首次跌破做空 SHORT】",
            "SHORT_2": "🟣 【ORB 假突破回落 · 二次做空】",
        }
        title = icons.get(ev["type"], ev["type"])
        lev_note = ""
        if self.cfg.get("equity", 0) > 0 and ev["position_value"] > self.cfg["equity"]:
            cash_max = int(self.cfg["equity"] // ev["entry"]) if ev["entry"] > 0 else 0
            lev_note = f"\n• ⚠️ 购买力提示: 需 <code>{ev['position_value']/self.cfg['equity']:.1f}x</code> 保证金（现金上限 <code>{cash_max} 股</code>）"
        mtf_line = ""
        if mtf_res and not mtf_res.get("error"):
            rev = mtf_res["reversals"]["for_long" if ev["direction"] == "LONG" else "for_short"]
            st = mtf_res["stops"][ev["direction"]]
            mtf_line = (
                f"\n• 🔮 7周期预测: <b>{mtf_res['pred_zh']}</b> ({mtf_res['bull_5']}多/{mtf_res['bear_5']}空)\n"
                f"• 🌡️ 反向风险: {rev['badge']} ({rev['risk_score']}/100)\n"
                f"• 🛡️ 结构三级止损: SL1 <code>${st['sl1']['price']:.2f}</code> | SL2 <code>${st['sl2']['price']:.2f}</code> | 底线 <code>${st['sl3']['price']:.2f}</code>"
            )
        tp1_p = ev.get("tp1", ev["tp_2r"])
        tp1_pct = ev.get("tp1_pct", round(abs(tp1_p - ev["entry"]) / ev["entry"] * 100, 2) if ev["entry"] > 0 else 0)
        tp2_p = ev.get("tp2", tp1_p)
        tp2_pct = ev.get("tp2_pct", round(abs(tp2_p - ev["entry"]) / ev["entry"] * 100, 2) if ev["entry"] > 0 else 0)
        rr1 = ev.get("rr_tp1", 2.0)
        bm_tag = f"🥩 大肉弹性 (ADR {ev.get('adr_pct', 0)}%)" if ev.get("big_meat_ok", True) else f"⚠️ 低弹性 (ADR {ev.get('adr_pct', 0)}%)"
        return (
            f"<b>{title} — {sym}</b>\n"
            f"• 确认时间: <code>{ev['hm']} ET</code> | 收盘价: <code>${ev['entry']:.2f}</code> (VWAP <code>${ev['vwap']:.2f}</code>)\n"
            f"• 建议股数: <b>{ev['qty']} 股</b> (仓位系数 <code>{ev['pos_mult']}x</code> · 风险 <code>${ev['risk_usd']:,.0f}</code>){lev_note}\n"
            f"• 抗洗盘止损: <code>${ev['stop']:.2f}</code> (-{ev['risk_pct_price']:.2f}%) | {bm_tag}\n"
            f"• 🎯 大肉 TP1: <code>${tp1_p:.2f}</code> (+{tp1_pct:.2f}% · {rr1}R) | TP2: <code>${tp2_p:.2f}</code> (+{tp2_pct:.2f}%)\n"
            f"• 共振状态: {ev['resonance_zh']}\n"
            f"• 依据: {ev['note']}{mtf_line}"
        )

    def _run_command_guarded(self, text):
        if not self._cmd_sem.acquire(blocking=False):
            self._send("⏳ 上一条诊股指令仍在处理中，请稍候 2 秒再试。")
            return
        try:
            self._handle_command(text)
        finally:
            self._cmd_sem.release()

    def command_listener_loop(self):
        if not is_telegram_configured(self.bot_token, self.chat_id):
            print("[ORB Bot] 未配置有效的 TG_BOT_TOKEN / TG_CHAT_ID，跳过 Telegram 指令监听。")
            return
        offset = 0
        while not self._stop.is_set():
            try:
                resp = _tg_request(
                    self.bot_token,
                    "getUpdates",
                    params={"offset": offset, "timeout": 20},
                    timeout=28,
                )
                if not resp.get("ok"):
                    time.sleep(3)
                    continue
                for item in resp.get("result") or []:
                    offset = item["update_id"] + 1
                    msg = item.get("message") or {}
                    cid = str((msg.get("chat") or {}).get("id", ""))
                    text = (msg.get("text") or "").strip()
                    if not text.startswith("/"):
                        continue
                    if cid != self.chat_id:
                        print(f"[Security] Ignored unauthorized Telegram command from chat_id={cid}")
                        continue
                    # Run command handler in a bounded worker thread so /check never blocks getUpdates
                    threading.Thread(target=self._run_command_guarded, args=(text,), daemon=True).start()
            except Exception as e:
                print(f"[ORB Bot] getUpdates 异常: {e}")
                time.sleep(4)

    def _handle_command(self, text):
        parts = text.replace(",", " ").split()
        cmd = parts[0].lower().split("@")[0]
        raw_args = parts[1:]
        syms = [s for s in (sanitize_ticker(x) for x in raw_args) if s]

        # 24/7 Instant Live Quote (Moomoo LV3 incl. Pre / RTH / Post / 24h Night Market): /p TSLA NVDA
        if cmd in ("/p", "/price", "/q", "/quote"):
            if not syms:
                self._send("⚠️ 请输入代码，例如: <code>/p TSLA</code> 或 <code>/p NVDA AAPL</code>")
                return
            if market_data_provider is None or not hasattr(market_data_provider, "fetch_live_quotes"):
                self._send("⚠️ 行情引擎模块未加载。")
                return
            q_res = market_data_provider.fetch_live_quotes(syms[:10])
            quotes = (q_res or {}).get("quotes") or {}
            src = (q_res or {}).get("source") or "YAHOO"
            src_tag = "⚡Moomoo LV3" if src == "MOOMOO_LV3" else "Yahoo"
            now_myt_hm = datetime.datetime.now(tz=MYT).strftime("%H:%M:%S MYT")
            lines = [f"💵 <b>实时报价 ({src_tag} · {now_myt_hm})</b>"]
            for s in syms[:10]:
                q = quotes.get(s)
                if not q:
                    lines.append(f"• <b>{s}</b>: 暂无报价")
                    continue
                sess_zh = q.get("session_zh") or q.get("session") or ""
                extra = []
                if q.get("session") == "OVERNIGHT":
                    if q.get("session_low") and q.get("session_high"):
                        extra.append(f"夜盘区间 ${q['session_low']:.2f}-${q['session_high']:.2f}")
                    if q.get("regular_price"):
                        extra.append(f"上日收 ${q['regular_price']:.2f}")
                elif q.get("overnight_price") and q.get("overnight_price") != q["price"]:
                    extra.append(f"夜盘 ${q['overnight_price']:.2f}")
                ext_s = (" · " + " | ".join(extra)) if extra else ""
                lines.append(f"• <b>{s}</b> <code>${q['price']:.2f}</code> ({q.get('chg_pct', 0):+.2f}%) [{sess_zh}]{ext_s}")
            self._send("\n".join(lines))
            return

        # 24/7 Instant 7-TF Stock Trend & Stop-Loss Check
        if cmd in ("/check", "/trend", "/c"):
            if not mtf_trend_engine:
                self._send("⚠️ 7周期引擎模块未加载。")
                return
            if not syms:
                self._send("⚠️ 请输入代码，例如: <code>/check TSLA</code> 或 <code>/check NVDA</code>")
                return
            sym = syms[0]
            self._send(f"⏳ 正在实时扫描 <b>{sym}</b> 的 5m/15m/30m/1h/4h/1D/1W 7周期趋势与止损...")
            ctx = load_golden_radar_context()
            with state_lock:
                self.cfg = load_orb_config()
                pos = (self.cfg.get("positions") or {}).get(sym)
                eq = float(self.cfg.get("equity") or 50000.0)
                rp = float(self.cfg.get("risk_pct") or 1.0)
            res = mtf_trend_engine.analyze_symbol_mtf(
                sym, daily_bias=ctx["picks_map"].get(sym), equity=eq, risk_pct=rp
            )
            self._send(mtf_trend_engine.format_mtf_telegram(res, pos=pos))
            return

        # Position Watchdog Management: /pos SHORT TSLA 395 | /pos LONG NVDA 140 | /pos
        if cmd == "/pos":
            with state_lock:
                self.cfg = load_orb_config()
                positions = dict(self.cfg.get("positions") or {})
                if not raw_args:
                    if not positions:
                        self._send(
                            "📌 当前无盯盘持仓。\n"
                            "登记做空持仓：<code>/pos SHORT TSLA 395</code>\n"
                            "登记做多持仓：<code>/pos LONG NVDA 140</code>\n"
                            "平仓移除：<code>/close TSLA</code>"
                        )
                        return
                    live_map = {}
                    if market_data_provider is not None and hasattr(market_data_provider, "fetch_live_quotes"):
                        try:
                            live_map = (market_data_provider.fetch_live_quotes(list(positions.keys())) or {}).get("quotes") or {}
                        except Exception:
                            live_map = {}
                    lines = ["📌 <b>当前 24h 防反走/止损盯盘持仓：</b>"]
                    for k, v in positions.items():
                        q = live_map.get(k)
                        px_str = ""
                        if q and q.get("price"):
                            px = float(q["price"])
                            ent = float(v["entry"])
                            pnl = ((px - ent) / ent * 100.0) if v["direction"] == "LONG" else ((ent - px) / ent * 100.0)
                            px_str = f" | 现价 <code>${px:.2f}</code> ({pnl:+.2f}% · {q.get('session_zh','')})"
                        lines.append(f"• <b>{k}</b> · {v['direction']} @ <code>${v['entry']:.2f}</code>{px_str}")
                    lines.append("\n发 <code>/check 代码</code> 查看实时止损，<code>/p 代码</code> 秒查夜盘/实时价，<code>/close 代码</code> 移除。")
                    self._send("\n".join(lines))
                    return

                # Parse /pos SHORT TSLA 395  OR  /pos TSLA SHORT 395
                direction = None
                sym = None
                entry = None
                for tok in raw_args:
                    up = tok.upper()
                    if up in ("SHORT", "PUT", "空", "做空", "跌"):
                        direction = "SHORT"
                    elif up in ("LONG", "CALL", "多", "做多", "涨"):
                        direction = "LONG"
                    else:
                        try:
                            val = float(tok.lstrip("$"))
                            if val > 0:
                                entry = val
                                continue
                        except ValueError:
                            pass
                        s = sanitize_ticker(up)
                        if s and not sym:
                            sym = s

                if not sym or not direction:
                    self._send("⚠️ 格式示例：\n• <code>/pos SHORT TSLA 395</code>（买跌）\n• <code>/pos LONG NVDA 140</code>（买涨）")
                    return

                # If entry omitted, fetch current price via MTF engine
                mtf_res = mtf_trend_engine.analyze_symbol_mtf(sym) if mtf_trend_engine else None
                if entry is None:
                    entry = (mtf_res or {}).get("price") or 0.0
                if entry <= 0:
                    self._send(f"⚠️ 无法获取 {sym} 现价，请带上成本价，例如：<code>/pos {direction} {sym} 100</code>")
                    return

                positions[sym] = {
                    "direction": direction,
                    "entry": round(entry, 4),
                    "added_at": datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M MYT"),
                }
                self.cfg["positions"] = positions
                if sym not in self.cfg["watchlist"]:
                    self.cfg["watchlist"].append(sym)
                self.cfg = save_orb_config(self.cfg)

            if mtf_res and mtf_trend_engine:
                self._send(
                    f"✅ <b>已开启 [{sym}] 全时段防反走/止损盯盘！</b>\n"
                    f"出现反弹预警或逼近止损将立刻推送 Telegram。\n\n"
                    + mtf_trend_engine.format_mtf_telegram(mtf_res, pos=positions[sym])
                )
            else:
                self._send(f"✅ 已登记盯盘持仓：<b>{sym}</b> {direction} @ <code>${entry:.2f}</code>")
            return

        if cmd == "/close":
            with state_lock:
                self.cfg = load_orb_config()
                positions = dict(self.cfg.get("positions") or {})
                if raw_args and raw_args[0].lower() == "all":
                    positions.clear()
                    self.cfg["positions"] = positions
                    save_orb_config(self.cfg)
                    self._send("🗑️ 已清空全部盯盘持仓。")
                elif syms:
                    removed = [s for s in syms if positions.pop(s, None) is not None]
                    self.cfg["positions"] = positions
                    save_orb_config(self.cfg)
                    self._send(f"🗑️ 已移出持仓盯盘: <code>{', '.join(removed) if removed else '未找到'}</code>")
                else:
                    self._send("⚠️ 请指定平仓代码，例如: <code>/close TSLA</code> 或 <code>/close all</code>")
            return

        with state_lock:
            self.cfg = load_orb_config()
            wl = list(self.cfg["watchlist"])

            if cmd == "/list":
                sess = get_session_status()
                ctx = load_golden_radar_context()
                pm = self.cfg.get("push_mode", "full")
                pos_cnt = len(self.cfg.get("positions") or {})
                live_map = {}
                if market_data_provider is not None and hasattr(market_data_provider, "fetch_live_quotes"):
                    try:
                        live_map = (market_data_provider.fetch_live_quotes(wl[:20]) or {}).get("quotes") or {}
                    except Exception:
                        live_map = {}
                lines = [
                    f"📋 <b>全时段监控列表 ({len(wl)} 只)</b> | 资金: <code>${self.cfg['equity']:,.0f}</code> | 持仓盯盘: <b>{pos_cnt}</b>",
                    f"📡 推送时段: <code>{'全时段 04:00-20:00 ET (含盘前/盘后/24h夜盘报价)' if pm == 'full' else '常规盘 09:30-16:00 ET'}</code>",
                    f"🚦 大盘门控: <code>{ctx['risk_gate']}</code> | {sess['dst_label']}",
                    f"⏰ 当前阶段: {sess['label']}",
                    "",
                ]
                for s in wl:
                    bias = ctx["picks_map"].get(s)
                    pos = (self.cfg.get("positions") or {}).get(s)
                    q = live_map.get(s)
                    q_str = f" <code>${q['price']:.2f}</code> ({q.get('chg_pct', 0):+.2f}%·{q.get('session_zh','')})" if (q and q.get("price")) else ""
                    tag = f" [雷达{bias['direction']}]" if bias else ""
                    ptag = f" [📌持仓{pos['direction']}@${pos['entry']:.2f}]" if pos else ""
                    lines.append(f"• <b>{s}</b>{q_str}{tag}{ptag}")
                self._send("\n".join(lines))

            elif cmd == "/mode":
                val = raw_args[0].lower() if raw_args else ""
                if val in ("full", "24h", "eth"):
                    self.cfg["push_mode"] = "full"
                    self.cfg = save_orb_config(self.cfg)
                    self._send("✅ 已切换为 <b>全时段推送模式</b>：盘前 04:00–09:30 + 盘中全天 09:30–16:00 + 盘后 16:00–20:00 ET（休市 24h 可 /check）。")
                elif val in ("rth", "regular"):
                    self.cfg["push_mode"] = "rth"
                    self.cfg = save_orb_config(self.cfg)
                    self._send("✅ 已切换为 <b>美股常规交易全时段模式</b>：09:30–16:00 ET 推送（休市 24h 可 /check）。")
                else:
                    self._send(f"当前模式: <code>{self.cfg.get('push_mode', 'full')}</code>\n切换指令：<code>/mode full</code>（盘前+盘中+盘后）或 <code>/mode rth</code>（仅盘中）")

            elif cmd == "/add":
                if not syms:
                    self._send("⚠️ 请输入股票代码，例如: <code>/add NVDA AMD</code>")
                else:
                    added = []
                    for s in syms:
                        if s not in wl:
                            wl.append(s)
                            added.append(s)
                    self.cfg["watchlist"] = wl
                    self.cfg = save_orb_config(self.cfg)
                    self._send(f"✅ 已添加: <code>{', '.join(added) if added else '无新标的'}</code>\n当前列表: <code>{', '.join(self.cfg['watchlist'])}</code>")

            elif cmd == "/del":
                if not syms:
                    self._send("⚠️ 请输入要移除的代码，例如: <code>/del AAPL</code>")
                else:
                    removed = [s for s in syms if s in wl]
                    wl = [s for s in wl if s not in removed]
                    self.cfg["watchlist"] = wl or list(DEFAULT_CORE_WATCHLIST)
                    self.cfg = save_orb_config(self.cfg)
                    self._send(f"🗑️ 已移除: <code>{', '.join(removed) if removed else '未找到'}</code>\n当前列表: <code>{', '.join(self.cfg['watchlist'])}</code>")

            elif cmd == "/set":
                if not syms:
                    self._send("⚠️ 请输入新列表，例如: <code>/set NVDA TSLA QQQ SPY</code>")
                else:
                    self.cfg["watchlist"] = syms
                    self.cfg = save_orb_config(self.cfg)
                    self._send(f"🔄 监控列表已重置为: <code>{', '.join(self.cfg['watchlist'])}</code>")

            elif cmd == "/sync":
                ctx = load_golden_radar_context()
                picks = ctx["pick_symbols"]
                if not picks:
                    self._send("⚠️ 未找到今日黄金雷达精选股（请先运行 scanner.py）。")
                else:
                    merged = list(DEFAULT_CORE_WATCHLIST)
                    for s in picks:
                        if s not in merged:
                            merged.append(s)
                    self.cfg["watchlist"] = merged
                    self.cfg = save_orb_config(self.cfg)
                    self._send(
                        f"⚡ <b>已同步今日黄金雷达精选 ({len(picks)} 只) + 核心基准</b>\n"
                        f"当前列表 ({len(merged)} 只): <code>{', '.join(merged)}</code>"
                    )

            elif cmd == "/equity" and raw_args:
                try:
                    self.cfg["equity"] = max(100.0, float(raw_args[0]))
                    self.cfg = save_orb_config(self.cfg)
                    r1 = self.cfg["equity"] * (self.cfg["risk_pct"] / 100.0)
                    r_day = self.cfg["equity"] * 0.025
                    self._send(
                        f"💰 账户总资金更新为: <code>${self.cfg['equity']:,.2f}</code>\n"
                        f"• 单笔 {self.cfg['risk_pct']}% 风险: <code>${r1:,.2f}</code>\n"
                        f"• 单日 2.5% 强制熔断线: <code>${r_day:,.2f}</code>"
                    )
                except ValueError:
                    self._send("⚠️ 金额格式错误，例如: <code>/equity 50000</code>")

            elif cmd == "/risk" and raw_args:
                try:
                    self.cfg["risk_pct"] = max(0.1, min(5.0, float(raw_args[0])))
                    self.cfg = save_orb_config(self.cfg)
                    self._send(f"🛡️ 单笔基准风险已更新为: <code>{self.cfg['risk_pct']}%</code>")
                except ValueError:
                    self._send("⚠️ 格式错误，例如: <code>/risk 1.0</code>")

            elif cmd == "/reset":
                self.pushed_keys.clear()
                self.orb_announced.clear()
                self.cooldown_map.clear()
                self._send("♻️ 已手动重置今日所有 ORB 与 7周期推送冷却状态。")

            else:
                self._send(
                    "🤖 <b>黄金雷达 × 7周期趋势 × ORB 全时段监控指令：</b>\n"
                    "• <code>/p TSLA NVDA</code> - 💵 1秒查 Moomoo LV3 实时价（含盘前/盘中/盘后/24h夜盘）\n"
                    "• <code>/check TSLA</code> - 🔮 24h 秒查 5m–1W 走势预测 + 夜盘实时价 + 反弹风险 + 3级止损\n"
                    "• <code>/pos SHORT TSLA 395</code> - 📌 登记做空/做多持仓，防反弹/防暴涨实时盯盘\n"
                    "• <code>/pos</code> / <code>/close TSLA</code> - 查看或移出盯盘持仓\n"
                    "• <code>/sync</code> - ⚡ 一键导入今日黄金雷达精选股\n"
                    "• <code>/list</code> - 查看监控列表、实时报价、持仓与交易阶段\n"
                    "• <code>/add NVDA AMD</code> / <code>/del AAPL</code> / <code>/set ...</code> - 管理列表\n"
                    "• <code>/mode full</code> | <code>/mode rth</code> - 切换全时段(04:00-20:00)或仅盘中\n"
                    "• <code>/equity 50000</code> / <code>/risk 1.0</code> / <code>/reset</code>"
                )

    def _run_mtf_and_position_alerts(self, wl, positions, ctx, sess_tag):
        """检查持仓防反弹/止损破位 + 监控池 7 周期强共振警报（内置 20m 防刷屏冷却）。"""
        if not mtf_trend_engine:
            return
        targets = list(dict.fromkeys(list(positions.keys()) + list(wl)))
        for sym in targets:
            try:
                res = mtf_trend_engine.analyze_symbol_mtf(sym, daily_bias=ctx["picks_map"].get(sym))
                if res.get("error"):
                    continue
                px = res["price"]

                # 1. Active Position Anti-Squeeze / Reversal / Stop-Loss Watchdog (Highest priority!)
                if sym in positions:
                    pos = positions[sym]
                    pdir = pos["direction"]
                    entry = float(pos["entry"])
                    pnl = ((px - entry) / entry * 100.0) if pdir == "LONG" else ((entry - px) / entry * 100.0)
                    rev = res["reversals"]["for_long" if pdir == "LONG" else "for_short"]
                    st = res["stops"][pdir]

                    hit_sl1 = (px >= st["sl1"]["price"]) if pdir == "SHORT" else (px <= st["sl1"]["price"])
                    hit_sl2 = (px >= st["sl2"]["price"]) if pdir == "SHORT" else (px <= st["sl2"]["price"])

                    if hit_sl2 and self._can_alert(sym, f"POS_SL2_{pdir}", cooldown_sec=900):
                        self._send(
                            f"🚨 <b>【持仓硬止损警报 — {sym}】</b>\n"
                            f"你的 <b>{pdir}</b> 持仓（成本 <code>${entry:.2f}</code> · 当前浮盈 <code>{pnl:+.2f}%</code>）已触及 <b>SL2 防洗盘止损 (${st['sl2']['price']:.2f})</b>！\n"
                            f"• 现价: <code>${px:.2f}</code> ({sess_tag})\n"
                            f"• 判定: {rev['badge']}\n"
                            f"• 建议: {rev['action']}"
                        )
                    elif rev["level"] == "REVERSAL_CONFIRMED" and self._can_alert(sym, f"POS_REV_{pdir}", cooldown_sec=1200):
                        self._send(
                            f"🔴 <b>【持仓确认往反方向走 — {sym}】</b>\n"
                            f"持仓: <b>{pdir}</b> @ <code>${entry:.2f}</code> | 现价 <code>${px:.2f}</code> ({pnl:+.2f}%)\n"
                            f"• 反向风险: <b>{rev['risk_score']}/100</b> — {rev['badge']}\n"
                            f"• 依据: {'；'.join(rev['reasons'][:3])}\n"
                            f"• 紧止损 SL1: <code>${st['sl1']['price']:.2f}</code> | 防洗盘 SL2: <code>${st['sl2']['price']:.2f}</code>\n"
                            f"• 建议: {rev['action']}"
                        )
                    elif (rev["level"] == "BOUNCE_WARN" or hit_sl1) and self._can_alert(sym, f"POS_BOUNCE_{pdir}", cooldown_sec=1200):
                        self._send(
                            f"🟡 <b>【持仓出现反弹/反抽迹象 — {sym}】</b>\n"
                            f"持仓: <b>{pdir}</b> @ <code>${entry:.2f}</code> | 现价 <code>${px:.2f}</code> ({pnl:+.2f}%)\n"
                            f"• 风险评分: <b>{rev['risk_score']}/100</b> — {rev['badge']}\n"
                            f"• 依据: {'；'.join(rev['reasons'][:3])}\n"
                            f"• 请盯紧 SL1 <code>${st['sl1']['price']:.2f}</code>（站破即减仓/止损）"
                        )

                # 2. Champion Sniper Alerts: Qullamaggie EP Catalyst & Martin Luk AVWAP/EMA9-21 Pullback
                ch = res.get("champion") or {}
                ep = ch.get("ep")
                if ep and self._can_alert(sym, f"CHAMP_{ep['type']}", cooldown_sec=7200):
                    self._send(
                        f"🚀 <b>【冠军 EP 催化剂启动 — {sym}】</b> ({sess_tag})\n"
                        f"{ep['badge']} | 现价 <code>${px:.2f}</code>\n"
                        f"• 20日 ADR%: <code>{ch.get('adr20_pct', 0)}%</code> | {ch.get('kell_zh', '')}\n"
                        f"• 建议: {ep['detail']}\n"
                        f"发送 <code>/check {sym}</code> 查看 AVWAP 与三级止损。"
                    )

                luk_hits = [s for s in (ch.get("setups") or []) if "Martin Luk" in s]
                if luk_hits and self._can_alert(sym, "CHAMP_LUK_SETUP", cooldown_sec=3600):
                    av = ch.get("avwap") or {}
                    self._send(
                        f"🎯 <b>【Martin Luk 冠军狙击点 — {sym}】</b> ({sess_tag})\n"
                        f"{luk_hits[0]} | 现价 <code>${px:.2f}</code>\n"
                        f"• ⚓ AVWAP 高点/低点/昨收: <code>${av.get('swing_high','-')}</code> / <code>${av.get('swing_low','-')}</code> / <code>${av.get('prev_close','-')}</code>\n"
                        f"• 🛡️ 做空SL1: <code>${res['stops']['SHORT']['sl1']['price']:.2f}</code> ({res['stops']['SHORT']['sl1'].get('adr_grade','')}) | 做多SL1: <code>${res['stops']['LONG']['sl1']['price']:.2f}</code>\n"
                        f"发送 <code>/check {sym}</code> 查看完整 7 周期明细。"
                    )

                # 3. Watchlist 7-TF Strong Resonance Alert (Full Session 04:00-20:00 ET, Big-Meat Elasticity Gate!)
                st_l = (res.get("stops") or {}).get("LONG") or {}
                if res["pred_dir"] in ("STRONG_UP", "STRONG_DOWN") and (st_l.get("big_meat_ok", True) or sym in positions):
                    kind = f"MTF_{res['pred_dir']}"
                    if self._can_alert(sym, kind, cooldown_sec=3600):
                        dir_k = "LONG" if res["pred_dir"] == "STRONG_UP" else "SHORT"
                        st_d = (res.get("stops") or {}).get(dir_k) or st_l
                        self._send(
                            f"🔥 <b>【7周期强共振大肉趋势 — {sym}】</b> ({sess_tag})\n"
                            f"{res['pred_zh']} | 现价 <code>${px:.2f}</code> ({res['chg_pct']:+.2f}%)\n"
                            f"• 5周期得分: <code>{res['score_5tf']:+d}</code> ({res['bull_5']}多/{res['bear_5']}空) | 7周期: {res['bull_7']}多/{res['bear_7']}空\n"
                            f"• 🎯 大肉 TP1: <code>${st_d.get('tp1', 0):.2f}</code> (+{st_d.get('tp1_pct', 0)}%) | TP2: <code>${st_d.get('tp2', 0):.2f}</code> (+{st_d.get('tp2_pct', 0)}%)\n"
                            f"• 🌀 {ch.get('kell_zh', '')} | 📏 ADR {ch.get('adr20_pct', 0)}%\n"
                            f"• 结论: {res['verdict_zh']}\n"
                            f"发送 <code>/check {sym}</code> 查看完整 7 周期明细与三级止损价。"
                        )
            except Exception as e:
                print(f"[MTF Bot] [{sym}] 扫描异常: {e}")

    def scanner_loop(self):
        sess = get_session_status()
        pm = self.cfg.get("push_mode", "full")
        self._send(
            f"🚀 <b>黄金雷达 × 7周期趋势 × ORB 全时段雷达已上线</b>\n"
            f"监控: <code>{', '.join(self.cfg['watchlist'])}</code> | 资金: <code>${self.cfg['equity']:,.0f}</code>\n"
            f"推送时段: <b>{'全时段 04:00–20:00 ET (盘前+盘中+盘后)' if pm == 'full' else '常规盘 09:30–16:00 ET'}</b> | {sess['dst_label']}\n"
            f"24h 可随时发 <code>/check TSLA</code> 查走势与止损，发 <code>/pos SHORT TSLA 395</code> 开启持仓防轧空盯盘！"
        )
        while not self._stop.is_set():
            now_u = datetime.datetime.now(tz=datetime.timezone.utc)
            now_et = now_u.astimezone(ET)
            t = now_et.time()
            today_str = now_et.strftime("%Y-%m-%d")

            # Weekend guard: pause auto-push on Sat/Sun (commands remain 24/7 online!)
            if now_et.weekday() >= 5:
                time.sleep(30)
                continue

            # 04:00 ET Pre-market new trading day reset
            if datetime.time(4, 0) <= t < datetime.time(4, 10) and self.pre_reset_date != today_str:
                self.pushed_keys.clear()
                self.orb_announced.clear()
                self.cooldown_map.clear()
                self.pre_reset_date = today_str
                self._send(f"🌅 <b>美股新交易日盘前 ({today_str} 04:00 ET) 已启动</b>\n全时段 7周期 + ORB 监控已就绪。")

            # 09:25 ET RTH open reset
            if datetime.time(9, 25) <= t < datetime.time(9, 30) and self.last_reset_date != today_str:
                self.pushed_keys.clear()
                self.orb_announced.clear()
                self.last_reset_date = today_str
                with state_lock:
                    self.cfg = load_orb_config()
                    wl = list(self.cfg["watchlist"])
                self._send(f"🔔 <b>美股常规盘即将开盘 ({today_str} 09:30 ET)</b>\n即将构建 15m ORB，监控列表: <code>{', '.join(wl)}</code>")

            # 15:50 ET RTH closing bell reminder
            if datetime.time(15, 50) <= t < datetime.time(15, 55) and self.close_warned_date != today_str:
                self.close_warned_date = today_str
                self._send("🔔 <b>【常规盘尾盘提醒 15:50 ET】</b>\n距离美股 16:00 收盘仅剩 10 分钟，若做纯日内单请提前处理仓位；盘后 ETH 监控将继续在线至 20:00 ET。")

            with state_lock:
                self.cfg = load_orb_config()
                wl = list(self.cfg["watchlist"])
                positions = dict(self.cfg.get("positions") or {})
                eq = self.cfg["equity"]
                rp = self.cfg["risk_pct"]
                use_gate = self.cfg["apply_risk_gate"]
                push_mode = self.cfg.get("push_mode", "full")

            in_full = datetime.time(4, 0) <= t < datetime.time(20, 0)
            in_rth = datetime.time(9, 45) <= t < datetime.time(16, 0)
            should_scan = in_full if push_mode == "full" else (datetime.time(9, 30) <= t < datetime.time(16, 0))

            if not should_scan:
                time.sleep(25)
                continue

            ctx = load_golden_radar_context()

            # A. Full-day RTH 5m ORB Breakouts & Anti-Sweep Re-entries (09:45 - 16:00 ET)
            if in_rth:
                for sym in wl:
                    try:
                        res = analyze_symbol_orb(
                            sym,
                            equity=eq,
                            risk_pct=rp,
                            apply_risk_gate=use_gate,
                            risk_gate=ctx["risk_gate"],
                            daily_bias=ctx["picks_map"].get(sym),
                            live_mode=True,
                            now_utc=now_u,
                        )
                        if res.get("error") or res.get("trading_date") != today_str:
                            continue

                        if res.get("orb_ready") and (today_str, sym) not in self.orb_announced:
                            self.orb_announced.add((today_str, sym))
                            self._send(
                                f"📌 <b>[{sym}] 15m 开盘区间已锁定</b>\n"
                                f"ORB High: <code>${res['orb_high']:.2f}</code> | ORB Low: <code>${res['orb_low']:.2f}</code> "
                                f"(振幅 <code>{res['orb_range_pct']}%</code>)"
                            )

                        for ev in res.get("events") or []:
                            ev_key = (today_str, sym, ev["type"], ev["hm"])
                            if ev_key not in self.pushed_keys:
                                self.pushed_keys.add(ev_key)
                                # Big-Meat Gate: skip low-elasticity (<2.5% ADR / <3.5% TP1) stocks unless user holds an active position
                                if not ev.get("big_meat_ok", True) and sym not in positions:
                                    continue
                                mtf_res = mtf_trend_engine.analyze_symbol_mtf(sym, daily_bias=ctx["picks_map"].get(sym)) if mtf_trend_engine else None
                                self._send(self._format_signal_msg(sym, ev, res, mtf_res=mtf_res))
                    except Exception as e:
                        print(f"[ORB Bot] [{sym}] 扫描异常: {e}")

            # B. Full-Session 7-TF Resonance + Active Position Anti-Bounce/Stop Watchdog (every ~90s across 04:00-20:00 ET)
            now_ts = time.time()
            if now_ts - self.last_mtf_scan_ts >= self.mtf_interval:
                self.last_mtf_scan_ts = now_ts
                sess_tag = "盘前 ETH" if t < datetime.time(9, 30) else ("盘中 RTH" if t < datetime.time(16, 0) else "盘后 ETH")
                self._run_mtf_and_position_alerts(wl, positions, ctx, sess_tag)

            time.sleep(self.poll_interval)

    def start_background(self):
        t_cmd = threading.Thread(target=self.command_listener_loop, daemon=True)
        t_scan = threading.Thread(target=self.scanner_loop, daemon=True)
        t_cmd.start()
        t_scan.start()
        return t_cmd, t_scan

    def run_forever(self):
        t_cmd = threading.Thread(target=self.command_listener_loop, daemon=True)
        t_cmd.start()
        self.scanner_loop()


def main():
    parser = argparse.ArgumentParser(description="Golden Radar × 7-TF Trend × US Intraday ORB Dual Radar")
    parser.add_argument("--bot", action="store_true", help="启动全时段 24/7 Telegram 交互式监控雷达")
    parser.add_argument("--check", type=str, help="立即诊断指定标的的 7 周期走势、反弹迹象与三级止损")
    parser.add_argument("--test-tg", action="store_true", help="发送一条 Telegram 测试消息验证 Token 与 Chat ID")
    parser.add_argument("--sync", action="store_true", help="合并今日黄金雷达精选股进行扫描")
    parser.add_argument("--symbols", nargs="*", help="指定扫描标的列表")
    args = parser.parse_args()

    if args.test_tg:
        ok = send_telegram("✅ <b>黄金雷达 × 7周期趋势 × ORB 机器人连接测试成功！</b>\n回复 <code>/check TSLA</code> 或 <code>/list</code> 试试看。")
        print("Telegram test result:", "SUCCESS" if ok else "FAILED (check TG_BOT_TOKEN & TG_CHAT_ID)")
        return

    if args.check:
        if not mtf_trend_engine:
            print("mtf_trend_engine not available")
            return
        res = mtf_trend_engine.analyze_symbol_mtf(args.check)
        print(mtf_trend_engine.format_mtf_telegram(res))
        return

    if args.bot:
        bot = TelegramOrbBot()
        bot.run_forever()
    else:
        res = scan_orb_watchlist(symbols=args.symbols, include_golden_picks=args.sync)
        print(json.dumps({
            "orb_date": res["orb_date"],
            "session": res["session"]["label"],
            "summary": res["summary"],
            "items": [
                {
                    "symbol": x["symbol"],
                    "price": x.get("price"),
                    "orb": f"{x.get('orb_low')} - {x.get('orb_high')}",
                    "status": x.get("status_zh"),
                    "signal": x.get("active_signal"),
                }
                for x in res["items"]
            ],
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
