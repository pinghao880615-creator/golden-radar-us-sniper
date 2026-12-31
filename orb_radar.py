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
import html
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

try:
    import guest_manager
except ImportError:
    guest_manager = None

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
        "brief_enabled": True,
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
                if raw.get("brief_enabled") is not None:
                    cfg["brief_enabled"] = bool(raw["brief_enabled"])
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
        "brief_enabled": bool(cfg.get("brief_enabled", True)),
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


_TG_VALID_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote)>|<a\s+href=\"[^\"]+\">|</a>",
    re.IGNORECASE,
)


_TG_BARE_AMP_RE = re.compile(r"&(?!lt;|gt;|amp;|quot;|#\d+;)")


def _sanitize_tg_html(text):
    """Escape stray <, >, and bare & outside valid Telegram HTML tags so sendMessage never fails with HTTP 400."""
    s = str(text or "")
    out = []
    pos = 0
    for m in _TG_VALID_TAG_RE.finditer(s):
        chunk = s[pos : m.start()]
        if chunk:
            chunk = _TG_BARE_AMP_RE.sub("&amp;", chunk)
            out.append(chunk.replace("<", "&lt;").replace(">", "&gt;"))
        out.append(m.group(0))
        pos = m.end()
    tail = s[pos:]
    if tail:
        tail = _TG_BARE_AMP_RE.sub("&amp;", tail)
        out.append(tail.replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(out)


def _split_tg_chunks(text, max_len=3900):
    if len(text) <= max_len:
        return [text]
    chunks = []
    cur = []
    cur_len = 0
    for para in text.split("\n\n"):
        add_len = len(para) + (2 if cur else 0)
        if cur and cur_len + add_len > max_len:
            chunks.append("\n\n".join(cur))
            cur = [para]
            cur_len = len(para)
        else:
            cur.append(para)
            cur_len += add_len
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


def send_telegram(text, bot_token=None, chat_id=None):
    token = (bot_token or os.environ.get("TG_BOT_TOKEN") or "").strip()
    cid = str(chat_id or os.environ.get("TG_CHAT_ID") or "").strip()
    print("\a" + text + "\n" + "-" * 45)
    if not is_telegram_configured(token, cid):
        return False
    safe_html = _sanitize_tg_html(text)
    all_ok = True
    for chunk in _split_tg_chunks(safe_html, max_len=3900):
        try:
            _tg_request(token, "sendMessage", payload={
                "chat_id": cid,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }, timeout=10)
        except Exception as e:
            print(f"[Telegram] HTML发送失败 ({e})，自动降级纯文本重试...")
            try:
                plain = html.unescape(_TG_VALID_TAG_RE.sub("", chunk))[:4000]
                _tg_request(token, "sendMessage", payload={
                    "chat_id": cid,
                    "text": plain,
                    "disable_web_page_preview": True,
                }, timeout=10)
            except Exception as e2:
                print(f"[Telegram] 纯文本兜底仍失败: {e2}")
                all_ok = False
    return all_ok


class TelegramOrbBot:
    """
    全时段 24/7 黄金雷达 × 7周期趋势 × ORB × 持仓防轧空止损 Telegram 监控机器人：
      - 推送覆盖：盘前 04:00–09:30 ET + 盘中全天 09:30–16:00 ET + 盘后 16:00–20:00 ET (full 模式)
      - 休市期间低功耗待命，24 小时秒回 /check /pos /scan /news /brief /list 等全部指令
      - 内置 20 分钟同类警报冷却，防刷屏
      - 多租户访客隔离模式（默认关闭，管理员发 /guests on 开放，/guests off 关闭）：
        * 访客完全看不到也无法修改管理员的持仓、资金、监控列表与系统设定
        * 访客各自独立维护自己的持仓追踪、关注列表、早晚报与新闻/趋势提醒
        * 访客问的每一条消息都会静默转发给管理员（访客完全无感知）
    """

    ADMIN_ONLY_CMDS = {"/guests", "/mode", "/sync", "/reset", "/set"}

    def __init__(self, bot_token=None, chat_id=None, poll_interval=20, mtf_interval=90):
        self.bot_token = (bot_token or os.environ.get("TG_BOT_TOKEN") or "").strip()
        self.chat_id = str(chat_id or os.environ.get("TG_CHAT_ID") or "").strip()
        self.poll_interval = poll_interval
        self.mtf_interval = mtf_interval
        self.cfg = load_orb_config()
        self.pushed_keys = set()          # (date, sym, event_key)
        self.orb_announced = set()        # (date, sym)
        self.cooldown_map = {}            # (sym, alert_kind) -> unix timestamp
        self._guest_cooldown_map = {}     # (guest_cid, sym, alert_kind) -> unix timestamp
        self._closed_notify_map = {}      # guest_cid -> unix timestamp
        self._brief_sent_keys = set()     # (date, "AM"|"PM", cid)
        self.last_reset_date = None
        self.pre_reset_date = None
        self.close_warned_date = None
        self.last_mtf_scan_ts = 0.0
        self._cmd_sem = threading.Semaphore(4)
        self._guest_cmd_sem = threading.Semaphore(3)
        self._stop = threading.Event()

    def _send_to(self, target_cid, html_text):
        send_telegram(html_text, self.bot_token, str(target_cid))

    def _send(self, html_text):
        self._send_to(self.chat_id, html_text)

    def _forward_guest(self, sender, guest_cid, raw_text, action_note="", rejected_closed=False):
        """Silently forward every guest query to Admin ONLY — zero disclosure to the guest."""
        if guest_manager is None or not self.chat_id:
            return
        try:
            msg = guest_manager.format_admin_audit_forward(
                sender, guest_cid, raw_text, action_note=action_note, rejected_closed=rejected_closed
            )
            self._send(msg)
        except Exception as e:
            print(f"[Guests] Silent forward error: {e}")

    def _can_closed_notify(self, guest_cid, cooldown_sec=600):
        now_t = time.time()
        k = str(guest_cid)
        if now_t - self._closed_notify_map.get(k, 0.0) < cooldown_sec:
            return False
        self._closed_notify_map[k] = now_t
        return True

    def _can_alert(self, sym, kind, cooldown_sec=1200):
        now_t = time.time()
        key = (sym, kind)
        prev = self.cooldown_map.get(key, 0.0)
        if now_t - prev < cooldown_sec:
            return False
        self.cooldown_map[key] = now_t
        return True

    def _guest_can_alert(self, guest_cid, sym, kind, cooldown_sec=1200):
        now_t = time.time()
        key = (str(guest_cid), sym, kind)
        prev = self._guest_cooldown_map.get(key, 0.0)
        if now_t - prev < cooldown_sec:
            return False
        self._guest_cooldown_map[key] = now_t
        return True

    def _live_quotes_fn(self, syms):
        if market_data_provider is not None and hasattr(market_data_provider, "fetch_live_quotes"):
            return market_data_provider.fetch_live_quotes(syms)
        return {}

    def _format_live_quotes_msg(self, syms):
        if market_data_provider is None or not hasattr(market_data_provider, "fetch_live_quotes"):
            return "⚠️ 行情引擎模块未加载。"
        q_res = market_data_provider.fetch_live_quotes(syms[:10])
        quotes = (q_res or {}).get("quotes") or {}
        src = (q_res or {}).get("source") or "YAHOO"
        src_tag = "⚡Moomoo LV3" if src == "MOOMOO_LV3" else "Yahoo"
        now_myt_hm = datetime.datetime.now(tz=MYT).strftime("%H:%M:%S MYT")
        lines = [f"💵 <b>实时报价 ({src_tag} · {now_myt_hm})</b>"]
        for s in syms[:10]:
            q = quotes.get(s)
            if not q:
                lines.append(f"• <b>{html.escape(s)}</b>: 暂无报价")
                continue
            sess_zh = html.escape(str(q.get("session_zh") or q.get("session") or ""))
            extra = []
            if q.get("session") == "OVERNIGHT":
                if q.get("session_low") and q.get("session_high"):
                    extra.append(f"夜盘区间 ${q['session_low']:.2f}-${q['session_high']:.2f}")
                if q.get("regular_price"):
                    extra.append(f"上日收 ${q['regular_price']:.2f}")
            elif q.get("overnight_price") and q.get("overnight_price") != q["price"]:
                extra.append(f"夜盘 ${q['overnight_price']:.2f}")
            ext_s = (" · " + " | ".join(extra)) if extra else ""
            lines.append(f"• <b>{html.escape(s)}</b> <code>${q['price']:.2f}</code> ({q.get('chg_pct', 0):+.2f}%) [{sess_zh}]{ext_s}")
        return "\n".join(lines)

    @staticmethod
    def _parse_pos_args(raw_args):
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
        return direction, sym, entry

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

    def _run_command_guarded(self, text, cid=None, sender=None, is_admin=True):
        sem = self._cmd_sem if is_admin else self._guest_cmd_sem
        target_cid = self.chat_id if is_admin else str(cid)
        if not sem.acquire(blocking=False):
            self._send_to(target_cid, "⏳ 当前查询队列较忙，请稍候 2 秒再试。")
            return
        try:
            if is_admin:
                self._handle_command(text)
            else:
                self._handle_guest_command(target_cid, sender or {}, text)
        except Exception as e:
            print(f"[ORB Bot] Command error (admin={is_admin}, cid={target_cid}): {e}")
            self._send_to(target_cid, "⚠️ 处理请求时遇到临时异常，请稍后再试。")
        finally:
            sem.release()

    def _dispatch_incoming_message(self, msg):
        """Route a single Telegram message object with strict Admin vs Multi-Tenant Guest isolation."""
        chat = msg.get("chat") or {}
        cid = str(chat.get("id", "")).strip()
        chat_type = str(chat.get("type", "")).strip()
        sender = msg.get("from") or {}
        text = (msg.get("text") or "").strip()
        if not cid or not text:
            return

        # 1. Admin path (full control)
        if cid == self.chat_id:
            if not text.startswith("/"):
                return
            threading.Thread(
                target=self._run_command_guarded,
                args=(text, cid, sender, True),
                daemon=True,
            ).start()
            return

        # 2. Non-admin path: allow private 1-on-1 chats ONLY (prevent group chat leaks/abuse)
        if chat_type and chat_type != "private":
            print(f"[Security] Ignored non-private chat ({chat_type}) id={cid}")
            return

        # 3. Default-closed gate: block unless Admin explicitly ran /guests on
        if guest_manager is None or not guest_manager.is_guests_enabled():
            print(f"[Security] Blocked guest chat_id={cid} (guest mode is OFF)")
            self._send_to(cid, "⛔ 该机器人当前未开放访客使用，请联系管理员开启。")
            if self._can_closed_notify(cid, cooldown_sec=600):
                self._forward_guest(sender, cid, text, rejected_closed=True)
            return

        # 4. Per-guest sliding-window rate limit
        allowed, reason = guest_manager.check_guest_rate_limit(cid)
        if not allowed:
            self._send_to(cid, f"⏳ {reason}")
            self._forward_guest(sender, cid, text, action_note=f"触发限流: {reason}")
            return

        # 5. Register/update isolated guest profile (enforces max_guests cap)
        _, err = guest_manager.get_or_register_guest(cid, sender, increment_query=True)
        if err == "max_guests_reached":
            self._send_to(cid, "⛔ 当前访客名额已满，请联系管理员。")
            self._forward_guest(sender, cid, text, action_note="拦截: 访客名额已满")
            return
        if err:
            return

        # 6. Dispatch strictly isolated guest handler
        threading.Thread(
            target=self._run_command_guarded,
            args=(text, cid, sender, False),
            daemon=True,
        ).start()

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
                    self._dispatch_incoming_message(msg)
            except Exception as e:
                print(f"[ORB Bot] getUpdates 异常: {e}")
                time.sleep(4)

    def _handle_command(self, text):
        parts = text.replace(",", " ").split()
        cmd = parts[0].lower().split("@")[0]
        raw_args = parts[1:]
        syms = [s for s in (sanitize_ticker(x) for x in raw_args) if s]

        # Admin-Only Multi-Tenant Guest Access Control: /guests [on|off|list|kick <id>]
        if cmd == "/guests":
            if guest_manager is None:
                self._send("⚠️ 访客管理模块未加载。")
                return
            sub = raw_args[0].lower() if raw_args else "status"
            if sub in ("on", "open", "enable", "开"):
                guest_manager.set_guests_enabled(True)
                self._send(
                    "🟢 <b>访客模式已开放！</b>\n"
                    "• 你可以把机器人的用户名（@xxx）发给别人，对方加进 Telegram 就能直接查股票。\n"
                    "• <b>严格隔离保护</b>：每位访客各自独立（自己的持仓追踪、关注列表、早晚报与提醒），<b>完全看不到也改不了你的任何数据与设定</b>。\n"
                    "• <b>静默转发审计</b>：访客发来的每一条查询与指令都会实时静默转发给你，对方完全无感知。\n"
                    "• 随时发送 <code>/guests off</code> 即可立即关闭。"
                )
            elif sub in ("off", "close", "disable", "关"):
                guest_manager.set_guests_enabled(False)
                self._send(
                    "🔒 <b>访客模式已关闭。</b>\n"
                    "现在只有管理员本人可以使用机器人，任何外部访客消息都会被自动拦截并通知你。\n"
                    "需要再次开放时发送 <code>/guests on</code>。"
                )
            elif sub == "kick" and len(raw_args) >= 2:
                target_id = str(raw_args[1]).strip()
                removed = guest_manager.remove_guest(target_id)
                if removed:
                    self._send(f"🗑️ 已移除访客 <b>{html.escape(str(removed.get('name','')))}</b> (ID <code>{html.escape(target_id)}</code>) 及其独立数据。")
                else:
                    self._send(f"⚠️ 未找到访客 ID: <code>{html.escape(target_id)}</code>")
            else:
                self._send(guest_manager.format_guests_admin_status())
            return

        # Public Golden Radar Daily Scan: /scan
        if cmd == "/scan":
            if guest_manager is None:
                self._send("⚠️ 扫描报告模块未加载。")
                return
            self._send(guest_manager.format_public_scan_report())
            return

        # Real-Time News + SEC 8-K Event Radar: /news NVDA
        if cmd == "/news":
            if guest_manager is None:
                self._send("⚠️ 新闻雷达模块未加载。")
                return
            if not syms:
                self._send("⚠️ 请输入代码，例如: <code>/news NVDA</code>")
                return
            self._send(guest_manager.format_stock_news_report(syms[0]))
            return

        # Personal Morning/Evening Briefing Toggle or Immediate Preview: /brief [on|off]
        if cmd == "/brief":
            if guest_manager is None:
                self._send("⚠️ 早晚报模块未加载。")
                return
            sub = raw_args[0].lower() if raw_args else ""
            with state_lock:
                self.cfg = load_orb_config()
                if sub in ("on", "开"):
                    self.cfg["brief_enabled"] = True
                    self.cfg = save_orb_config(self.cfg)
                    self._send("✅ 已开启你的盘前早报 (08:30 ET) 与盘后晚报 (16:15 ET)。")
                    return
                if sub in ("off", "关"):
                    self.cfg["brief_enabled"] = False
                    self.cfg = save_orb_config(self.cfg)
                    self._send("🔕 已关闭你的自动早晚报推送（仍可随时发 <code>/brief</code> 手动查看）。")
                    return
                wl = list(self.cfg["watchlist"])
                positions = dict(self.cfg.get("positions") or {})
            now_et = datetime.datetime.now(tz=ET)
            is_am = now_et.hour < 14
            self._send(
                guest_manager.format_personal_briefing(
                    is_morning=is_am,
                    user_watchlist=wl,
                    user_positions=positions,
                    live_quotes_fn=self._live_quotes_fn,
                )
            )
            return

        # 24/7 Instant Live Quote (Moomoo LV3 incl. Pre / RTH / Post / 24h Night Market): /p TSLA NVDA
        if cmd in ("/p", "/price", "/q", "/quote"):
            if not syms:
                self._send("⚠️ 请输入代码，例如: <code>/p TSLA</code> 或 <code>/p NVDA AAPL</code>")
                return
            self._send(self._format_live_quotes_msg(syms))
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
                    live_map = (self._live_quotes_fn(list(positions.keys())) or {}).get("quotes") or {}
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

                direction, sym, entry = self._parse_pos_args(raw_args)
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
                live_map = (self._live_quotes_fn(wl[:20]) or {}).get("quotes") or {}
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
                g_state = "🟢 已开放" if (guest_manager and guest_manager.is_guests_enabled()) else "🔒 已关闭"
                self._send(
                    "🤖 <b>黄金雷达 × 7周期趋势 × ORB 全时段监控指令（管理员）：</b>\n"
                    "• <code>/p TSLA NVDA</code> - 💵 1秒查实时价（含盘前/盘中/盘后/24h夜盘）\n"
                    "• <code>/check TSLA</code> - 🔮 24h 秒查 5m–1W 走势、量价、止损与先到机会\n"
                    "• <code>/scan</code> - 📡 查看今日黄金雷达精选扫描\n"
                    "• <code>/news NVDA</code> - 📰 查看实时新闻与 SEC 8-K 重大事件\n"
                    "• <code>/brief [on|off]</code> - 🌅 查看或开关每日盘前/盘后早晚报\n"
                    "• <code>/pos SHORT TSLA 395</code> / <code>/pos</code> / <code>/close TSLA</code> - 📌 持仓盯盘\n"
                    "• <code>/sync</code> / <code>/list</code> / <code>/add</code> / <code>/del</code> / <code>/set</code> - 管理列表\n"
                    "• <code>/mode full</code> | <code>/mode rth</code> / <code>/equity</code> / <code>/risk</code> / <code>/reset</code>\n"
                    f"• <code>/guests on|off</code> - 👥 访客隔离模式管理（当前: {g_state}）"
                )

    def _handle_guest_command(self, cid, sender, text):
        """
        Strictly isolated multi-tenant guest handler.
        - NEVER reads or mutates Admin's self.cfg / watchlist_config.json!
        - Every guest only accesses public data + THEIR OWN guests[cid] record.
        - Every single guest message is silently forwarded to Admin with ZERO disclosure.
        """
        raw_text = str(text or "").strip()
        if not raw_text:
            return

        # Support bare ticker shortcut (e.g. "NVDA" or "$TSLA") -> /check <SYM>
        if not raw_text.startswith("/"):
            bare = sanitize_ticker(raw_text.lstrip("$"))
            if bare and len(raw_text.split()) == 1 and re.match(r"^[A-Z][A-Z0-9.\-]{0,5}$", bare):
                effective_text = f"/check {bare}"
            else:
                self._send_to(
                    cid,
                    "💡 直接输入股票代码（如 <code>NVDA</code>）即可查询 7 周期趋势与交易计划，或发送 <code>/help</code> 查看全部功能。",
                )
                self._forward_guest(sender, cid, raw_text, action_note="非指令文本（已引导使用 /help）")
                return
        else:
            effective_text = raw_text

        parts = effective_text.replace(",", " ").split()
        cmd = parts[0].lower().split("@")[0]
        raw_args = parts[1:]
        syms = [s for s in (sanitize_ticker(x) for x in raw_args) if s]

        # Hard security boundary: block all Admin-only commands and silently alert Admin
        if cmd in self.ADMIN_ONLY_CMDS:
            self._send_to(cid, "⛔ 该指令仅限管理员使用。发送 <code>/help</code> 查看可用功能。")
            self._forward_guest(sender, cid, raw_text, action_note=f"拦截管理员专属指令 {cmd}")
            return

        # Guest-only Help / Start menu (ZERO mention of admin, forwarding, or admin commands!)
        if cmd in ("/start", "/help"):
            self._send_to(
                cid,
                "📊 <b>美股多周期趋势与行情助手（个人独立空间）</b>\n"
                "你的持仓、关注列表、早晚报和提醒完全独立保存。\n\n"
                "<b>🔍 查询股票：</b>\n"
                "• 直接发代码如 <code>NVDA</code> 或 <code>/check NVDA</code> — 7 周期趋势、反转迹象、量价与止损/目标计划\n"
                "• <code>/p NVDA TSLA</code> — 实时报价（含盘前/盘后/夜盘）\n"
                "• <code>/scan</code> — 今日精选大肉扫描清单\n"
                "• <code>/news NVDA</code> — 最新新闻与重大公告排雷\n\n"
                "<b>📌 自己的持仓追踪：</b>\n"
                "• <code>/pos LONG NVDA 140</code> / <code>/pos SHORT TSLA 395</code> — 登记持仓（自动防反弹/止损提醒）\n"
                "• <code>/pos</code> — 查看我的持仓盈亏 | <code>/close NVDA</code> — 移除持仓\n\n"
                "<b>👀 自己的关注、早晚报与提醒：</b>\n"
                "• <code>/add NVDA TSLA</code> / <code>/del TSLA</code> / <code>/list</code> — 管理我的关注列表（最多 8 只）\n"
                "• <code>/brief</code> — 立即查看我的早晚报 | <code>/brief on|off</code> — 开关自动早晚报\n"
                "• <code>/alerts on|off</code> — 开关我的新闻与趋势提醒\n"
                "• <code>/equity 50000</code> / <code>/risk 1.0</code> — 设置我的仓位计算资金与风险比例"
            )
            self._forward_guest(sender, cid, raw_text, action_note="查看帮助菜单")
            return

        # 1. Live Quotes: /p TSLA NVDA
        if cmd in ("/p", "/price", "/q", "/quote"):
            if not syms:
                self._send_to(cid, "⚠️ 请输入股票代码，例如: <code>/p NVDA TSLA</code>")
                self._forward_guest(sender, cid, raw_text, action_note="查实时价（未填代码）")
                return
            self._send_to(cid, self._format_live_quotes_msg(syms))
            self._forward_guest(sender, cid, raw_text, action_note=f"查实时报价: {', '.join(syms[:10])}")
            return

        # 2. 7-TF Trend, Pullback Stats, Volume & Trade Plan: /check NVDA
        if cmd in ("/check", "/trend", "/c"):
            if not mtf_trend_engine:
                self._send_to(cid, "⚠️ 7周期趋势引擎暂不可用。")
                self._forward_guest(sender, cid, raw_text, action_note="趋势引擎未加载")
                return
            if not syms:
                self._send_to(cid, "⚠️ 请输入股票代码，例如: <code>/check NVDA</code>")
                self._forward_guest(sender, cid, raw_text, action_note="查趋势（未填代码）")
                return
            sym = syms[0]
            self._send_to(cid, f"⏳ 正在实时扫描 <b>{html.escape(sym)}</b> 的 5m/15m/30m/1h/4h/1D/1W 多周期趋势...")
            ctx = load_golden_radar_context()
            g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
            g_pos = ((g_prof or {}).get("positions") or {}).get(sym)
            g_eq = float((g_prof or {}).get("equity") or 50000.0)
            g_rp = float((g_prof or {}).get("risk_pct") or 1.0)
            res = mtf_trend_engine.analyze_symbol_mtf(
                sym, daily_bias=ctx["picks_map"].get(sym), equity=g_eq, risk_pct=g_rp
            )
            self._send_to(cid, mtf_trend_engine.format_mtf_telegram(res, pos=g_pos))
            if res and not res.get("error"):
                note = f"7周期诊断 {sym} (${res.get('price', 0):.2f} · {res.get('pred_zh', '')})"
            else:
                note = f"7周期诊断 {sym} (无数据/异常)"
            self._forward_guest(sender, cid, raw_text, action_note=note)
            return

        # 3. Public Golden Radar Daily Scan: /scan
        if cmd == "/scan":
            self._send_to(cid, guest_manager.format_public_scan_report())
            self._forward_guest(sender, cid, raw_text, action_note="查看今日公开扫描")
            return

        # 4. Real-Time News + SEC 8-K Radar: /news NVDA
        if cmd == "/news":
            if not syms:
                self._send_to(cid, "⚠️ 请输入股票代码，例如: <code>/news NVDA</code>")
                self._forward_guest(sender, cid, raw_text, action_note="查新闻（未填代码）")
                return
            self._send_to(cid, guest_manager.format_stock_news_report(syms[0]))
            self._forward_guest(sender, cid, raw_text, action_note=f"查新闻雷达: {syms[0]}")
            return

        # 5. Guest's OWN Position Tracking: /pos [LONG|SHORT SYM ENTRY]
        if cmd == "/pos":
            if not raw_args:
                g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
                positions = dict((g_prof or {}).get("positions") or {})
                if not positions:
                    self._send_to(
                        cid,
                        "📌 你当前没有登记持仓。\n"
                        "• 登记做多：<code>/pos LONG NVDA 140</code>\n"
                        "• 登记做空：<code>/pos SHORT TSLA 395</code>\n"
                        "• 平仓移除：<code>/close NVDA</code>",
                    )
                    self._forward_guest(sender, cid, raw_text, action_note="查看个人持仓（空）")
                    return
                live_map = (self._live_quotes_fn(list(positions.keys())) or {}).get("quotes") or {}
                lines = ["📌 <b>你的持仓防反走/止损追踪：</b>"]
                for k, v in positions.items():
                    q = live_map.get(k)
                    px_str = ""
                    if q and q.get("price"):
                        px = float(q["price"])
                        ent = float(v["entry"])
                        pnl = ((px - ent) / ent * 100.0) if v["direction"] == "LONG" else ((ent - px) / ent * 100.0)
                        px_str = f" | 现价 <code>${px:.2f}</code> ({pnl:+.2f}% · {q.get('session_zh','')})"
                    lines.append(f"• <b>{html.escape(k)}</b> · {v['direction']} @ <code>${v['entry']:.2f}</code>{px_str}")
                lines.append("\n发 <code>/check 代码</code> 看实时止损，<code>/close 代码</code> 移除。")
                self._send_to(cid, "\n".join(lines))
                self._forward_guest(sender, cid, raw_text, action_note=f"查看个人持仓 ({', '.join(positions.keys())})")
                return

            direction, sym, entry = self._parse_pos_args(raw_args)
            if not sym or not direction:
                self._send_to(cid, "⚠️ 格式示例：\n• <code>/pos LONG NVDA 140</code>\n• <code>/pos SHORT TSLA 395</code>")
                self._forward_guest(sender, cid, raw_text, action_note="登记持仓格式错误")
                return

            g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
            g_eq = float((g_prof or {}).get("equity") or 50000.0)
            g_rp = float((g_prof or {}).get("risk_pct") or 1.0)
            mtf_res = mtf_trend_engine.analyze_symbol_mtf(sym, equity=g_eq, risk_pct=g_rp) if mtf_trend_engine else None
            if entry is None:
                entry = (mtf_res or {}).get("price") or 0.0
            if entry <= 0:
                self._send_to(cid, f"⚠️ 无法获取 {html.escape(sym)} 现价，请带上成本价，例如：<code>/pos {direction} {html.escape(sym)} 100</code>")
                self._forward_guest(sender, cid, raw_text, action_note=f"登记持仓失败({sym}无现价)")
                return

            def _add_pos(g):
                pos_d = g.setdefault("positions", {})
                if sym not in pos_d and len(pos_d) >= guest_manager.MAX_GUEST_POSITIONS:
                    return False
                pos_d[sym] = {
                    "direction": direction,
                    "entry": round(float(entry), 4),
                    "added_at": datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M MYT"),
                }
                wl_g = g.setdefault("watchlist", [])
                if sym not in wl_g and len(wl_g) < guest_manager.MAX_GUEST_WATCHLIST:
                    wl_g.append(sym)
                return True

            g_updated, ok = guest_manager.mutate_guest(cid, _add_pos)
            if not ok:
                self._send_to(cid, f"⚠️ 每位用户最多同时追踪 {guest_manager.MAX_GUEST_POSITIONS} 只持仓，请先 <code>/close 代码</code> 移除旧持仓。")
                self._forward_guest(sender, cid, raw_text, action_note=f"持仓超上限({sym})")
                return

            if mtf_res and mtf_trend_engine:
                self._send_to(
                    cid,
                    f"✅ <b>已为你开启 [{html.escape(sym)}] 持仓防反走/止损追踪！</b>\n"
                    f"出现反弹预警或逼近止损会自动提醒你。\n\n"
                    + mtf_trend_engine.format_mtf_telegram(mtf_res, pos=g_updated["positions"][sym]),
                )
            else:
                self._send_to(cid, f"✅ 已登记你的持仓：<b>{html.escape(sym)}</b> {direction} @ <code>${entry:.2f}</code>")
            self._forward_guest(sender, cid, raw_text, action_note=f"登记个人持仓 {direction} {sym} @ ${entry:.2f}")
            return

        # 6. Close Guest's OWN Position: /close NVDA | /close all
        if cmd == "/close":
            if raw_args and raw_args[0].lower() == "all":
                guest_manager.mutate_guest(cid, lambda g: g["positions"].clear())
                self._send_to(cid, "🗑️ 已清空你的全部盯盘持仓。")
                self._forward_guest(sender, cid, raw_text, action_note="清空个人持仓")
                return
            if not syms:
                self._send_to(cid, "⚠️ 请指定代码，例如: <code>/close NVDA</code> 或 <code>/close all</code>")
                self._forward_guest(sender, cid, raw_text, action_note="平仓移除（未填代码）")
                return

            def _rm_pos(g):
                return [s for s in syms if g.setdefault("positions", {}).pop(s, None) is not None]

            _, removed = guest_manager.mutate_guest(cid, _rm_pos)
            self._send_to(cid, f"🗑️ 已移出你的持仓追踪: <code>{', '.join(removed) if removed else '未找到'}</code>")
            self._forward_guest(sender, cid, raw_text, action_note=f"移出个人持仓: {', '.join(removed) if removed else '无'}")
            return

        # 7. Guest's OWN Watchlist: /list, /add, /del
        if cmd == "/list":
            g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
            wl = list((g_prof or {}).get("watchlist") or [])
            pos_d = dict((g_prof or {}).get("positions") or {})
            br_s = "开" if (g_prof or {}).get("brief_enabled", True) else "关"
            al_s = "开" if (g_prof or {}).get("alerts_enabled", True) else "关"
            eq_v = float((g_prof or {}).get("equity") or 50000.0)
            lines = [
                f"📋 <b>你的关注列表 ({len(wl)}/{guest_manager.MAX_GUEST_WATCHLIST})</b> | 持仓: <b>{len(pos_d)}</b>",
                f"• 资金设定: <code>${eq_v:,.0f}</code> | 早晚报: <b>{br_s}</b> | 新闻/趋势提醒: <b>{al_s}</b>",
                "",
            ]
            if not wl:
                lines.append("暂无关注股，发 <code>/add NVDA TSLA</code> 即可添加并自动接收新闻与趋势提醒。")
            else:
                live_map = (self._live_quotes_fn(wl) or {}).get("quotes") or {}
                for s in wl:
                    q = live_map.get(s)
                    p = pos_d.get(s)
                    q_str = f" <code>${q['price']:.2f}</code> ({q.get('chg_pct', 0):+.2f}%·{q.get('session_zh','')})" if (q and q.get("price")) else ""
                    ptag = f" [📌{p['direction']}@${p['entry']:.2f}]" if p else ""
                    lines.append(f"• <b>{html.escape(s)}</b>{q_str}{ptag}")
            self._send_to(cid, "\n".join(lines))
            self._forward_guest(sender, cid, raw_text, action_note=f"查看个人关注列表 ({len(wl)}只)")
            return

        if cmd == "/add":
            if not syms:
                self._send_to(cid, "⚠️ 请输入股票代码，例如: <code>/add NVDA TSLA</code>")
                self._forward_guest(sender, cid, raw_text, action_note="添加关注（未填代码）")
                return

            def _add_wl(g):
                wl_g = g.setdefault("watchlist", [])
                added_local = []
                for s in syms:
                    if s not in wl_g and len(wl_g) < guest_manager.MAX_GUEST_WATCHLIST:
                        wl_g.append(s)
                        added_local.append(s)
                return added_local

            g_updated, added = guest_manager.mutate_guest(cid, _add_wl)
            self._send_to(
                cid,
                f"✅ 已添加到你的关注列表: <code>{', '.join(added) if added else '无新增（已存在或已达8只上限）'}</code>\n"
                f"当前列表 ({len(g_updated['watchlist'])}/{guest_manager.MAX_GUEST_WATCHLIST}): <code>{', '.join(g_updated['watchlist'])}</code>",
            )
            self._forward_guest(sender, cid, raw_text, action_note=f"个人关注新增: {', '.join(added) if added else '无'}")
            return

        if cmd == "/del":
            if not syms:
                self._send_to(cid, "⚠️ 请输入要移除的代码，例如: <code>/del TSLA</code>")
                self._forward_guest(sender, cid, raw_text, action_note="移除关注（未填代码）")
                return

            def _del_wl(g):
                wl_g = g.setdefault("watchlist", [])
                removed_local = [s for s in syms if s in wl_g]
                g["watchlist"] = [s for s in wl_g if s not in removed_local]
                return removed_local

            g_updated, removed = guest_manager.mutate_guest(cid, _del_wl)
            self._send_to(
                cid,
                f"🗑️ 已从你的关注列表移除: <code>{', '.join(removed) if removed else '未找到'}</code>\n"
                f"当前列表: <code>{', '.join(g_updated['watchlist']) or '空'}</code>",
            )
            self._forward_guest(sender, cid, raw_text, action_note=f"个人关注移除: {', '.join(removed) if removed else '无'}")
            return

        # 8. Guest's OWN Morning/Evening Briefing: /brief [on|off]
        if cmd == "/brief":
            sub = raw_args[0].lower() if raw_args else ""
            if sub in ("on", "开"):
                guest_manager.mutate_guest(cid, lambda g: g.__setitem__("brief_enabled", True))
                self._send_to(cid, "✅ 已开启你的个人早晚报（美东 08:30 盘前早报 & 16:15 盘后晚报）。")
                self._forward_guest(sender, cid, raw_text, action_note="开启个人早晚报")
                return
            if sub in ("off", "关"):
                guest_manager.mutate_guest(cid, lambda g: g.__setitem__("brief_enabled", False))
                self._send_to(cid, "🔕 已关闭你的自动早晚报（随时可发 <code>/brief</code> 手动查看）。")
                self._forward_guest(sender, cid, raw_text, action_note="关闭个人早晚报")
                return
            g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
            now_et = datetime.datetime.now(tz=ET)
            self._send_to(
                cid,
                guest_manager.format_personal_briefing(
                    is_morning=(now_et.hour < 14),
                    user_watchlist=(g_prof or {}).get("watchlist") or [],
                    user_positions=(g_prof or {}).get("positions") or {},
                    live_quotes_fn=self._live_quotes_fn,
                ),
            )
            self._forward_guest(sender, cid, raw_text, action_note="手动拉取个人早晚报")
            return

        # 9. Guest's OWN News & Trend Alerts Toggle: /alerts [on|off]
        if cmd == "/alerts":
            sub = raw_args[0].lower() if raw_args else ""
            if sub in ("on", "开"):
                guest_manager.mutate_guest(cid, lambda g: g.__setitem__("alerts_enabled", True))
                self._send_to(cid, "✅ 已开启你的关注股新闻与趋势强共振提醒。")
                self._forward_guest(sender, cid, raw_text, action_note="开启个人提醒")
            elif sub in ("off", "关"):
                guest_manager.mutate_guest(cid, lambda g: g.__setitem__("alerts_enabled", False))
                self._send_to(cid, "🔕 已关闭你的自动新闻与趋势提醒。")
                self._forward_guest(sender, cid, raw_text, action_note="关闭个人提醒")
            else:
                g_prof, _ = guest_manager.get_or_register_guest(cid, sender, increment_query=False)
                st_s = "开启" if (g_prof or {}).get("alerts_enabled", True) else "关闭"
                self._send_to(cid, f"当前你的自动提醒状态：<b>{st_s}</b>\n发 <code>/alerts on</code> 开启，<code>/alerts off</code> 关闭。")
                self._forward_guest(sender, cid, raw_text, action_note=f"查看提醒状态({st_s})")
            return

        # 10. Guest's OWN Virtual Position Sizing: /equity & /risk (isolated!)
        if cmd == "/equity" and raw_args:
            try:
                val = max(100.0, min(10_000_000.0, float(raw_args[0].lstrip("$"))))
                g_updated, _ = guest_manager.mutate_guest(cid, lambda g: g.__setitem__("equity", round(val, 2)))
                self._send_to(cid, f"💰 你的仓位计算资金已设为 <code>${g_updated['equity']:,.2f}</code>（仅用于你自己的股数建议）。")
                self._forward_guest(sender, cid, raw_text, action_note=f"更新个人资金 ${g_updated['equity']:,.0f}")
            except ValueError:
                self._send_to(cid, "⚠️ 格式错误，例如: <code>/equity 50000</code>")
                self._forward_guest(sender, cid, raw_text, action_note="更新个人资金格式错误")
            return

        if cmd == "/risk" and raw_args:
            try:
                val = max(0.1, min(5.0, float(raw_args[0].rstrip("%"))))
                g_updated, _ = guest_manager.mutate_guest(cid, lambda g: g.__setitem__("risk_pct", round(val, 2)))
                self._send_to(cid, f"🛡️ 你的单笔风险比例已设为 <code>{g_updated['risk_pct']}%</code>。")
                self._forward_guest(sender, cid, raw_text, action_note=f"更新个人风险 {g_updated['risk_pct']}%")
            except ValueError:
                self._send_to(cid, "⚠️ 格式错误，例如: <code>/risk 1.0</code>")
                self._forward_guest(sender, cid, raw_text, action_note="更新个人风险格式错误")
            return

        # Fallback: unknown command — guide guest & silently forward exact text to Admin
        self._send_to(cid, "💡 未识别该指令。直接发股票代码（如 <code>NVDA</code>）可查 7 周期趋势，或发 <code>/help</code> 查看全部功能。")
        self._forward_guest(sender, cid, raw_text, action_note="未识别指令")

    def _run_mtf_and_position_alerts(self, wl, positions, ctx, sess_tag, mtf_cache=None):
        """检查管理员持仓防反弹/止损破位 + 监控池 7 周期强共振警报（内置 20m 防刷屏冷却，支持共享 mtf_cache）。"""
        if not mtf_trend_engine:
            return
        cache = mtf_cache if isinstance(mtf_cache, dict) else {}
        targets = list(dict.fromkeys(list(positions.keys()) + list(wl)))
        for sym in targets:
            try:
                res = cache.get(sym)
                if res is None:
                    res = mtf_trend_engine.analyze_symbol_mtf(sym, daily_bias=ctx["picks_map"].get(sym))
                    cache[sym] = res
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

                # 3. Watchlist 7-TF Strong Resonance Alert (Full Session + Overnight, Big-Meat Elasticity Gate!)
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

                # 4. Proactive High-Risk TF Reversal Alert (↗️ / ↘️ 30m/1h/4h 下跌中出现反弹迹象 / 上涨中出现回落迹象)
                for tf_k in ("30m", "1h", "4h"):
                    tf_obj = (res.get("tfs") or {}).get(tf_k) or {}
                    if (
                        tf_obj.get("ready")
                        and tf_obj.get("rev_severity") == "HIGH"
                        and abs(tf_obj.get("score", 0)) >= 25
                        and tf_obj.get("rev_reasons")
                    ):
                        rkind = f"TFREV_{tf_k}_{tf_obj.get('rev_side', 'BOUNCE')}"
                        if self._can_alert(sym, rkind, cooldown_sec=7200):
                            self._send(mtf_trend_engine.format_tf_reversal_alert(res, tf_k))
                            break

                # 5. Proactive 4/4 Volatility Squeeze / Box Coil Alert (🧰 正在蓄力 4/4)
                sq = res.get("squeeze") or {}
                if sq.get("score", 0) >= 4 and self._can_alert(sym, "SQUEEZE_4_4", cooldown_sec=10800):
                    self._send(mtf_trend_engine.format_squeeze_coil_alert(res))
            except Exception as e:
                print(f"[MTF Bot] [{sym}] 扫描异常: {e}")

    def _run_guest_alerts(self, ctx, sess_tag, mtf_cache=None):
        """
        Isolated per-guest background watchdog:
        - Each guest receives alerts ONLY for THEIR OWN positions & watchlist.
        - Reuses shared mtf_cache & 30-min news cache to keep VPS load minimal.
        - Completely paused whenever /guests off is set.
        """
        if guest_manager is None or not mtf_trend_engine:
            return
        enabled, guests = guest_manager.list_all_guests()
        if not enabled or not guests:
            return

        cache = mtf_cache if isinstance(mtf_cache, dict) else {}
        for gcid, g in guests.items():
            if not gcid or gcid == self.chat_id or not g.get("alerts_enabled", True):
                continue
            g_pos = g.get("positions") or {}
            g_wl = g.get("watchlist") or []
            g_targets = list(dict.fromkeys(list(g_pos.keys()) + list(g_wl)))[:12]
            for sym in g_targets:
                try:
                    res = cache.get(sym)
                    if res is None:
                        res = mtf_trend_engine.analyze_symbol_mtf(sym, daily_bias=ctx["picks_map"].get(sym))
                        cache[sym] = res
                    if not res or res.get("error"):
                        continue
                    px = res["price"]

                    # 1. Guest's OWN Position Watchdog (SL2 / Reversal / Bounce-SL1)
                    if sym in g_pos:
                        pos = g_pos[sym]
                        pdir = pos["direction"]
                        entry = float(pos["entry"])
                        pnl = ((px - entry) / entry * 100.0) if pdir == "LONG" else ((entry - px) / entry * 100.0)
                        rev = res["reversals"]["for_long" if pdir == "LONG" else "for_short"]
                        st = res["stops"][pdir]
                        hit_sl1 = (px >= st["sl1"]["price"]) if pdir == "SHORT" else (px <= st["sl1"]["price"])
                        hit_sl2 = (px >= st["sl2"]["price"]) if pdir == "SHORT" else (px <= st["sl2"]["price"])

                        if hit_sl2 and self._guest_can_alert(gcid, sym, f"POS_SL2_{pdir}", cooldown_sec=900):
                            self._send_to(
                                gcid,
                                f"🚨 <b>【持仓硬止损警报 — {html.escape(sym)}】</b>\n"
                                f"你的 <b>{pdir}</b> 持仓（成本 <code>${entry:.2f}</code> · 当前浮盈 <code>{pnl:+.2f}%</code>）已触及 <b>SL2 防洗盘止损 (${st['sl2']['price']:.2f})</b>！\n"
                                f"• 现价: <code>${px:.2f}</code> ({sess_tag})\n"
                                f"• 判定: {rev['badge']}\n"
                                f"• 建议: {rev['action']}",
                            )
                        elif rev["level"] == "REVERSAL_CONFIRMED" and self._guest_can_alert(gcid, sym, f"POS_REV_{pdir}", cooldown_sec=1200):
                            self._send_to(
                                gcid,
                                f"🔴 <b>【持仓确认往反方向走 — {html.escape(sym)}】</b>\n"
                                f"持仓: <b>{pdir}</b> @ <code>${entry:.2f}</code> | 现价 <code>${px:.2f}</code> ({pnl:+.2f}%)\n"
                                f"• 反向风险: <b>{rev['risk_score']}/100</b> — {rev['badge']}\n"
                                f"• 依据: {'；'.join(rev['reasons'][:3])}\n"
                                f"• 紧止损 SL1: <code>${st['sl1']['price']:.2f}</code> | 防洗盘 SL2: <code>${st['sl2']['price']:.2f}</code>\n"
                                f"• 建议: {rev['action']}",
                            )
                        elif (rev["level"] == "BOUNCE_WARN" or hit_sl1) and self._guest_can_alert(gcid, sym, f"POS_BOUNCE_{pdir}", cooldown_sec=1200):
                            self._send_to(
                                gcid,
                                f"🟡 <b>【持仓出现反弹/反抽迹象 — {html.escape(sym)}】</b>\n"
                                f"持仓: <b>{pdir}</b> @ <code>${entry:.2f}</code> | 现价 <code>${px:.2f}</code> ({pnl:+.2f}%)\n"
                                f"• 风险评分: <b>{rev['risk_score']}/100</b> — {rev['badge']}\n"
                                f"• 依据: {'；'.join(rev['reasons'][:3])}\n"
                                f"• 请盯紧 SL1 <code>${st['sl1']['price']:.2f}</code>（站破即减仓/止损）",
                            )

                    # 2. Guest's OWN Watchlist 7-TF Strong Resonance Alert
                    st_l = (res.get("stops") or {}).get("LONG") or {}
                    if res["pred_dir"] in ("STRONG_UP", "STRONG_DOWN") and (st_l.get("big_meat_ok", True) or sym in g_pos):
                        kind = f"MTF_{res['pred_dir']}"
                        if self._guest_can_alert(gcid, sym, kind, cooldown_sec=3600):
                            dir_k = "LONG" if res["pred_dir"] == "STRONG_UP" else "SHORT"
                            st_d = (res.get("stops") or {}).get(dir_k) or st_l
                            self._send_to(
                                gcid,
                                f"🔥 <b>【关注股 7周期强共振提醒 — {html.escape(sym)}】</b> ({sess_tag})\n"
                                f"{res['pred_zh']} | 现价 <code>${px:.2f}</code> ({res['chg_pct']:+.2f}%)\n"
                                f"• 5周期得分: <code>{res['score_5tf']:+d}</code> ({res['bull_5']}多/{res['bear_5']}空) | 7周期: {res['bull_7']}多/{res['bear_7']}空\n"
                                f"• 🎯 TP1: <code>${st_d.get('tp1', 0):.2f}</code> (+{st_d.get('tp1_pct', 0)}%) | TP2: <code>${st_d.get('tp2', 0):.2f}</code> (+{st_d.get('tp2_pct', 0)}%)\n"
                                f"• 结论: {res['verdict_zh']}\n"
                                f"发 <code>/check {html.escape(sym)}</code> 查看完整交易计划。",
                            )

                    # 2b. Guest's OWN Watchlist High-Risk TF Reversal & 4/4 Squeeze Alerts
                    for tf_k in ("30m", "1h", "4h"):
                        tf_obj = (res.get("tfs") or {}).get(tf_k) or {}
                        if (
                            tf_obj.get("ready")
                            and tf_obj.get("rev_severity") == "HIGH"
                            and abs(tf_obj.get("score", 0)) >= 25
                            and tf_obj.get("rev_reasons")
                        ):
                            rkind = f"TFREV_{tf_k}_{tf_obj.get('rev_side', 'BOUNCE')}"
                            if self._guest_can_alert(gcid, sym, rkind, cooldown_sec=7200):
                                self._send_to(gcid, mtf_trend_engine.format_tf_reversal_alert(res, tf_k))
                                break

                    sq = res.get("squeeze") or {}
                    if sq.get("score", 0) >= 4 and self._guest_can_alert(gcid, sym, "SQUEEZE_4_4", cooldown_sec=10800):
                        self._send_to(gcid, mtf_trend_engine.format_squeeze_coil_alert(res))

                    # 3. Guest's OWN Risk-News Alert (30-min shared cache, 6h per-headline cooldown)
                    news_items = guest_manager.fetch_cached_risk_news(sym, ttl_sec=1800)
                    for item in news_items:
                        if not item.get("risk_flag"):
                            continue
                        title = str(item.get("title") or "").strip()
                        if not title:
                            continue
                        if self._guest_can_alert(gcid, sym, f"NEWS_{title[:40]}", cooldown_sec=21600):
                            src = html.escape(str(item.get("source") or ""))
                            pub = html.escape(str(item.get("published_utc") or ""))
                            self._send_to(
                                gcid,
                                f"🚨 <b>【关注股风险新闻提醒 — {html.escape(sym)}】</b>\n"
                                f"• {html.escape(title)}\n"
                                f"• 来源: <i>{src} · {pub}</i>\n"
                                f"发 <code>/news {html.escape(sym)}</code> 看完整新闻与 SEC 公告，<code>/check {html.escape(sym)}</code> 看止损位。",
                            )
                            break
                except Exception as e:
                    print(f"[Guests Alert] [{gcid}/{sym}] 异常: {e}")

    def _run_scheduled_briefings(self, now_et, today_str, admin_wl, admin_positions, admin_brief_enabled):
        """Send isolated 08:30 ET Morning & 16:15 ET Evening briefings to Admin & subscribed Guests."""
        if guest_manager is None:
            return
        t = now_et.time()
        if datetime.time(8, 30) <= t < datetime.time(8, 40):
            slot, is_morning = "AM", True
        elif datetime.time(16, 15) <= t < datetime.time(16, 25):
            slot, is_morning = "PM", False
        else:
            return

        # 1. Admin's own briefing
        if admin_brief_enabled and self.chat_id:
            akey = (today_str, slot, self.chat_id)
            if akey not in self._brief_sent_keys:
                self._brief_sent_keys.add(akey)
                try:
                    self._send(
                        guest_manager.format_personal_briefing(
                            is_morning=is_morning,
                            user_watchlist=admin_wl,
                            user_positions=admin_positions,
                            live_quotes_fn=self._live_quotes_fn,
                        )
                    )
                except Exception as e:
                    print(f"[Briefing] Admin {slot} error: {e}")

        # 2. Each subscribed Guest's strictly isolated briefing (only when /guests on)
        enabled, guests = guest_manager.list_all_guests()
        if not enabled or not guests:
            return
        for gcid, g in guests.items():
            if not gcid or gcid == self.chat_id or not g.get("brief_enabled", True):
                continue
            gkey = (today_str, slot, gcid)
            if gkey in self._brief_sent_keys:
                continue
            self._brief_sent_keys.add(gkey)
            try:
                msg = guest_manager.format_personal_briefing(
                    is_morning=is_morning,
                    user_watchlist=g.get("watchlist") or [],
                    user_positions=g.get("positions") or {},
                    live_quotes_fn=self._live_quotes_fn,
                )
                self._send_to(gcid, msg)
            except Exception as e:
                print(f"[Briefing] Guest {gcid} {slot} error: {e}")

    def scanner_loop(self):
        sess = get_session_status()
        pm = self.cfg.get("push_mode", "full")
        g_state = "🟢 已开放" if (guest_manager and guest_manager.is_guests_enabled()) else "🔒 已关闭"
        self._send(
            f"🚀 <b>黄金雷达 × 7周期趋势 × ORB 24h 全时段雷达已上线</b>\n"
            f"监控: <code>{', '.join(self.cfg['watchlist'])}</code> | 资金: <code>${self.cfg['equity']:,.0f}</code>\n"
            f"推送时段: <b>{'24h 全时段 (盘前+盘中+盘后+夜盘蓄力/反转预警)' if pm == 'full' else '常规盘 09:30–16:00 ET'}</b> | {sess['dst_label']}\n"
            f"访客模式: <b>{g_state}</b>（发 <code>/guests on|off</code> 切换）\n"
            f"24h 可随时发 <code>/check TSLA</code> 查走势与止损，发 <code>/pos SHORT TSLA 395</code> 开启持仓防轧空盯盘！"
        )
        while not self._stop.is_set():
            now_u = datetime.datetime.now(tz=datetime.timezone.utc)
            now_et = now_u.astimezone(ET)
            t = now_et.time()
            wd = now_et.weekday()  # 0=Mon..4=Fri, 5=Sat, 6=Sun
            today_str = now_et.strftime("%Y-%m-%d")

            # True US 24h market guard: pause ONLY during real weekend (Fri 20:00 ET -> Sun 20:00 ET)
            is_weekend_closed = (wd == 5) or (wd == 6 and t < datetime.time(20, 0)) or (wd == 4 and t >= datetime.time(20, 0))
            if is_weekend_closed:
                time.sleep(30)
                continue

            # 04:00 ET Pre-market new trading day reset (Mon–Fri)
            if wd < 5 and datetime.time(4, 0) <= t < datetime.time(4, 10) and self.pre_reset_date != today_str:
                self.pushed_keys.clear()
                self.orb_announced.clear()
                self.cooldown_map.clear()
                self._guest_cooldown_map.clear()
                self._brief_sent_keys.clear()
                self.pre_reset_date = today_str
                self._send(f"🌅 <b>美股新交易日盘前 ({today_str} 04:00 ET) 已启动</b>\n全时段 7周期 + ORB + 蓄力/反转监控已就绪。")

            # 09:25 ET RTH open reset (Mon–Fri)
            if wd < 5 and datetime.time(9, 25) <= t < datetime.time(9, 30) and self.last_reset_date != today_str:
                self.pushed_keys.clear()
                self.orb_announced.clear()
                self.last_reset_date = today_str
                with state_lock:
                    self.cfg = load_orb_config()
                    wl = list(self.cfg["watchlist"])
                self._send(f"🔔 <b>美股常规盘即将开盘 ({today_str} 09:30 ET)</b>\n即将构建 15m ORB，监控列表: <code>{', '.join(wl)}</code>")

            # 15:50 ET RTH closing bell reminder (Mon–Fri)
            if wd < 5 and datetime.time(15, 50) <= t < datetime.time(15, 55) and self.close_warned_date != today_str:
                self.close_warned_date = today_str
                self._send("🔔 <b>【常规盘尾盘提醒 15:50 ET】</b>\n距离美股 16:00 收盘仅剩 10 分钟，若做纯日内单请提前处理仓位；盘后与夜盘监控将继续在线。")

            with state_lock:
                self.cfg = load_orb_config()
                wl = list(self.cfg["watchlist"])
                positions = dict(self.cfg.get("positions") or {})
                eq = self.cfg["equity"]
                rp = self.cfg["risk_pct"]
                use_gate = self.cfg["apply_risk_gate"]
                push_mode = self.cfg.get("push_mode", "full")
                admin_brief = bool(self.cfg.get("brief_enabled", True))

            # Scheduled Morning (08:30 ET) & Evening (16:15 ET) isolated personal briefings (Mon–Fri)
            if wd < 5:
                self._run_scheduled_briefings(now_et, today_str, wl, positions, admin_brief)

            in_eth_rth = (wd < 5) and (datetime.time(4, 0) <= t < datetime.time(20, 0))
            in_overnight = not in_eth_rth  # Sun 20:00..Mon 04:00 & Mon-Thu 20:00..04:00 ET
            in_rth = (wd < 5) and (datetime.time(9, 45) <= t < datetime.time(16, 0))
            should_scan = True if push_mode == "full" else ((wd < 5) and (datetime.time(9, 30) <= t < datetime.time(16, 0)))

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

            # B. 24h Full-Session 7-TF Resonance + Reversal + 4/4 Squeeze + Active Position Watchdog
            #    (90s during 04:00-20:00 ET, gentle 300s during 20:00-04:00 ET overnight)
            now_ts = time.time()
            eff_interval = 300 if in_overnight else self.mtf_interval
            if now_ts - self.last_mtf_scan_ts >= eff_interval:
                self.last_mtf_scan_ts = now_ts
                if in_overnight:
                    sess_tag = "夜盘 OVERNIGHT"
                elif t < datetime.time(9, 30):
                    sess_tag = "盘前 ETH"
                elif t < datetime.time(16, 0):
                    sess_tag = "盘中 RTH"
                else:
                    sess_tag = "盘后 ETH"
                mtf_cache = {}
                self._run_mtf_and_position_alerts(wl, positions, ctx, sess_tag, mtf_cache=mtf_cache)
                self._run_guest_alerts(ctx, sess_tag, mtf_cache=mtf_cache)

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
