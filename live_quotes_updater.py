#!/usr/bin/env python3
"""
Fast Real-Time Price Pulse Updater (Zero-Dependency)
Fetches live Pre/RTH/Post/Overnight prices for market benchmarks (SPY/QQQ/^VIX/^TNX)
and all active Golden Radar picks + ORB/MTF symbols in ~2 seconds, writing
`live_quotes.json` & `docs/live_quotes.json` so the web dashboard always shows fresh prices.
"""
import datetime
import json
import os
from zoneinfo import ZoneInfo

import market_data_provider

MYT = ZoneInfo("Asia/Kuala_Lumpur")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def collect_active_symbols():
    syms = ["SPY", "QQQ", "^VIX", "^TNX"]
    scan_path = os.path.join(BASE_DIR, "live_scan_min.json")
    if os.path.exists(scan_path):
        try:
            d = json.load(open(scan_path, encoding="utf-8"))
            for key in ("elite_picks", "longs", "shorts"):
                for item in d.get(key) or []:
                    s = (item.get("symbol") or "").strip().upper()
                    if s and s not in syms:
                        syms.append(s)
            for item in ((d.get("intraday_orb") or {}).get("items") or []):
                s = (item.get("symbol") or "").strip().upper()
                if s and s not in syms:
                    syms.append(s)
            mtf = d.get("mtf_trends")
            if isinstance(mtf, dict):
                for s in mtf.keys():
                    cs = str(s).strip().upper()
                    if cs and cs not in syms:
                        syms.append(cs)
            elif isinstance(mtf, list):
                for item in mtf:
                    s = (item.get("symbol") or "").strip().upper()
                    if s and s not in syms:
                        syms.append(s)
        except Exception:
            pass
    return syms[:60]


def update_live_quotes():
    syms = collect_active_symbols()
    quotes = market_data_provider.fetch_realtime_quotes_batch(syms)
    prov = market_data_provider.get_provider_status()
    now_myt = datetime.datetime.now(tz=MYT)
    payload = {
        "updated_at_myt": now_myt.strftime("%Y-%m-%d %H:%M:%S MYT"),
        "updated_at_utc": datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "provider": prov.get("active_provider", "YAHOO"),
        "provider_label": prov.get("active_label", "Yahoo Finance"),
        "count": len(quotes),
        "quotes": quotes,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    os.makedirs(os.path.join(BASE_DIR, "docs"), exist_ok=True)
    for target in (
        os.path.join(BASE_DIR, "live_quotes.json"),
        os.path.join(BASE_DIR, "docs", "live_quotes.json"),
    ):
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(raw)
        os.replace(tmp, target)
    print(f"[LiveQuotes] Updated {len(quotes)}/{len(syms)} symbols ({payload['provider']}) at {payload['updated_at_myt']}")
    return payload


if __name__ == "__main__":
    update_live_quotes()
