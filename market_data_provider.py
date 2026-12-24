#!/usr/bin/env python3
"""
Unified Real-Time US Stock Market Data Provider
Priority:
  1. Moomoo OpenD (millisecond real-time LV1/LV2 + Pre/RTH/Post + 24h Overnight)
     Enabled when MOOMOO_ENABLED=1, `moomoo-api` is installed, and OpenD TCP port is reachable.
  2. Yahoo Finance v8 Chart API (zero-dependency pure Python stdlib fallback)

Designed to never break CI / GitHub Actions (zero third-party dependency required)
and to auto-recover via circuit breaker if OpenD restarts on a 24/7 VPS.
"""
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
    return enabled, host, port, extended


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


def _get_moomoo_ctx():
    global _MOOMOO_CTX, _MOOMOO_FAIL_UNTIL, _MOOMOO_LAST_ERR
    enabled, host, port, _ = _moomoo_cfg()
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
    enabled, host, port, extended = _moomoo_cfg()
    reachable = bool(enabled and _HAS_MOOMOO_SDK and _tcp_reachable(host, port, timeout=0.6))
    active = "MOOMOO_OPEND" if (enabled and _HAS_MOOMOO_SDK and reachable) else "YAHOO"
    return {
        "active_provider": active,
        "active_label": "⚡ Moomoo OpenD 毫秒实时(含盘前/盘后/夜盘)" if active == "MOOMOO_OPEND" else "🌐 Yahoo Finance 免费准实时(0–15s)",
        "moomoo_enabled": enabled,
        "moomoo_sdk_installed": _HAS_MOOMOO_SDK,
        "moomoo_reachable": reachable,
        "moomoo_host": host,
        "moomoo_port": port,
        "moomoo_extended": extended,
        "fallback_active": bool(enabled and active != "MOOMOO_OPEND"),
        "last_error": _MOOMOO_LAST_ERR,
    }


def _to_moomoo_code(symbol):
    s = str(symbol or "").strip().upper()
    if s.startswith("US."):
        return s
    # Moomoo US format: US.BRK.B / US.TSLA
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


def _fetch_moomoo_bars(symbol, range_str="5d", interval="5m", include_prepost=False):
    global _MOOMOO_FAIL_UNTIL, _MOOMOO_LAST_ERR
    enabled, _, _, extended_env = _moomoo_cfg()
    if not enabled or not _HAS_MOOMOO_SDK:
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
            # Moomoo OpenD >= 7.x supports extended_time for US Pre/Post/Overnight K-lines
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

            # Fetch snapshot for accurate prev_close & real-time last_price (including overnight/pre/post)
            meta = {"source": "MOOMOO_OPEND", "regularMarketPrice": bars[-1]["c"]}
            try:
                sret, sdf = ctx.get_market_snapshot([code])
                if sret == ft.RET_OK and sdf is not None and len(sdf) > 0:
                    srow = sdf.iloc[0]
                    if "prev_close_price" in sdf.columns and srow["prev_close_price"]:
                        meta["previousClose"] = float(srow["prev_close_price"])
                    if "last_price" in sdf.columns and srow["last_price"]:
                        meta["regularMarketPrice"] = float(srow["last_price"])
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
    sample = fetch_kline_bars("NVDA", range_str="5d", interval="5m", include_prepost=True)
    print(
        f"NVDA 5m ({sample['source']}): {len(sample['bars'])} bars | "
        f"last={sample['bars'][-1] if sample['bars'] else None}"
    )
