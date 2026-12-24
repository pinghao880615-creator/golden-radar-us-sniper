#!/usr/bin/env python3
"""
黄金雷达 · TD九转 × 口径C+ 全自动每日更新本地 Web 服务
零第三方依赖 (纯 Python 3 标准库):
  - 提供交互网页界面 (GET /)
  - 提供实时真实行情 API (GET /api/data, GET /api/status, POST /api/refresh)
  - 内置每日定时调度器: 每个美股交易日 05:15 MYT (美股收盘后) 与 21:00 MYT (盘前) 自动抓取最新真实数据
"""
import datetime
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse

try:
    import orb_radar
except ImportError:
    orb_radar = None

try:
    import mtf_trend_engine
except ImportError:
    mtf_trend_engine = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "live_scan_min.json")
HTML_FILE = os.path.join(BASE_DIR, "index.html")
SCANNER_SCRIPT = os.path.join(BASE_DIR, "scanner.py")
PORT = int(os.environ.get("PORT", "8787"))

# Schedule in MYT (UTC+8): 05:15 (after US Close) & 21:00 (US Pre-market)
SCHEDULE_MYT = [(5, 15), (21, 0)]

scan_lock = threading.Lock()
scan_state = {
    "scanning": False,
    "last_error": None,
    "last_run_myt": None,
    "last_trigger": "startup",
}

orb_lock = threading.Lock()
orb_cache = {
    "data": None,
    "ts": 0.0,
}


def get_live_orb(force=False, include_golden_picks=False):
    if not orb_radar:
        return {"error": "orb_radar module not available"}
    with orb_lock:
        now_t = time.time()
        if not force and orb_cache["data"] is not None and (now_t - orb_cache["ts"] < 30):
            # Always refresh live clock/session label cheaply
            orb_cache["data"]["session"] = orb_radar.get_session_status()
            return orb_cache["data"]
        data = orb_radar.scan_orb_watchlist(include_golden_picks=include_golden_picks)
        orb_cache["data"] = data
        orb_cache["ts"] = time.time()
        return data


def now_myt():
    return datetime.datetime.now(tz=datetime.timezone.utc) + datetime.timedelta(hours=8)


def next_schedule_myt_str():
    now = now_myt()
    candidates = []
    for day_offset in range(0, 5):
        d = now + datetime.timedelta(days=day_offset)
        # Skip Saturday (5) & Sunday (6) in MYT? Note: Fri US close is Sat 05:15 MYT!
        for hh, mm in SCHEDULE_MYT:
            if d.weekday() == 6:  # Sunday MYT no US market
                continue
            if d.weekday() == 5 and hh == 21:  # Saturday night MYT no US market
                continue
            cand = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand > now:
                candidates.append(cand)
    if not candidates:
        return "下一美股交易日 05:15 MYT"
    nxt = min(candidates)
    return nxt.strftime("%Y-%m-%d %H:%M MYT")


def run_live_scan(trigger="manual"):
    if not scan_lock.acquire(blocking=False):
        return False
    try:
        scan_state["scanning"] = True
        scan_state["last_error"] = None
        scan_state["last_trigger"] = trigger
        print(f"[AutoUpdater] Starting live scan (trigger={trigger}) at {now_myt().strftime('%Y-%m-%d %H:%M:%S MYT')}...")
        proc = subprocess.run(
            [sys.executable, SCANNER_SCRIPT],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            timeout=240,
        )
        if proc.returncode != 0:
            scan_state["last_error"] = (proc.stderr or proc.stdout or "Scanner failed")[-300:]
            print(f"[AutoUpdater] Scan error: {scan_state['last_error']}")
        else:
            scan_state["last_run_myt"] = now_myt().strftime("%Y-%m-%d %H:%M MYT")
            print(f"[AutoUpdater] Live scan succeeded at {scan_state['last_run_myt']}")
    except Exception as e:
        scan_state["last_error"] = str(e)
        print(f"[AutoUpdater] Exception: {e}")
    finally:
        scan_state["scanning"] = False
        scan_lock.release()
    return True


