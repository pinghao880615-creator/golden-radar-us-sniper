#!/usr/bin/env python3
"""
Unified Real-Time US Stock Market Data Provider (Moomoo OpenD LV3 + Yahoo Finance Fallback)
Priority:
  1. Moomoo OpenD LV3 (millisecond real-time quotes + Pre/RTH/Post + 24h US Overnight + LV2/LV3 Orderbook Walls)
     Enabled when MOOMOO_ENABLED=1, `moomoo-api` is installed, and OpenD TCP port is reachable.
  2. Yahoo Finance v8 Chart API (zero-dependency pure Python stdlib fallback)

Designed to never break CI / GitHub Actions (zero third-party dependency required)
and to auto-recover via circuit breaker if OpenD restarts on a 24/7 VPS.
"""
import concurrent.futures
import datetime
import json
import os
import socket
import threading
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")

try:
    import moomoo as ft  # official `moomoo-api` package (optional on VPS)
    _HAS_MOOMOO_SDK = True
except Exception:
    ft = None
    _HAS_MOOMOO_SDK = False

_MOOMOO_LOCK = threading.Lock()
_MOOMOO_CTX = None
_MOOMOO_FAIL_UNTIL = 0.0
_MOOMOO_LAST_ERR = None
_MOOMOO_SUB_OB = set()  # Track subscribed orderbook symbols to stay well inside quota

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

# Indices/macro symbols that Yahoo handles natively instead of Moomoo US.<SYM>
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
    reachable = bool(enabled and _HAS_MOOMOO_SDK and _tcp_reachable(host, port, timeout=0.6))
    active = "MOOMOO_OPEND" if (enabled and _HAS_MOOMOO_SDK and reachable) else "YAHOO"
    label = (
        "⚡ Moomoo OpenD LV3 毫秒实时(含盘前/盘后/24h夜盘)"
        if (active == "MOOMOO_OPEND" and lv3)
        else (
            "⚡ Moomoo OpenD 毫秒实时(含盘前/盘后/夜盘)"
            if active == "MOOMOO_OPEND"
            else "🌐 Yahoo Finance 免费准实时(0–15s)"
        )
    )
    return {
        "active_provider": active,
        "active_label": label,
        "moomoo_enabled": enabled,
        "moomoo_sdk_installed": _HAS_MOOMOO_SDK,
        "moomoo_reachable": reachable,
        "moomoo_host": host,
        "moomoo_port": port,
        "moomoo_extended": extended,
        "moomoo_lv3": lv3,
        "fallback_active": bool(enabled and active != "MOOMOO_OPEND"),
        "last_error": _MOOMOO_LAST_ERR,
    }


def _to_moomoo_code(symbol):
    s = str(symbol or "").strip().upper()
    if s.startswith("US."):
        return s
    s = s.replace("-", ".")
    return f"US.{s}"


def _parse_moomoo_time_key(tk):
    """Parse Moomoo US time_key ('YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD') in America/New_York."""
    s = str(tk or "").strip()
    if len(s) == 10:
        dt = datetime.datetime.strptime(s, "%Y-%m-%d").replace(hour=16, minute=0, tzinfo=ET)
    else:
        dt = datetime.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
    return dt


def _current_us_session_tag():
    now_et = datetime.datetime.now(tz=ET)
    if now_et.weekday() >= 5:
        return "CLOSED", "休市"
    t = now_et.time()
    if datetime.time(9, 30) <= t < datetime.time(16, 0):
        return "RTH", "盘中"
    if datetime.time(4, 0) <= t < datetime.time(9, 30):
        return "PRE", "盘前"
    if datetime.time(16, 0) <= t < datetime.time(20, 0):
        return "POST", "盘后"
    return "OVERNIGHT", "夜盘"


