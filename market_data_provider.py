#!/usr/bin/env python3
"""
Unified Real-Time US Stock Market Data Provider
Priority:
  1. Moomoo Official CLI (`moomoo` + OAuth 2.1 REST API — NO OpenD needed, ~10MB RAM, LV3 Quotes/Klines/OrderBook + 24h Overnight!)
     Enabled when MOOMOO_ENABLED=1 and `moomoo` CLI is installed & authenticated (`token.json` present).
  2. Moomoo OpenD Legacy SDK (`moomoo-api` TCP 127.0.0.1:11111) if running.
  3. Yahoo Finance v8 Chart API (zero-dependency pure Python stdlib automatic fallback).

Zero third-party Python dependencies required; never breaks GitHub Actions CI.
"""
import concurrent.futures
import datetime
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

try:
    import moomoo as ft  # optional legacy OpenD SDK
    _HAS_MOOMOO_SDK = True
except Exception:
    ft = None
    _HAS_MOOMOO_SDK = False

_MOOMOO_LOCK = threading.Lock()
_MOOMOO_CTX = None
_MOOMOO_FAIL_UNTIL = 0.0
_MOOMOO_LAST_ERR = None
_MOOMOO_SUB_OB = set()

_CLI_FAIL_UNTIL = 0.0
_CLI_LAST_ERR = None

_RANGE_DAYS = {
    "1d": 3,
    "2d": 5,
    "5d": 8,
    "10d": 15,
    "1mo": 35,
    "60d": 65,
    "3mo": 95,
    "6mo": 190,
    "1y": 380,
    "2y": 750,
    "3y": 1120,
}

_YAHOO_ONLY_SYMBOLS = {"^VIX", "^TNX", "^GSPC", "^IXIC", "DX-Y.NYB", "GC=F", "CL=F", "BTC-USD"}


