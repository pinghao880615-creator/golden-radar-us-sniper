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
                **data_meta,
            })
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/refresh":
            if scan_state["scanning"]:
                self._send_json({"started": False, "scanning": True, "message": "正在抓取 10 大板块实时真实数据，请稍候约 60 秒..."})
            else:
                threading.Thread(target=run_live_scan, args=("manual_button",), daemon=True).start()
                self._send_json({"started": True, "scanning": True, "message": "已启动实时全市场扫描（10大板块真实行情+财报排雷），约 60 秒后自动刷新页面！"})
        else:
            self._send_json({"error": "Not found"}, 404)


def main():
    threading.Thread(target=scheduler_loop, daemon=True).start()
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("0.0.0.0", PORT), Handler) as httpd:
        print(f"Golden Radar C+ Auto-Updating Server running at http://127.0.0.1:{PORT}")
        print(f"Next scheduled auto-scan: {next_schedule_myt_str()}")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