def scheduler_loop():
    last_fired_key = None
    # On startup, if data file missing or older than 12 hours, refresh automatically
    if not os.path.exists(DATA_FILE) or (time.time() - os.path.getmtime(DATA_FILE) > 12 * 3600):
        threading.Thread(target=run_live_scan, args=("startup_stale_check",), daemon=True).start()

    while True:
        try:
            now = now_myt()
            key = now.strftime("%Y-%m-%d %H:%M")
            is_valid_slot = False
            for hh, mm in SCHEDULE_MYT:
                if now.hour == hh and now.minute == mm:
                    if now.weekday() == 6:
                        continue
                    if now.weekday() == 5 and hh == 21:
                        continue
                    is_valid_slot = True
            if is_valid_slot and key != last_fired_key:
                last_fired_key = key
                threading.Thread(target=run_live_scan, args=("daily_schedule",), daemon=True).start()
        except Exception as e:
            print(f"[Scheduler] Error: {e}")
        time.sleep(20)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            if os.path.exists(HTML_FILE):
                raw = open(HTML_FILE, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._send_json({"error": "index.html not built yet"}, 404)
        elif path == "/api/data":
            if os.path.exists(DATA_FILE):
                raw = open(DATA_FILE, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._send_json({"error": "No scan data yet"}, 404)
        elif path == "/api/status":
            data_meta = {}
            if os.path.exists(DATA_FILE):
                try:
                    d = json.load(open(DATA_FILE, encoding="utf-8"))
                    data_meta = {
                        "market_date": d.get("market_date"),
                        "generated_at_myt": d.get("generated_at_myt"),
                        "generated_at_utc": d.get("generated_at_utc"),
                        "universe_count": d.get("universe_count"),
                        "data_source": d.get("data_source"),
                    }
                except Exception:
                    pass
            self._send_json({
                "mode": "LIVE_AUTO_SERVER",
                "scanning": scan_state["scanning"],
                "last_error": scan_state["last_error"],
                "next_auto_myt": next_schedule_myt_str(),
                "schedule_desc": "每个美股交易日 05:15 MYT (收盘后) & 21:00 MYT (盘前) 全自动扫描",
                "orb_enabled": orb_radar is not None,
                "mtf_enabled": mtf_trend_engine is not None,
                "telegram_configured": bool(os.environ.get("TG_BOT_TOKEN") and os.environ.get("TG_CHAT_ID")),
                **data_meta,
            })
        elif path == "/api/orb":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            try:
                data = get_live_orb(force=False)
                self._send_json(data)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/mtf":
            if not mtf_trend_engine:
                self._send_json({"error": "mtf_trend_engine module missing"}, 501)
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            sym_param = (qs.get("symbol") or [""])[0].strip().upper()
            ctx = orb_radar.load_golden_radar_context() if orb_radar else {"picks_map": {}, "pick_symbols": []}
            try:
                if sym_param:
                    sym_clean = orb_radar.sanitize_ticker(sym_param) if orb_radar else sym_param
                    if not sym_clean:
                        self._send_json({"error": "无效的股票代码"}, 400)
                        return
                    res = mtf_trend_engine.analyze_symbol_mtf(sym_clean, daily_bias=ctx["picks_map"].get(sym_clean))
                    self._send_json({"mode": "single", "item": res})
                else:
                    cfg = orb_radar.load_orb_config() if orb_radar else {"watchlist": ["SPY", "QQQ", "NVDA", "TSLA"], "positions": {}}
                    syms = list(dict.fromkeys(list((cfg.get("positions") or {}).keys()) + list(cfg.get("watchlist") or []) + list(ctx.get("pick_symbols") or [])))
                    items = mtf_trend_engine.scan_mtf_batch(syms, picks_map=ctx["picks_map"])
                    self._send_json({"mode": "batch", "items": items, "positions": cfg.get("positions", {})})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/positions":
            if not orb_radar:
                self._send_json({"positions": {}})
                return
            cfg = orb_radar.load_orb_config()
            self._send_json({"positions": cfg.get("positions", {}), "push_mode": cfg.get("push_mode", "full")})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 65536:
            return {}
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/refresh":
            if scan_state["scanning"]:
                self._send_json({"started": False, "scanning": True, "message": "正在抓取 10 大板块实时真实数据，请稍候约 60 秒..."})
            else:
                threading.Thread(target=run_live_scan, args=("manual_button",), daemon=True).start()
                self._send_json({"started": True, "scanning": True, "message": "已启动实时全市场扫描（10大板块真实行情+财报排雷），约 60 秒后自动刷新页面！"})
        elif path == "/api/orb/refresh":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            try:
                data = get_live_orb(force=True)
                self._send_json(data)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/orb/watchlist":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            body = self._read_json_body()
            action = str(body.get("action") or "config").lower()
            raw_syms = body.get("symbols") or []
            if isinstance(raw_syms, str):
                raw_syms = raw_syms.replace(",", " ").split()
            syms = [s for s in (orb_radar.sanitize_ticker(x) for x in raw_syms) if s]

            with orb_radar.state_lock:
                cfg = orb_radar.load_orb_config()
                wl = list(cfg["watchlist"])

                if body.get("equity") is not None:
                    try:
                        cfg["equity"] = max(100.0, float(body["equity"]))
                    except (TypeError, ValueError):
                        pass
                if body.get("risk_pct") is not None:
                    try:
                        cfg["risk_pct"] = max(0.1, min(5.0, float(body["risk_pct"])))
                    except (TypeError, ValueError):
                        pass
                if body.get("apply_risk_gate") is not None:
                    cfg["apply_risk_gate"] = bool(body["apply_risk_gate"])
                if body.get("push_mode") in ("full", "rth"):
                    cfg["push_mode"] = body["push_mode"]

                if action == "add" and syms:
                    for s in syms:
                        if s not in wl:
                            wl.append(s)
                    cfg["watchlist"] = wl
                elif action == "del" and syms:
                    wl = [s for s in wl if s not in syms]
                    cfg["watchlist"] = wl or list(orb_radar.DEFAULT_CORE_WATCHLIST)
                elif action == "set" and syms:
                    cfg["watchlist"] = syms
                elif action == "sync":
                    ctx = orb_radar.load_golden_radar_context()
                    merged = list(orb_radar.DEFAULT_CORE_WATCHLIST)
                    for s in ctx["pick_symbols"]:
                        if s not in merged:
                            merged.append(s)
                    cfg["watchlist"] = merged

                orb_radar.save_orb_config(cfg)

            try:
                data = get_live_orb(force=True)
                self._send_json(data)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/positions":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            body = self._read_json_body()
            action = str(body.get("action") or "add").lower()
            sym = orb_radar.sanitize_ticker(body.get("symbol"))
            with orb_radar.state_lock:
                cfg = orb_radar.load_orb_config()
                positions = dict(cfg.get("positions") or {})
                if action == "add" and sym:
                    direction = str(body.get("direction") or "SHORT").upper()
                    if direction not in ("LONG", "SHORT"):
                        direction = "SHORT"
                    try:
                        entry = float(body.get("entry") or 0)
                    except (TypeError, ValueError):
                        entry = 0.0
                    if entry > 0:
                        positions[sym] = {
                            "direction": direction,
                            "entry": round(entry, 4),
                            "added_at": now_myt().strftime("%m-%d %H:%M MYT"),
                        }
                        if sym not in cfg["watchlist"]:
                            cfg["watchlist"].append(sym)
                elif action == "del" and sym:
                    positions.pop(sym, None)
                elif action == "clear":
                    positions.clear()
                cfg["positions"] = positions
                saved = orb_radar.save_orb_config(cfg)
            self._send_json({"ok": True, "positions": saved.get("positions", {})})
        elif path == "/api/telegram/test":
            if not orb_radar:
                self._send_json({"ok": False, "message": "orb_radar 未加载"}, 501)
                return
            ok = orb_radar.send_telegram(
                "✅ <b>黄金雷达 × 7周期趋势 × ORB 全时段提醒测试成功！</b>\n"
                "盘前 04:00–盘后 20:00 ET 自动推送，休市 24h 可随时发 <code>/check TSLA</code> 查走势与止损。"
            )
            self._send_json({
                "ok": ok,
                "message": "已发送测试消息到你的 Telegram！" if ok else "未配置 TG_BOT_TOKEN / TG_CHAT_ID（请填写 .env 文件并重启 server.py）",
            })
        else:
            self._send_json({"error": "Not found"}, 404)


def main():
    threading.Thread(target=scheduler_loop, daemon=True).start()
    if orb_radar and os.environ.get("TG_BOT_TOKEN") and os.environ.get("TG_CHAT_ID"):
        print("[AutoUpdater] Detected TG_BOT_TOKEN & TG_CHAT_ID -> starting 24h Full-Session Telegram Bot in background...")
        bot = orb_radar.TelegramOrbBot()
        bot.start_background()
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("0.0.0.0", PORT), Handler) as httpd:
        print(f"Golden Radar C+ Auto-Updating Server running at http://127.0.0.1:{PORT}")
        print(f"Next scheduled auto-scan: {next_schedule_myt_str()}")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