def _env_bool(name, default=False):
    v = (os.environ.get(name) or "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def _moomoo_cfg():
    enabled = _env_bool("MOOMOO_ENABLED", False)
    host = (os.environ.get("MOOMOO_HOST") or "127.0.0.1").strip()
    try:
        port = int(os.environ.get("MOOMOO_PORT") or "11111")
    except ValueError:
        port = 11111
    extended = _env_bool("MOOMOO_EXTENDED", True)
    lv3 = _env_bool("MOOMOO_LV3", True)
    return enabled, host, port, extended, lv3


def _find_moomoo_cli():
    for cand in (
        os.environ.get("MOOMOO_CLI_BIN") or "",
        "/usr/local/bin/moomoo",
        os.path.expanduser("~/.moomoo/bin/moomoo"),
        shutil.which("moomoo") or "",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _moomoo_token_file():
    custom = (os.environ.get("MOOMOO_TOKEN_FILE") or "").strip()
    if custom:
        return custom
    shared = os.path.join(BASE_DIR, ".moomoo", "token.json")
    if os.path.exists(shared):
        return shared
    home_tok = os.path.expanduser("~/.moomoo/token.json")
    if os.path.exists(home_tok):
        return home_tok
    return shared


def _moomoo_cli_ready():
    enabled, _, _, _, _ = _moomoo_cfg()
    if not enabled:
        return False, None, None
    cli = _find_moomoo_cli()
    if not cli:
        return False, None, None
    tok = _moomoo_token_file()
    if not os.path.isfile(tok) or os.path.getsize(tok) < 10:
        return False, cli, tok
    return True, cli, tok


_CLI_SEM = threading.Semaphore(2)
_CLI_CONSEC_FAILS = 0


def _run_moomoo_cli(args, timeout=18, trip_breaker=True):
    global _CLI_FAIL_UNTIL, _CLI_LAST_ERR, _CLI_CONSEC_FAILS
    if trip_breaker and time.time() < _CLI_FAIL_UNTIL:
        return None
    ready, cli, tok = _moomoo_cli_ready()
    if not ready:
        return None
    cmd = [cli, "--token-file", tok] + list(args) + ["--format", "json"]
    env = os.environ.copy()
    env["HOME"] = os.path.dirname(os.path.dirname(tok)) if tok.endswith("/.moomoo/token.json") else BASE_DIR
    with _CLI_SEM:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:240]
                _CLI_LAST_ERR = err_msg
                print(f"[Moomoo CLI] cmd={args[:3]} failed: {err_msg}")
                if trip_breaker:
                    _CLI_CONSEC_FAILS += 1
                    low = err_msg.lower()
                    if any(k in low for k in ("expired", "sign in", "login", "invalid_token")) and _CLI_CONSEC_FAILS >= 2:
                        _CLI_FAIL_UNTIL = time.time() + 45.0
                return None
            out = (proc.stdout or "").strip()
            if not out:
                return None
            # Find JSON start in case CLI prints a warning line before JSON
            idx_obj = out.find("{")
            idx_arr = out.find("[")
            starts = [i for i in (idx_obj, idx_arr) if i >= 0]
            if not starts:
                return None
            parsed = json.loads(out[min(starts):])
            if trip_breaker:
                _CLI_CONSEC_FAILS = 0
                _CLI_FAIL_UNTIL = 0.0
            return parsed
        except Exception as e:
            _CLI_LAST_ERR = str(e)[:180]
            print(f"[Moomoo CLI] cmd={args[:3]} exception: {_CLI_LAST_ERR}")
            if trip_breaker:
                _CLI_CONSEC_FAILS += 1
                if _CLI_CONSEC_FAILS >= 3:
                    _CLI_FAIL_UNTIL = time.time() + 20.0
            return None


def _tcp_reachable(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _close_moomoo_ctx():
    global _MOOMOO_CTX
    if _MOOMOO_CTX is not None:
        try:
            _MOOMOO_CTX.close()
        except Exception:
            pass
        _MOOMOO_CTX = None
    _MOOMOO_SUB_OB.clear()


def _get_moomoo_ctx():
    global _MOOMOO_CTX, _MOOMOO_FAIL_UNTIL, _MOOMOO_LAST_ERR
    enabled, host, port, _, _ = _moomoo_cfg()
    if not enabled or not _HAS_MOOMOO_SDK:
        return None
    now = time.time()
    if now < _MOOMOO_FAIL_UNTIL:
        return None
    if _MOOMOO_CTX is not None:
        return _MOOMOO_CTX
    if not _tcp_reachable(host, port, timeout=1.0):
        _MOOMOO_LAST_ERR = f"OpenD unreachable at {host}:{port}"
        _MOOMOO_FAIL_UNTIL = now + 45.0
        return None
    try:
        _MOOMOO_CTX = ft.OpenQuoteContext(host=host, port=port)
        _MOOMOO_LAST_ERR = None
        return _MOOMOO_CTX
    except Exception as e:
        _MOOMOO_LAST_ERR = str(e)
        _MOOMOO_FAIL_UNTIL = now + 60.0
        _close_moomoo_ctx()
        return None


def get_provider_status():
    enabled, host, port, extended, lv3 = _moomoo_cfg()
    cli_ready, cli_bin, tok_path = _moomoo_cli_ready()
    opend_ok = bool(enabled and _HAS_MOOMOO_SDK and _tcp_reachable(host, port, timeout=0.6))

    if cli_ready and time.time() >= _CLI_FAIL_UNTIL:
        active = "MOOMOO_OPEND"  # Keep compatible constant name for frontend badges
        mode = "MOOMOO_CLI_OAUTH"
        label = "⚡ Moomoo CLI LV3 实时(OAuth免OpenD · 含盘前/盘后/24h夜盘)"
    elif opend_ok:
        active = "MOOMOO_OPEND"
        mode = "MOOMOO_OPEND_TCP"
        label = "⚡ Moomoo OpenD LV3 毫秒实时(含盘前/盘后/24h夜盘)" if lv3 else "⚡ Moomoo OpenD 毫秒实时"
    else:
        active = "YAHOO"
        mode = "YAHOO_FALLBACK" if enabled else "YAHOO"
        label = "🌐 Yahoo Finance 免费准实时(0–15s)"

    return {
        "active_provider": active,
        "provider_mode": mode,
        "active_label": label,
        "moomoo_enabled": enabled,
        "moomoo_cli_installed": bool(cli_bin),
        "moomoo_cli_authenticated": bool(cli_ready),
        "moomoo_token_file": tok_path,
        "moomoo_sdk_installed": _HAS_MOOMOO_SDK,
        "moomoo_reachable": bool(cli_ready or opend_ok),
        "moomoo_host": host,
        "moomoo_port": port,
        "moomoo_extended": extended,
        "moomoo_lv3": lv3,
        "fallback_active": bool(enabled and active != "MOOMOO_OPEND"),
        "last_error": _CLI_LAST_ERR or _MOOMOO_LAST_ERR,
    }


def _to_moomoo_code(symbol):
    s = str(symbol or "").strip().upper()
    if s.startswith("US."):
        return s
    s = s.replace("-", ".")
    return f"US.{s}"


def _parse_moomoo_time_key(tk):
    """Parse Moomoo US time_key ('YYYY-MM-DD HH:MM:SS', 'YYYY-MM-DD', 'YYYYMMDD', or unix ts) in America/New_York."""
    if isinstance(tk, (int, float)):
        ts = float(tk)
        if ts > 1e12:
            ts /= 1000.0
        if 19700101 <= ts <= 21001231 and ts == int(ts):
            return datetime.datetime.strptime(str(int(ts)), "%Y%m%d").replace(hour=16, minute=0, tzinfo=ET)
        return datetime.datetime.fromtimestamp(ts, tz=ET)
    s = str(tk or "").strip()
    if s.isdigit():
        if len(s) == 8:
            return datetime.datetime.strptime(s, "%Y%m%d").replace(hour=16, minute=0, tzinfo=ET)
        ts = float(s)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.datetime.fromtimestamp(ts, tz=ET)
    if len(s) == 10:
        return datetime.datetime.strptime(s, "%Y-%m-%d").replace(hour=16, minute=0, tzinfo=ET)
    return datetime.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)


def _current_us_session_tag():
    now_et = datetime.datetime.now(tz=ET)
    wd = now_et.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    t = now_et.time()
    # US 24h Overnight (Blue Ocean ATS) runs Sun 20:00 ET through Fri 04:00 ET
    if wd == 5:
        return "CLOSED", "休市"
    if wd == 6:
        if t >= datetime.time(20, 0):
            return "OVERNIGHT", "夜盘"
        return "CLOSED", "休市"
    if wd == 4 and t >= datetime.time(20, 0):
        return "CLOSED", "休市"
    if datetime.time(9, 30) <= t < datetime.time(16, 0):
        return "RTH", "盘中"
    if datetime.time(4, 0) <= t < datetime.time(9, 30):
        return "PRE", "盘前"
    if datetime.time(16, 0) <= t < datetime.time(20, 0):
        return "POST", "盘后"
    return "OVERNIGHT", "夜盘"


def _safe_float(val):
    try:
        if val is None or val == "" or val != val:
            return None
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _extract_list(obj, keys):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, list):
                return v
        data = obj.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in keys:
                v = data.get(k)
                if isinstance(v, list):
                    return v
    return []