def _safe_float(val):
    try:
        if val is None or val == "" or val != val:  # NaN check
            return None
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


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

            return {
                "symbol": symbol,
                "bars": bars,
                "meta": meta,
                "source": "MOOMOO_OPEND",
                "error": None,
            }
        except Exception as e:
            _MOOMOO_LAST_ERR = str(e)
            _MOOMOO_FAIL_UNTIL = time.time() + 45.0
            _close_moomoo_ctx()
            return None


def fetch_orderbook_lv3(symbol, levels=20):
    """
    Fetch real-time Moomoo LV2/LV3 Orderbook depth & bid/ask wall imbalance.
    Returns None gracefully when Moomoo OpenD / LV3 is unavailable.
    """
    enabled, _, _, _, lv3 = _moomoo_cfg()
    if not enabled or not lv3 or not _HAS_MOOMOO_SDK or symbol in _YAHOO_ONLY_SYMBOLS or symbol.startswith("^"):
        return None
    code = _to_moomoo_code(symbol)
    with _MOOMOO_LOCK:
        ctx = _get_moomoo_ctx()
        if ctx is None:
            return None
        try:
            # Keep subscribed orderbook set bounded (max 15 symbols) to protect quota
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

            bids = ob.get("Bid") or []  # list of (price, vol, order_count[, detail])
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
    """Single-shot batch snapshot for up to 100 US stocks on Moomoo OpenD LV3 (incl. Pre/Post/24h Overnight)."""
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

                # Pick freshest active price across 24h US sessions (RTH -> PRE -> POST -> OVERNIGHT)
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
                    "bid": round(_safe_float(row["bid_price"]), 2) if ("bid_price" in cols and _safe_float(row["bid_price"])) else None,
                    "ask": round(_safe_float(row["ask_price"]), 2) if ("ask_price" in cols and _safe_float(row["ask_price"])) else None,
                    "volume": int(row["volume"]) if ("volume" in cols and row["volume"] == row["volume"]) else None,
                    "source": "MOOMOO_LV3" if lv3 else "MOOMOO_OPEND",
                    "updated_at_myt": now_myt_str,
                }
            return out
        except Exception as e:
            _MOOMOO_LAST_ERR = str(e)
            _MOOMOO_FAIL_UNTIL = time.time() + 45.0
            _close_moomoo_ctx()
            return {}


def _fetch_yahoo_single_quote(symbol):
    """Fetch freshest real-time quote (incl. Pre/Post ETH 1m bar) from Yahoo Finance v8."""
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

        # Check latest non-null 1m bar (captures live Pre-market & After-hours ticks!)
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

        # For indices (^VIX/^TNX) prefer regularMarketPrice; for equities prefer latest ETH/RTH tick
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
    """
    Fetch real-time quotes for a list of US symbols:
      1. Batch snapshot via Moomoo OpenD LV3 (single round-trip, millisecond real-time + 24h overnight)
      2. Fill any remaining symbols (e.g., ^VIX, ^TNX, or fallback when OpenD off) via concurrent Yahoo Finance v8
    """
    clean = []
    for s in symbols:
        cs = str(s or "").strip().upper()
        if cs and cs not in clean:
            clean.append(cs)
    clean = clean[:80]
    if not clean:
        return {}

    quotes = _fetch_moomoo_quotes_batch(clean)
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
    """
    Unified fetcher: tries Moomoo OpenD real-time first when enabled & reachable,
    seamlessly falls back to Yahoo Finance v8 if disabled, unavailable, or empty.
    """
    res = _fetch_moomoo_bars(symbol, range_str=range_str, interval=interval, include_prepost=include_prepost)
    if res and res.get("bars"):
        return res
    return fetch_yahoo_kline_bars(symbol, range_str=range_str, interval=interval, include_prepost=include_prepost)


if __name__ == "__main__":
    print("Provider Status:", json.dumps(get_provider_status(), ensure_ascii=False, indent=2))
    qs = fetch_realtime_quotes_batch(["SPY", "QQQ", "^VIX", "NVDA", "TSLA", "LLY"])
    print("Batch Quotes:", json.dumps(qs, ensure_ascii=False, indent=2))