# ================= 1. Moomoo Official CLI (OAuth 2.1, No OpenD) =================
def _fetch_moomoo_cli_bars(symbol, range_str="5d", interval="5m", include_prepost=False):
    if symbol in _YAHOO_ONLY_SYMBOLS or symbol.startswith("^"):
        return None
    ready, _, _ = _moomoo_cli_ready()
    if not ready:
        return None

    ktype_map = {
        "1m": "1",
        "5m": "6",
        "15m": "7",
        "30m": "8",
        "60m": "9",
        "1h": "9",
        "1d": "2",
        "1wk": "3",
    }
    ktype = ktype_map.get(interval)
    if not ktype:
        return None

    _, _, _, extended_env, _ = _moomoo_cfg()
    ext_flag = "2" if (include_prepost and extended_env and interval in ("1m", "5m", "15m", "30m", "60m", "1h")) else "0"
    num_bars = "370" if interval in ("5m", "60m", "1h", "1d") else "200"
    code = _to_moomoo_code(symbol)

    raw = _run_moomoo_cli(["kline", code, "--ktype", ktype, "--num", num_bars, "--autype", "1", "--extended-time", ext_flag])
    rows = _extract_list(raw, ("kline_list", "klines", "list", "items", "bars", "candles"))
    if not rows:
        return None

    bars = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        tk = r.get("time_key") or r.get("timestamp") or r.get("time") or r.get("date")
        o = _safe_float(r.get("open_price") if r.get("open_price") is not None else r.get("open"))
        h = _safe_float(r.get("high_price") if r.get("high_price") is not None else r.get("high"))
        l = _safe_float(r.get("low_price") if r.get("low_price") is not None else r.get("low"))
        c = _safe_float(r.get("close_price") if r.get("close_price") is not None else r.get("close"))
        if tk is None or o is None or h is None or l is None or c is None:
            continue
        try:
            dt_et = _parse_moomoo_time_key(tk)
        except Exception:
            continue
        hm = dt_et.strftime("%H:%M")
        if (not include_prepost) and interval in ("1m", "5m", "15m", "30m", "60m", "1h"):
            if hm < "09:30" or hm >= "16:00":
                continue
        bars.append({
            "t": int(dt_et.timestamp()),
            "date": dt_et.strftime("%Y-%m-%d"),
            "hm": hm,
            "o": o,
            "h": h,
            "l": l,
            "c": c,
            "v": int(float(r.get("volume") or 0)),
        })

    if not bars:
        return None
    bars.sort(key=lambda x: x["t"])
    meta = {"source": "MOOMOO_OPEND", "regularMarketPrice": bars[-1]["c"]}
    return {"symbol": symbol, "bars": bars, "meta": meta, "source": "MOOMOO_OPEND", "error": None}


def _fetch_moomoo_cli_quotes_batch(symbols):
    ready, _, _ = _moomoo_cli_ready()
    if not ready:
        return {}
    eq_syms = [s for s in symbols if s and s not in _YAHOO_ONLY_SYMBOLS and not s.startswith("^")][:50]
    if not eq_syms:
        return {}
    codes = [_to_moomoo_code(s) for s in eq_syms]
    code_to_sym = {_to_moomoo_code(s): s for s in eq_syms}
    _, _, _, extended_env, _ = _moomoo_cfg()

    raw = _run_moomoo_cli(["quote"] + codes, timeout=12)
    rows = _extract_list(raw, ("quotes", "quote_list", "list", "items", "securities"))
    if not rows:
        return {}

    sess_code, sess_zh = _current_us_session_tag()
    now_myt_str = datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M:%S MYT")
    out = {}

    for r in rows:
        if not isinstance(r, dict):
            continue
        c = str(r.get("code") or r.get("symbol") or "").upper()
        sym = code_to_sym.get(c) or code_to_sym.get(f"US.{c}")
        if not sym:
            continue
        prev_c = _safe_float(r.get("prev_close_price") or r.get("prev_close"))
        last_p = _safe_float(r.get("last_price") or r.get("price") or r.get("cur_price"))

        def _sub_px(obj):
            if isinstance(obj, dict):
                return _safe_float(obj.get("price") or obj.get("last_price") or obj.get("cur_price"))
            return _safe_float(obj)

        pre_obj = r.get("pre_market") if isinstance(r.get("pre_market"), dict) else {}
        after_obj = r.get("after_market") if isinstance(r.get("after_market"), dict) else {}
        night_obj = r.get("overnight") if isinstance(r.get("overnight"), dict) else {}

        pre_p = _sub_px(pre_obj or r.get("pre_price"))
        after_p = _sub_px(after_obj or r.get("after_price"))
        night_p = _sub_px(night_obj or r.get("overnight_price"))

        def _safe_signed(val):
            try:
                if val is None or val == "" or val != val:
                    return None
                return float(val)
            except (TypeError, ValueError):
                return None

        px = last_p
        eff_sess, eff_zh = sess_code, sess_zh
        active_obj = None
        if extended_env:
            if sess_code == "PRE" and pre_p:
                px, active_obj = pre_p, pre_obj
            elif sess_code == "POST" and after_p:
                px, active_obj = after_p, after_obj
            elif sess_code == "OVERNIGHT" and night_p:
                px, active_obj = night_p, night_obj
            elif sess_code == "CLOSED":
                if night_p:
                    px, eff_sess, eff_zh, active_obj = night_p, "OVERNIGHT", "夜盘", night_obj
                elif after_p:
                    px, eff_sess, eff_zh, active_obj = after_p, "POST", "盘后", after_obj
        if not px:
            continue

        # For extended/overnight sessions, prefer official change_rate or compute vs last RTH close
        chg_pct = None
        if active_obj:
            cr = _safe_signed(active_obj.get("change_rate"))
            if cr is not None and cr != 0:
                chg_pct = round(cr, 2)
        if chg_pct is None:
            ref_base = last_p if (eff_sess in ("OVERNIGHT", "POST") and last_p and last_p > 0 and px != last_p) else prev_c
            chg_pct = round(((px - ref_base) / ref_base) * 100.0, 2) if (ref_base and ref_base > 0) else 0.0

        sess_vol = int(float(active_obj.get("volume") or 0)) if (active_obj and active_obj.get("volume") is not None) else (
            int(float(r.get("volume") or 0)) if r.get("volume") is not None else None
        )
        comp_name = str(r.get("name") or r.get("stock_name") or r.get("security_name") or "").strip()
        out[sym] = {
            "symbol": sym,
            "name": comp_name or None,
            "price": round(px, 2),
            "regular_price": round(last_p, 2) if last_p else None,
            "prev_close": round(prev_c, 2) if prev_c else None,
            "chg_pct": chg_pct,
            "session": eff_sess,
            "session_zh": eff_zh,
            "session_high": round(_safe_float(active_obj.get("high_price")), 2) if (active_obj and _safe_float(active_obj.get("high_price"))) else None,
            "session_low": round(_safe_float(active_obj.get("low_price")), 2) if (active_obj and _safe_float(active_obj.get("low_price"))) else None,
            "overnight_price": round(night_p, 2) if night_p else None,
            "pre_price": round(pre_p, 2) if pre_p else None,
            "after_price": round(after_p, 2) if after_p else None,
            "volume": sess_vol,
            "source": "MOOMOO_LV3",
            "updated_at_myt": now_myt_str,
        }
    return out


def _fetch_moomoo_cli_orderbook(symbol):
    ready, _, _ = _moomoo_cli_ready()
    if not ready or symbol in _YAHOO_ONLY_SYMBOLS or symbol.startswith("^"):
        return None
    raw = _run_moomoo_cli(["order-book", _to_moomoo_code(symbol), "--num", "10"], timeout=10, trip_breaker=False)
    if raw is None:
        return None
    # Unwrap list or nested data / order_book containers
    data = raw[0] if (isinstance(raw, list) and raw and isinstance(raw[0], dict)) else raw
    if not isinstance(data, dict):
        return None
    for nest_k in ("data", "order_book", "orderbook", "depth"):
        sub = data.get(nest_k)
        if isinstance(sub, dict):
            data = sub
        elif isinstance(sub, list) and sub and isinstance(sub[0], dict):
            data = sub[0]

    bids_raw = (
        data.get("bid")
        or data.get("bids")
        or data.get("Bid")
        or data.get("bid_list")
        or data.get("order_book_bid_list")
        or data.get("buy")
        or []
    )
    asks_raw = (
        data.get("ask")
        or data.get("asks")
        or data.get("Ask")
        or data.get("ask_list")
        or data.get("order_book_ask_list")
        or data.get("sell")
        or []
    )

    def _norm_levels(arr):
        out = []
        for x in arr:
            if isinstance(x, dict):
                p = _safe_float(x.get("price") or x.get("px"))
                v = int(float(x.get("volume") or x.get("vol") or x.get("size") or x.get("qty") or x.get("quantity") or x.get("order_volume") or 0))
                if p and v > 0:
                    out.append((p, v))
            elif isinstance(x, (list, tuple)) and len(x) >= 2:
                p = _safe_float(x[0])
                v = int(float(x[1] or 0))
                if p and v > 0:
                    out.append((p, v))
        return out

    bids = _norm_levels(bids_raw)
    asks = _norm_levels(asks_raw)
    if not bids and not asks:
        return None
    bid_vol = sum(v for _, v in bids)
    ask_vol = sum(v for _, v in asks)
    ratio = round(bid_vol / ask_vol, 2) if ask_vol > 0 else (9.99 if bid_vol > 0 else 1.0)
    bid_wall = max(bids, key=lambda x: x[1]) if bids else None
    ask_wall = max(asks, key=lambda x: x[1]) if asks else None
    if ratio >= 1.5:
        bias_zh = f"🟢 买盘托单占优 ({ratio:.2f}x)"
    elif ratio <= 0.67:
        bias_zh = f"🔴 卖盘压单沉重 ({ratio:.2f}x)"
    else:
        bias_zh = f"⚖️ 盘口多空均衡 ({ratio:.2f}x)"
    return {
        "source": "MOOMOO_LV3",
        "levels": max(len(bids), len(asks)),
        "best_bid": round(bids[0][0], 4) if bids else None,
        "best_ask": round(asks[0][0], 4) if asks else None,
        "bid_vol": bid_vol,
        "ask_vol": ask_vol,
        "imbalance_ratio": ratio,
        "bias_zh": bias_zh,
        "bid_wall": {"price": round(bid_wall[0], 2), "vol": bid_wall[1]} if bid_wall else None,
        "ask_wall": {"price": round(ask_wall[0], 2), "vol": ask_wall[1]} if ask_wall else None,
    }


# ================= 2. Legacy Moomoo OpenD TCP SDK =================
def _fetch_moomoo_bars(symbol, range_str="5d", interval="5m", include_prepost=False):
    global _MOOMOO_FAIL_UNTIL, _MOOMOO_LAST_ERR
    enabled, _, _, extended_env, _ = _moomoo_cfg()
    if not enabled or not _HAS_MOOMOO_SDK or symbol in _YAHOO_ONLY_SYMBOLS or symbol.startswith("^"):
        return None

    ktype_map = {
        "5m": getattr(ft.KLType, "K_5M", None),
        "15m": getattr(ft.KLType, "K_15M", None),
        "30m": getattr(ft.KLType, "K_30M", None),
        "60m": getattr(ft.KLType, "K_60M", None),
        "1h": getattr(ft.KLType, "K_60M", None),
        "1d": getattr(ft.KLType, "K_DAY", None),
        "1wk": getattr(ft.KLType, "K_WEEK", None),
    }
    ktype = ktype_map.get(interval)
    if ktype is None:
        return None

    code = _to_moomoo_code(symbol)
    days = _RANGE_DAYS.get(range_str, 10)
    now_et = datetime.datetime.now(tz=ET)
    start_str = (now_et - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    end_str = (now_et + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    use_ext = bool(include_prepost and extended_env and interval in ("5m", "15m", "30m", "60m", "1h"))

    with _MOOMOO_LOCK:
        ctx = _get_moomoo_ctx()
        if ctx is None:
            return None
        try:
            kwargs = {
                "start": start_str,
                "end": end_str,
                "ktype": ktype,
                "autype": ft.AuType.QFQ,
                "max_count": 1000,
            }
            try:
                ret, df, _ = ctx.request_history_kline(code, extended_time=use_ext, **kwargs)
            except TypeError:
                ret, df, _ = ctx.request_history_kline(code, **kwargs)

            if ret != ft.RET_OK or df is None or len(df) == 0:
                _MOOMOO_LAST_ERR = f"Moomoo kline {code} {interval}: {df}"
                return None

            bars = []
            for row in df.itertuples(index=False):
                dt_et = _parse_moomoo_time_key(getattr(row, "time_key"))
                hm = dt_et.strftime("%H:%M")
                if (not include_prepost) and interval in ("5m", "15m", "30m", "60m", "1h"):
                    if hm < "09:30" or hm >= "16:00":
                        continue
                bars.append({
                    "t": int(dt_et.timestamp()),
                    "date": dt_et.strftime("%Y-%m-%d"),
                    "hm": hm,
                    "o": float(getattr(row, "open")),
                    "h": float(getattr(row, "high")),
                    "l": float(getattr(row, "low")),
                    "c": float(getattr(row, "close")),
                    "v": int(getattr(row, "volume") or 0),
                })

            if not bars:
                return None

            meta = {"source": "MOOMOO_OPEND", "regularMarketPrice": bars[-1]["c"]}
            try:
                sret, sdf = ctx.get_market_snapshot([code])
                if sret == ft.RET_OK and sdf is not None and len(sdf) > 0:
                    srow = sdf.iloc[0]
                    pc = _safe_float(srow.get("prev_close_price") if hasattr(srow, "get") else None)
                    lp = _safe_float(srow.get("last_price") if hasattr(srow, "get") else None)
                    if pc:
                        meta["previousClose"] = pc
                    if lp:
                        meta["regularMarketPrice"] = lp
            except Exception:
                pass

            return {"symbol": symbol, "bars": bars, "meta": meta, "source": "MOOMOO_OPEND", "error": None}
        except Exception as e:
            _MOOMOO_LAST_ERR = str(e)
            _MOOMOO_FAIL_UNTIL = time.time() + 45.0
            _close_moomoo_ctx()
            return None


def fetch_orderbook_lv3(symbol, levels=20):
    """Fetch real-time Moomoo LV3 Orderbook depth (CLI OAuth first, OpenD SDK second)."""
    ob_cli = _fetch_moomoo_cli_orderbook(symbol)
    if ob_cli:
        return ob_cli

    enabled, _, _, _, lv3 = _moomoo_cfg()
    if not enabled or not lv3 or not _HAS_MOOMOO_SDK or symbol in _YAHOO_ONLY_SYMBOLS or symbol.startswith("^"):
        return None
    code = _to_moomoo_code(symbol)
    with _MOOMOO_LOCK:
        ctx = _get_moomoo_ctx()
        if ctx is None:
            return None
        try:
            if code not in _MOOMOO_SUB_OB:
                if len(_MOOMOO_SUB_OB) >= 15:
                    oldest = next(iter(_MOOMOO_SUB_OB))
                    try:
                        ctx.unsubscribe([oldest], [ft.SubType.ORDER_BOOK])
                    except Exception:
                        pass
                    _MOOMOO_SUB_OB.discard(oldest)
                sret, _ = ctx.subscribe([code], [ft.SubType.ORDER_BOOK], subscribe_push=False)
                if sret == ft.RET_OK:
                    _MOOMOO_SUB_OB.add(code)

            ret, ob = ctx.get_order_book(code, num=levels)
            if ret != ft.RET_OK or not isinstance(ob, dict):
                return None

            bids = ob.get("Bid") or []
            asks = ob.get("Ask") or []
            if not bids and not asks:
                return None

            bid_vol = sum(int(x[1]) for x in bids if len(x) >= 2)
            ask_vol = sum(int(x[1]) for x in asks if len(x) >= 2)
            ratio = round(bid_vol / ask_vol, 2) if ask_vol > 0 else (9.99 if bid_vol > 0 else 1.0)
            best_bid = float(bids[0][0]) if bids else None
            best_ask = float(asks[0][0]) if asks else None
            bid_wall = max(bids, key=lambda x: int(x[1])) if bids else None
            ask_wall = max(asks, key=lambda x: int(x[1])) if asks else None

            if ratio >= 1.5:
                bias_zh = f"🟢 买盘托单占优 ({ratio:.2f}x)"
            elif ratio <= 0.67:
                bias_zh = f"🔴 卖盘压单沉重 ({ratio:.2f}x)"
            else:
                bias_zh = f"⚖️ 盘口多空均衡 ({ratio:.2f}x)"

            return {
                "source": "MOOMOO_LV3",
                "levels": max(len(bids), len(asks)),
                "best_bid": round(best_bid, 4) if best_bid else None,
                "best_ask": round(best_ask, 4) if best_ask else None,
                "bid_vol": bid_vol,
                "ask_vol": ask_vol,
                "imbalance_ratio": ratio,
                "bias_zh": bias_zh,
                "bid_wall": {"price": round(float(bid_wall[0]), 2), "vol": int(bid_wall[1])} if bid_wall else None,
                "ask_wall": {"price": round(float(ask_wall[0]), 2), "vol": int(ask_wall[1])} if ask_wall else None,
            }
        except Exception:
            return None


def _fetch_moomoo_quotes_batch(symbols):
    global _MOOMOO_FAIL_UNTIL, _MOOMOO_LAST_ERR
    enabled, _, _, extended_env, lv3 = _moomoo_cfg()
    if not enabled or not _HAS_MOOMOO_SDK:
        return {}
    eq_syms = [s for s in symbols if s and s not in _YAHOO_ONLY_SYMBOLS and not s.startswith("^")]
    if not eq_syms:
        return {}
    codes = [_to_moomoo_code(s) for s in eq_syms[:100]]
    code_to_sym = {_to_moomoo_code(s): s for s in eq_syms[:100]}
    sess_code, sess_zh = _current_us_session_tag()
    now_myt_str = datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M:%S MYT")
    out = {}

    with _MOOMOO_LOCK:
        ctx = _get_moomoo_ctx()
        if ctx is None:
            return {}
        try:
            ret, df = ctx.get_market_snapshot(codes)
            if ret != ft.RET_OK or df is None or len(df) == 0:
                _MOOMOO_LAST_ERR = f"Moomoo snapshot failed: {df}"
                return {}
            cols = set(df.columns)
            for idx in range(len(df)):
                row = df.iloc[idx]
                c = str(row["code"])
                sym = code_to_sym.get(c)
                if not sym:
                    continue
                prev_c = _safe_float(row["prev_close_price"]) if "prev_close_price" in cols else None
                last_p = _safe_float(row["last_price"]) if "last_price" in cols else None
                pre_p = _safe_float(row["pre_price"]) if "pre_price" in cols else None
                after_p = _safe_float(row["after_price"]) if "after_price" in cols else None
                night_p = _safe_float(row["overnight_price"]) if "overnight_price" in cols else None
                px = last_p
                eff_sess, eff_zh = sess_code, sess_zh
                if extended_env:
                    if sess_code == "PRE" and pre_p:
                        px = pre_p
                    elif sess_code == "POST" and after_p:
                        px = after_p
                    elif sess_code == "OVERNIGHT" and night_p:
                        px = night_p
                    elif sess_code == "CLOSED":
                        if night_p:
                            px, eff_sess, eff_zh = night_p, "OVERNIGHT", "夜盘"
                        elif after_p:
                            px, eff_sess, eff_zh = after_p, "POST", "盘后"
                if not px:
                    continue
                chg_pct = round(((px - prev_c) / prev_c) * 100.0, 2) if (prev_c and prev_c > 0) else 0.0
                out[sym] = {
                    "symbol": sym,
                    "price": round(px, 2),
                    "prev_close": round(prev_c, 2) if prev_c else None,
                    "chg_pct": chg_pct,
                    "session": eff_sess,
                    "session_zh": eff_zh,
                    "source": "MOOMOO_LV3" if lv3 else "MOOMOO_OPEND",
                    "updated_at_myt": now_myt_str,
                }
            return out
        except Exception as e:
            _MOOMOO_LAST_ERR = str(e)
            _MOOMOO_FAIL_UNTIL = time.time() + 45.0
            _close_moomoo_ctx()
            return {}


# ================= 3. Yahoo Finance v8 Zero-Dependency Fallback =================
def _fetch_yahoo_single_quote(symbol):
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range=1d&interval=1m&includePrePost=true"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        res_list = raw.get("chart", {}).get("result") or []
        if not res_list:
            return None
        res = res_list[0]
        meta = res.get("meta", {})
        ts = res.get("timestamp") or []
        closes = ((res.get("indicators", {}).get("quote") or [{}])[0]).get("close") or []
        prev_c = _safe_float(meta.get("chartPreviousClose")) or _safe_float(meta.get("previousClose"))
        reg_p = _safe_float(meta.get("regularMarketPrice"))

        latest_bar_p = None
        latest_bar_ts = None
        for i in range(len(closes) - 1, -1, -1):
            v = _safe_float(closes[i])
            if v is not None:
                latest_bar_p = v
                latest_bar_ts = ts[i] if i < len(ts) else None
                break

        sess_code, sess_zh = _current_us_session_tag()
        if latest_bar_ts:
            hm = datetime.datetime.fromtimestamp(latest_bar_ts, tz=ET).strftime("%H:%M")
            if hm < "09:30":
                bar_sess, bar_zh = "PRE", "盘前"
            elif hm < "16:00":
                bar_sess, bar_zh = "RTH", "盘中"
            else:
                bar_sess, bar_zh = "POST", "盘后"
        else:
            bar_sess, bar_zh = sess_code, sess_zh

        if symbol.startswith("^"):
            px = reg_p or latest_bar_p
            eff_sess, eff_zh = "RTH", "盘中"
        else:
            px = latest_bar_p or reg_p
            eff_sess, eff_zh = bar_sess, bar_zh
        if not px:
            return None

        chg_pct = round(((px - prev_c) / prev_c) * 100.0, 2) if (prev_c and prev_c > 0) else 0.0
        return {
            "symbol": symbol,
            "price": round(px, 2),
            "prev_close": round(prev_c, 2) if prev_c else None,
            "chg_pct": chg_pct,
            "session": eff_sess,
            "session_zh": eff_zh,
            "source": "YAHOO",
            "updated_at_myt": datetime.datetime.now(tz=MYT).strftime("%m-%d %H:%M:%S MYT"),
        }
    except Exception:
        return None


def fetch_realtime_quotes_batch(symbols, max_workers=10):
    clean = []
    for s in symbols:
        cs = str(s or "").strip().upper()
        if cs and cs not in clean:
            clean.append(cs)
    clean = clean[:80]
    if not clean:
        return {}

    quotes = _fetch_moomoo_cli_quotes_batch(clean)
    missing = [s for s in clean if s not in quotes]
    if missing:
        opend_q = _fetch_moomoo_quotes_batch(missing)
        quotes.update(opend_q)
        missing = [s for s in clean if s not in quotes]
    if missing:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(missing))) as ex:
            futs = {ex.submit(_fetch_yahoo_single_quote, sym): sym for sym in missing}
            for fut in concurrent.futures.as_completed(futs):
                sym = futs[fut]
                try:
                    q = fut.result()
                    if q:
                        quotes[sym] = q
                except Exception:
                    pass
    return quotes


def fetch_live_quotes(symbols, max_workers=10):
    """Standardized live quotes wrapper returning {'quotes': {sym: {...}}, 'source': 'MOOMOO_LV3'|'YAHOO'}."""
    quotes = fetch_realtime_quotes_batch(symbols, max_workers=max_workers)
    src = "MOOMOO_LV3" if any(q.get("source") == "MOOMOO_LV3" for q in quotes.values()) else "YAHOO"
    return {"quotes": quotes, "source": src}


def fetch_yahoo_kline_bars(symbol, range_str="5d", interval="5m", include_prepost=False):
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
                return {"symbol": symbol, "bars": [], "meta": {}, "source": "YAHOO", "error": "empty result"}
            res = res_list[0]
            meta = res.get("meta", {})
            meta["source"] = "YAHOO"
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
            return {"symbol": symbol, "bars": bars, "meta": meta, "source": "YAHOO", "error": None}
        except Exception as e:
            if attempt == 0:
                time.sleep(0.35)
                continue
            return {"symbol": symbol, "bars": [], "meta": {}, "source": "YAHOO", "error": str(e)}


def fetch_kline_bars(symbol, range_str="5d", interval="5m", include_prepost=False):
    """Unified fetcher: Moomoo CLI (OAuth) -> Moomoo OpenD -> Yahoo Finance."""
    res = _fetch_moomoo_cli_bars(symbol, range_str=range_str, interval=interval, include_prepost=include_prepost)
    if res and res.get("bars"):
        return res
    res = _fetch_moomoo_bars(symbol, range_str=range_str, interval=interval, include_prepost=include_prepost)
    if res and res.get("bars"):
        return res
    return fetch_yahoo_kline_bars(symbol, range_str=range_str, interval=interval, include_prepost=include_prepost)


if __name__ == "__main__":
    print("Provider Status:", json.dumps(get_provider_status(), ensure_ascii=False, indent=2))
    qs = fetch_realtime_quotes_batch(["SPY", "QQQ", "^VIX", "NVDA", "TSLA", "LLY"])
    print("Batch Quotes:", json.dumps(qs, ensure_ascii=False, indent=2))
