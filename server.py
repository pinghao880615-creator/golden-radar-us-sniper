#!/usr/bin/env python3
"""
黄金雷达 · TD九转 × 口径C+ × 7周期 × 全时段 ORB 安全加固 Web / Webhook 服务
零第三方依赖 (纯 Python 3 标准库)，内置多维资安与防 DDoS 防护：
  - 默认仅绑定 127.0.0.1 (通过 Caddy/Nginx 443 HTTPS 反代对外，严禁裸奔端口)
  - 抗 Slowloris (10s Socket 超时) + 最大并发连接信号量上限 (防 OOM / 线程耗尽)
  - 单 IP 滑动窗口限流 + 暴力破解自动临时封禁 (429 Too Many Requests)
  - 全管理接口 ADMIN_API_TOKEN 强鉴权 (常量时间 hmac.compare_digest)
  - TradingView Webhook 默认 fail-closed 密钥校验 + 官方 4 IP 白名单 + HTML 转义防注入 + 并发限流
  - 严格安全响应头 (CSP / X-Frame-Options / nosniff / 隐藏服务端版本)
"""
import collections
import datetime
import hmac
import html as html_lib
import http.server
import json
import os
import re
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

try:
    import market_data_provider
except ImportError:
    market_data_provider = None

try:
    import ticker_analyzer
except ImportError:
    ticker_analyzer = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "live_scan_min.json")
HTML_FILE = os.path.join(BASE_DIR, "index.html")
SCANNER_SCRIPT = os.path.join(BASE_DIR, "scanner.py")


def _load_dotenv_fallback():
    """Ensure .env is loaded even if orb_radar wasn't imported."""
    env_path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass


_load_dotenv_fallback()

PORT = int(os.environ.get("PORT", "8787"))
BIND_HOST = (os.environ.get("BIND_HOST") or "127.0.0.1").strip()
TRUST_PROXY = (os.environ.get("TRUST_PROXY") or "1").strip().lower() in ("1", "true", "yes")
TV_ENFORCE_IP_ALLOWLIST = (os.environ.get("TV_ENFORCE_IP_ALLOWLIST") or "0").strip().lower() in ("1", "true", "yes")

# Official TradingView Webhook source IPs (documented by TradingView)
TRADINGVIEW_OFFICIAL_IPS = {
    "52.89.214.238",
    "34.212.75.30",
    "54.218.53.128",
    "52.32.178.7",
}

MAX_CONCURRENT_CONNS = int(os.environ.get("MAX_CONCURRENT_CONNS", "32"))
SOCKET_TIMEOUT_SEC = float(os.environ.get("SOCKET_TIMEOUT_SEC", "10.0"))
MAX_BODY_BYTES = 32768  # 32 KB strict request body cap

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

quotes_lock = threading.Lock()
quotes_cache = {
    "key": "",
    "data": None,
    "ts": 0.0,
}

tv_webhook_lock = threading.Lock()
tv_webhook_events = []
tv_webhook_dedup = {}  # (symbol, action) -> last_ts
tv_triage_sem = threading.Semaphore(4)  # Bound concurrent triage threads against DoS
TV_WEBHOOK_MAX_EVENTS = 50


def _is_valid_secret(val):
    s = (val or "").strip()
    if len(s) < 12:
        return False
    bad_markers = ("填入你的", "请改成", "changeme", "example", "your_")
    low = s.lower()
    return not any(m in low for m in bad_markers)


def _get_admin_token():
    t = (os.environ.get("ADMIN_API_TOKEN") or "").strip()
    return t if _is_valid_secret(t) else ""


def _get_tv_secret():
    s = (os.environ.get("TV_WEBHOOK_SECRET") or "").strip()
    return s if _is_valid_secret(s) else ""


def _tg_ready():
    if orb_radar and hasattr(orb_radar, "is_telegram_configured"):
        return orb_radar.is_telegram_configured()
    tok = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    cid = (os.environ.get("TG_CHAT_ID") or "").strip()
    return bool(tok and cid and "填入你的" not in tok and "填入你的" not in cid and re.fullmatch(r"-?\d+", cid))


class RateLimiter:
    """Thread-safe bounded sliding-window per-IP rate limiter with auto-ban on auth abuse."""

    def __init__(self, max_tracked_ips=2000):
        self._lock = threading.Lock()
        self._max_ips = max_tracked_ips
        self._hits = {}        # ip -> deque[ts]
        self._heavy_hits = {}  # ip -> deque[ts]
        self._auth_fails = {}  # ip -> deque[ts]
        self._banned_until = {}  # ip -> ts

    def _evict_if_needed(self, now):
        if len(self._hits) <= self._max_ips:
            return
        stale = [ip for ip, dq in self._hits.items() if not dq or (now - dq[-1] > 120)]
        for ip in stale[:500]:
            self._hits.pop(ip, None)
            self._heavy_hits.pop(ip, None)
            self._auth_fails.pop(ip, None)
        if len(self._hits) > self._max_ips:
            for ip in list(self._hits.keys())[:250]:
                self._hits.pop(ip, None)

    def check(self, ip, heavy=False):
        now = time.time()
        with self._lock:
            ban_exp = self._banned_until.get(ip, 0.0)
            if ban_exp > now:
                return False, int(ban_exp - now) + 1
            elif ban_exp:
                self._banned_until.pop(ip, None)

            self._evict_if_needed(now)

            # General limit: 60 req / 60s
            dq = self._hits.setdefault(ip, collections.deque())
            while dq and now - dq[0] > 60.0:
                dq.popleft()
            if len(dq) >= 60:
                return False, 15
            dq.append(now)

            # Heavy/expensive endpoints: 15 req / 60s
            if heavy:
                hdq = self._heavy_hits.setdefault(ip, collections.deque())
                while hdq and now - hdq[0] > 60.0:
                    hdq.popleft()
                if len(hdq) >= 15:
                    return False, 30
                hdq.append(now)
        return True, 0

    def record_auth_failure(self, ip):
        now = time.time()
        with self._lock:
            dq = self._auth_fails.setdefault(ip, collections.deque())
            while dq and now - dq[0] > 300.0:
                dq.popleft()
            dq.append(now)
            if len(dq) >= 10:
                # 10 failed auth attempts in 5 min -> 15 min IP ban
                self._banned_until[ip] = now + 900.0
                dq.clear()
                print(f"[Security] Auto-banned IP {ip} for 15 minutes after repeated auth failures")


rate_limiter = RateLimiter()


class HardenedThreadingHTTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, server_address, RequestHandlerClass):
        self._conn_sem = threading.Semaphore(MAX_CONCURRENT_CONNS)
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            # Drop excess connections immediately under connection flood
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Retry-After: 5\r\n"
                    b"Connection: close\r\n\r\n"
                    b'{"error":"Server busy"}'
                )
            except Exception:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


def _sanitize_tv_symbol(raw_sym):
    s = str(raw_sym or "").strip().upper()
    if ":" in s:
        s = s.split(":")[-1]
    s = re.sub(r"[^A-Z0-9.\-]", "", s)
    if orb_radar:
        return orb_radar.sanitize_ticker(s) or s[:10]
    return s[:10]


def _parse_tv_payload(raw_text):
    """Accept either structured JSON payload or plain-text TradingView alert message."""
    txt = (raw_text or "").strip()
    data = {}
    if txt.startswith("{"):
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict):
                data = obj
        except Exception:
            data = {}
    if not data:
        sym_m = re.search(r"\b(?:[A-Z]+:)?([A-Z]{1,5}(?:\.[A-Z])?)\b", txt.upper())
        up = txt.upper()
        action = "SHORT" if any(k in up for k in ("SHORT", "SELL", "做空", "跌破", "空头")) else (
            "LONG" if any(k in up for k in ("LONG", "BUY", "做多", "突破", "多头")) else "ALERT"
        )
        data = {
            "symbol": sym_m.group(1) if sym_m else "",
            "action": action,
            "signal": txt[:140] or "TradingView Alert",
        }
    sym = _sanitize_tv_symbol(data.get("symbol") or data.get("ticker") or "")
    action = str(data.get("action") or data.get("side") or "ALERT").strip().upper()
    if action in ("BUY", "做多"):
        action = "LONG"
    elif action in ("SELL", "做空"):
        action = "SHORT"
    elif action not in ("LONG", "SHORT", "EXIT", "ALERT"):
        action = "ALERT"

    def _flt(v):
        try:
            return round(float(v), 4) if v not in (None, "", "NaN", "na") else None
        except (TypeError, ValueError):
            return None

    return {
        "secret": str(data.get("secret") or data.get("token") or "").strip(),
        "symbol": sym,
        "action": action,
        "signal": str(data.get("signal") or data.get("message") or f"TV {action}").strip()[:140],
        "tf": str(data.get("tf") or data.get("timeframe") or "5m").strip()[:16],
        "price": _flt(data.get("price") or data.get("close")),
        "sl": _flt(data.get("sl") or data.get("stop")),
        "tp1": _flt(data.get("tp1") or data.get("target")),
        "qty": int(data["qty"]) if str(data.get("qty") or "").isdigit() else None,
        "adr_pct": _flt(data.get("adr_pct")),
        "avwap": _flt(data.get("avwap")),
    }


def _process_tv_webhook_async(ev):
    """Run live 7-TF + 5 Champion triage on TradingView alert and push immediately to Telegram."""
    acquired = tv_triage_sem.acquire(timeout=15)
    if not acquired:
        with tv_webhook_lock:
            ev["triage_done"] = True
            ev["triage_error"] = "triage queue saturated"
        return
    try:
        sym = ev.get("symbol")
        action = ev.get("action", "ALERT")
        mtf = None
        if sym and mtf_trend_engine:
            try:
                ctx = orb_radar.load_golden_radar_context() if orb_radar else {"picks_map": {}}
                mtf = mtf_trend_engine.analyze_symbol_mtf(sym, daily_bias=ctx["picks_map"].get(sym))
                if mtf and mtf.get("error"):
                    mtf = None
            except Exception as e:
                ev["triage_error"] = str(e)[:120]

        # Escape all external strings before formatting Telegram HTML (prevents HTML injection)
        e_sym = html_lib.escape(sym or "市场")
        e_sig = html_lib.escape(str(ev.get("signal") or ""))
        e_tf = html_lib.escape(str(ev.get("tf") or "5m"))

        dir_icon = "🟢 做多" if action == "LONG" else ("🔴 做空" if action == "SHORT" else "⚡ 提醒")
        px_str = f"${ev['price']:.2f}" if ev.get("price") else (f"${mtf['price']:.2f}" if mtf else "-")
        lines = [
            f"⚡ <b>TradingView 0延迟实时警报 · {e_sym}</b> ({dir_icon})",
            f"📌 信号: <b>{e_sig}</b> | 周期: <code>{e_tf}</code> | 触发价: <b>{px_str}</b>",
        ]
        if ev.get("sl") or ev.get("tp1"):
            tv_bits = []
            if ev.get("sl"):
                tv_bits.append(f"TV止损 ${ev['sl']:.2f}")
            if ev.get("tp1"):
                tv_bits.append(f"2R目标 ${ev['tp1']:.2f}")
            if ev.get("qty"):
                tv_bits.append(f"建议 {ev['qty']}股")
            lines.append("📐 " + " | ".join(tv_bits))

        if mtf:
            side_key = "LONG" if action == "LONG" else "SHORT"
            rev_key = "for_long" if action == "LONG" else "for_short"
            rev = (mtf.get("reversals") or {}).get(rev_key) or {}
            st = (mtf.get("stops") or {}).get(side_key) or {}
            ch = mtf.get("champion") or {}
            av = ch.get("avwap") or {}
            src_badge = "⚡Moomoo实时" if mtf.get("data_source") == "MOOMOO_OPEND" else "Yahoo"

            ev["mtf_pred"] = mtf.get("pred_zh")
            ev["risk_score"] = rev.get("risk_score")
            ev["risk_badge"] = rev.get("badge")
            ev["sl1"] = (st.get("sl1") or {}).get("price")
            ev["sl2"] = (st.get("sl2") or {}).get("price")
            ev["data_source"] = mtf.get("data_source")

            lines.append(f"🔮 <b>7周期共振体检 ({src_badge}):</b> {html_lib.escape(str(mtf.get('pred_zh') or ''))} ({mtf.get('bull_5')}多/{mtf.get('bear_5')}空)")
            lines.append(f"🌡️ <b>防反走风险:</b> {html_lib.escape(str(rev.get('badge', '-')))} (风险分 {rev.get('risk_score', 0)}/100)")
            if st.get("sl1") and st.get("sl2") and st.get("sl3"):
                lines.append(
                    f"🛡️ <b>三级止损:</b> SL1 <code>${st['sl1']['price']:.2f}</code> ({html_lib.escape(str(st['sl1'].get('adr_grade','')))}) | "
                    f"SL2 <code>${st['sl2']['price']:.2f}</code> | 底线 <code>${st['sl3']['price']:.2f}</code>"
                )
            lines.append(
                f"🏆 <b>冠军指标:</b> ADR20 {ch.get('adr20_pct', '-')}% | "
                f"昨收AVWAP ${av.get('prev_close', '-')} | Kell: {html_lib.escape(str(ch.get('kell_phase', '-')))} | "
                f"15m量价 {ch.get('vol_demand_15m', '-')}x"
            )
            if rev.get("reasons"):
                lines.append("⚠️ " + html_lib.escape("；".join(rev["reasons"][:2])))
            lines.append(f"💡 {html_lib.escape(str(mtf.get('verdict_zh', '')))}")

        lines.append(f"🕒 {html_lib.escape(str(ev.get('received_at_myt') or ''))} · 查全周期: <code>/check {e_sym}</code>")
        sent = False
        if orb_radar:
            try:
                sent = orb_radar.send_telegram("\n".join(lines))
            except Exception as e:
                ev["tg_error"] = str(e)[:120]
        with tv_webhook_lock:
            ev["triage_done"] = True
            ev["telegram_sent"] = bool(sent)
    finally:
        tv_triage_sem.release()


def get_live_orb(force=False, include_golden_picks=False):
    if not orb_radar:
        return {"error": "orb_radar module not available"}
    with orb_lock:
        now_t = time.time()
        if not force and orb_cache["data"] is not None and (now_t - orb_cache["ts"] < 30):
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
        for hh, mm in SCHEDULE_MYT:
            if d.weekday() == 6:
                continue
            if d.weekday() == 5 and hh == 21:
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
            scan_state["last_error"] = "Scanner exited with non-zero status"
            print(f"[AutoUpdater] Scan error: {(proc.stderr or proc.stdout or '')[-300:]}")
        else:
            scan_state["last_run_myt"] = now_myt().strftime("%Y-%m-%d %H:%M MYT")
            print(f"[AutoUpdater] Live scan succeeded at {scan_state['last_run_myt']}")
    except Exception as e:
        scan_state["last_error"] = "Scanner execution failed"
        print(f"[AutoUpdater] Exception: {e}")
    finally:
        scan_state["scanning"] = False
        scan_lock.release()
    return True


def scheduler_loop():
    last_fired_key = None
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
    server_version = "GoldenRadar"
    sys_version = ""

    def setup(self):
        super().setup()
        # Strict per-socket timeout defeats Slowloris attacks
        self.connection.settimeout(SOCKET_TIMEOUT_SEC)

    def log_message(self, fmt, *args):
        pass

    def _client_ip(self):
        peer = (self.client_address[0] if self.client_address else "") or "0.0.0.0"
        if TRUST_PROXY and peer in ("127.0.0.1", "::1", "localhost"):
            cf_ip = (self.headers.get("CF-Connecting-IP") or "").strip()
            if cf_ip:
                return cf_ip[:64]
            xff = (self.headers.get("X-Forwarded-For") or "").strip()
            if xff:
                return xff.split(",")[0].strip()[:64]
        return peer

    def _send_security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://www.gstatic.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: https:; "
            "frame-src https://www.tradingview-widget.com https://s3.tradingview.com; "
            "connect-src 'self' https://finnhub.io https://scanner.tradingview.com; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'self'",
        )

    def _send_json(self, obj, code=200, extra_headers=None):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self._send_security_headers()
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, str(v))
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _enforce_rate_limit(self, heavy=False):
        ip = self._client_ip()
        allowed, retry_after = rate_limiter.check(ip, heavy=heavy)
        if not allowed:
            self._send_json(
                {"ok": False, "error": "Too many requests", "retry_after": retry_after},
                code=429,
                extra_headers={"Retry-After": str(retry_after)},
            )
            return False
        return True

    def _require_admin_auth(self):
        """
        Require ADMIN_API_TOKEN whenever configured, OR whenever request is not from loopback.
        Prevents unauthenticated mutation/DoS amplification on public VPS deployments.
        """
        token = _get_admin_token()
        ip = self._client_ip()
        is_local = ip in ("127.0.0.1", "::1", "localhost")
        if not token:
            if is_local:
                return True
            rate_limiter.record_auth_failure(ip)
            self._send_json(
                {"ok": False, "error": "Admin API disabled for remote access until ADMIN_API_TOKEN is configured in .env"},
                code=403,
            )
            return False

        provided = (self.headers.get("X-Admin-Token") or "").strip()
        if not provided:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if provided and hmac.compare_digest(provided, token):
            return True
        rate_limiter.record_auth_failure(ip)
        self._send_json({"ok": False, "error": "Unauthorized: invalid or missing X-Admin-Token"}, code=401)
        return False

    def do_GET(self):
        path = self.path.split("?")[0]
        heavy = path in ("/api/mtf", "/api/orb", "/api/analyze")
        if not self._enforce_rate_limit(heavy=heavy):
            return

        if path in ("/", "/index.html"):
            if os.path.exists(HTML_FILE):
                raw = open(HTML_FILE, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, max-age=0")
                self._send_security_headers()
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
                self._send_security_headers()
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._send_json({"error": "No scan data yet"}, 404)
        elif path == "/api/quotes":
            if not market_data_provider:
                self._send_json({"error": "market_data_provider missing"}, 501)
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            raw_syms = (qs.get("symbols") or [""])[0]
            syms = []
            if raw_syms:
                for tok in raw_syms.split(","):
                    t = tok.strip().upper()
                    if t and re.fullmatch(r"[\^A-Z0-9.\-]{1,12}", t) and t not in syms:
                        syms.append(t)
            if not syms:
                syms = ["SPY", "QQQ", "^VIX", "^TNX"]
                if os.path.exists(DATA_FILE):
                    try:
                        d = json.load(open(DATA_FILE, encoding="utf-8"))
                        for k in ("elite_picks", "longs", "shorts"):
                            for it in d.get(k) or []:
                                s = (it.get("symbol") or "").strip().upper()
                                if s and s not in syms:
                                    syms.append(s)
                    except Exception:
                        pass
            syms = syms[:60]
            cache_key = ",".join(syms)
            with quotes_lock:
                now_t = time.time()
                if quotes_cache["data"] is not None and quotes_cache["key"] == cache_key and (now_t - quotes_cache["ts"] < 5.0):
                    self._send_json(quotes_cache["data"])
                    return
            try:
                qmap = market_data_provider.fetch_realtime_quotes_batch(syms)
                prov = market_data_provider.get_provider_status()
                payload = {
                    "ok": True,
                    "updated_at_myt": now_myt().strftime("%Y-%m-%d %H:%M:%S MYT"),
                    "provider": prov.get("active_provider", "YAHOO"),
                    "provider_label": prov.get("active_label", "🌐 Yahoo Finance"),
                    "count": len(qmap),
                    "quotes": qmap,
                }
                with quotes_lock:
                    quotes_cache["key"] = cache_key
                    quotes_cache["data"] = payload
                    quotes_cache["ts"] = time.time()
                self._send_json(payload)
            except Exception as e:
                print(f"[API /api/quotes] Error: {e}")
                self._send_json({"error": "Failed to fetch live quotes"}, 500)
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
            prov = market_data_provider.get_provider_status() if market_data_provider else {"active_provider": "YAHOO", "active_label": "🌐 Yahoo Finance"}
            self._send_json({
                "mode": "LIVE_AUTO_SERVER",
                "scanning": scan_state["scanning"],
                "last_error": scan_state["last_error"],
                "next_auto_myt": next_schedule_myt_str(),
                "schedule_desc": "每个美股交易日 05:15 MYT (收盘后) & 21:00 MYT (盘前) 全自动扫描",
                "orb_enabled": orb_radar is not None,
                "mtf_enabled": mtf_trend_engine is not None,
                "telegram_configured": _tg_ready(),
                "admin_auth_required": bool(_get_admin_token()),
                "data_provider": prov,
                "tv_webhook_enabled": bool(_get_tv_secret()),
                "tv_webhook_secret_set": bool(_get_tv_secret()),
                "tv_webhook_ip_allowlist": TV_ENFORCE_IP_ALLOWLIST,
                "tv_webhook_count": len(tv_webhook_events),
                **data_meta,
            })
        elif path == "/api/data-source":
            prov = market_data_provider.get_provider_status() if market_data_provider else {"active_provider": "YAHOO", "active_label": "🌐 Yahoo Finance"}
            self._send_json({
                **prov,
                "tv_webhook_enabled": bool(_get_tv_secret()),
                "tv_webhook_secret_set": bool(_get_tv_secret()),
                "tv_webhook_ip_allowlist": TV_ENFORCE_IP_ALLOWLIST,
                "tv_webhook_path": "/api/tv-webhook",
                "tv_webhook_count": len(tv_webhook_events),
                "admin_auth_required": bool(_get_admin_token()),
            })
        elif path == "/api/tv-webhook/recent":
            if not self._require_admin_auth():
                return
            with tv_webhook_lock:
                recent = list(reversed(tv_webhook_events[-30:]))
            self._send_json({
                "count": len(tv_webhook_events),
                "secret_set": bool(_get_tv_secret()),
                "items": recent,
            })
        elif path == "/api/orb":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            try:
                data = get_live_orb(force=False)
                self._send_json(data)
            except Exception as e:
                print(f"[API /api/orb] Error: {e}")
                self._send_json({"error": "Failed to fetch ORB snapshot"}, 500)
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
                    syms = list(dict.fromkeys(list((cfg.get("positions") or {}).keys()) + list(cfg.get("watchlist") or []) + list(ctx.get("pick_symbols") or [])))[:25]
                    items = mtf_trend_engine.scan_mtf_batch(syms, picks_map=ctx["picks_map"])
                    self._send_json({"mode": "batch", "items": items, "positions": cfg.get("positions", {})})
            except Exception as e:
                print(f"[API /api/mtf] Error: {e}")
                self._send_json({"error": "Failed to analyze symbol"}, 500)
        elif path == "/api/analyze":
            if not ticker_analyzer:
                self._send_json({"error": "ticker_analyzer module missing"}, 501)
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            sym_param = (qs.get("symbol") or [""])[0].strip().upper()
            tf_param = (qs.get("timeframe") or ["1D"])[0].strip().upper()
            bias_param = (qs.get("bias") or ["auto"])[0].strip().lower()
            sym_clean = orb_radar.sanitize_ticker(sym_param) if orb_radar else sym_param
            if not sym_clean:
                self._send_json({"error": "无效的股票代码 / Invalid ticker symbol"}, 400)
                return
            ctx = orb_radar.load_golden_radar_context() if orb_radar else {"risk_gate": "YELLOW"}
            try:
                res = ticker_analyzer.analyze_ticker_full(
                    sym_clean,
                    timeframe=tf_param,
                    bias=bias_param,
                    risk_gate=ctx.get("risk_gate", "YELLOW"),
                )
                self._send_json(res, 200 if not res.get("error") else 404)
            except Exception as e:
                print(f"[API /api/analyze] Error: {e}")
                self._send_json({"error": "Failed to analyze ticker"}, 500)
        elif path == "/api/sector-flows":
            if not ticker_analyzer:
                self._send_json({"error": "ticker_analyzer module missing"}, 501)
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
            try:
                self._send_json(ticker_analyzer.fetch_sector_etf_flows(force=force))
            except Exception as e:
                print(f"[API /api/sector-flows] Error: {e}")
                self._send_json({"error": "Failed to fetch sector flows"}, 500)
        elif path == "/api/positions":
            if not self._require_admin_auth():
                return
            if not orb_radar:
                self._send_json({"positions": {}})
                return
            cfg = orb_radar.load_orb_config()
            self._send_json({"positions": cfg.get("positions", {}), "push_mode": cfg.get("push_mode", "full")})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _read_raw_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            return None
        if length == 0:
            return ""
        return self.rfile.read(length).decode("utf-8", errors="replace")

    def _read_json_body(self):
        raw = self._read_raw_body()
        if raw is None:
            return None
        if not raw:
            return {}
        try:
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def do_POST(self):
        path = self.path.split("?")[0]
        if not self._enforce_rate_limit(heavy=True):
            return

        if path == "/api/tv-webhook":
            ip = self._client_ip()
            expected_secret = _get_tv_secret()
            if not expected_secret:
                # Fail closed: never accept unauthenticated public TradingView webhooks
                self._send_json(
                    {"ok": False, "error": "TV_WEBHOOK_SECRET not configured (must be >= 12 chars in .env)"},
                    code=503,
                )
                return
            if TV_ENFORCE_IP_ALLOWLIST and ip not in TRADINGVIEW_OFFICIAL_IPS and ip not in ("127.0.0.1", "::1"):
                rate_limiter.record_auth_failure(ip)
                self._send_json({"ok": False, "error": "Source IP not in TradingView allowlist"}, code=403)
                return
            raw_text = self._read_raw_body()
            if raw_text is None:
                self._send_json({"ok": False, "error": "Request body too large (max 32KB)"}, code=413)
                return
            parsed = _parse_tv_payload(raw_text)
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            req_token = (qs.get("token") or [""])[0].strip() or parsed.get("secret", "")
            if not req_token or not hmac.compare_digest(req_token, expected_secret):
                rate_limiter.record_auth_failure(ip)
                self._send_json({"ok": False, "error": "Invalid webhook secret/token"}, code=403)
                return

            now_ts = time.time()
            dedup_key = (parsed["symbol"], parsed["action"])
            with tv_webhook_lock:
                prev_ts = tv_webhook_dedup.get(dedup_key, 0.0)
                if parsed["symbol"] and (now_ts - prev_ts < 10.0):
                    self._send_json({"ok": True, "accepted": False, "dedup": True, "symbol": parsed["symbol"]})
                    return
                tv_webhook_dedup[dedup_key] = now_ts

                ev = {
                    "id": f"tv_{int(now_ts * 1000)}",
                    "received_at_myt": now_myt().strftime("%Y-%m-%d %H:%M:%S MYT"),
                    "symbol": parsed["symbol"],
                    "action": parsed["action"],
                    "signal": parsed["signal"],
                    "tf": parsed["tf"],
                    "price": parsed["price"],
                    "sl": parsed["sl"],
                    "tp1": parsed["tp1"],
                    "qty": parsed["qty"],
                    "adr_pct": parsed["adr_pct"],
                    "avwap": parsed["avwap"],
                    "triage_done": False,
                    "telegram_sent": False,
                }
                tv_webhook_events.append(ev)
                if len(tv_webhook_events) > TV_WEBHOOK_MAX_EVENTS:
                    del tv_webhook_events[:-TV_WEBHOOK_MAX_EVENTS]

            threading.Thread(target=_process_tv_webhook_async, args=(ev,), daemon=True).start()
            self._send_json({
                "ok": True,
                "accepted": True,
                "id": ev["id"],
                "symbol": ev["symbol"],
                "action": ev["action"],
                "triage": "queued",
            })
            return

        # All other POST endpoints mutate state or trigger expensive scans -> require admin auth
        if not self._require_admin_auth():
            return

        if path == "/api/refresh":
            if scan_state["scanning"]:
                self._send_json({"started": False, "scanning": True, "message": "正在抓取 11 大板块实时真实数据，请稍候约 60 秒..."})
            else:
                threading.Thread(target=run_live_scan, args=("manual_button",), daemon=True).start()
                self._send_json({"started": True, "scanning": True, "message": "已启动实时全市场扫描（11大板块含医疗/生物科技+财报排雷），约 60 秒后自动刷新页面！"})
        elif path == "/api/orb/refresh":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            try:
                data = get_live_orb(force=True)
                self._send_json(data)
            except Exception as e:
                print(f"[API /api/orb/refresh] Error: {e}")
                self._send_json({"error": "Failed to refresh ORB"}, 500)
        elif path == "/api/orb/watchlist":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            body = self._read_json_body()
            if body is None:
                self._send_json({"error": "Request body too large"}, 413)
                return
            action = str(body.get("action") or "config").lower()
            raw_syms = body.get("symbols") or []
            if isinstance(raw_syms, str):
                raw_syms = raw_syms.replace(",", " ").split()
            syms = [s for s in (orb_radar.sanitize_ticker(x) for x in raw_syms[:30]) if s]

            with orb_radar.state_lock:
                cfg = orb_radar.load_orb_config()
                wl = list(cfg["watchlist"])

                if body.get("equity") is not None:
                    try:
                        cfg["equity"] = max(100.0, min(100_000_000.0, float(body["equity"])))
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
                        if s not in wl and len(wl) < 30:
                            wl.append(s)
                    cfg["watchlist"] = wl
                elif action == "del" and syms:
                    wl = [s for s in wl if s not in syms]
                    cfg["watchlist"] = wl or list(orb_radar.DEFAULT_CORE_WATCHLIST)
                elif action == "set" and syms:
                    cfg["watchlist"] = syms[:30]
                elif action == "sync":
                    ctx = orb_radar.load_golden_radar_context()
                    merged = list(orb_radar.DEFAULT_CORE_WATCHLIST)
                    for s in ctx["pick_symbols"]:
                        if s not in merged and len(merged) < 30:
                            merged.append(s)
                    cfg["watchlist"] = merged

                orb_radar.save_orb_config(cfg)

            try:
                data = get_live_orb(force=True)
                self._send_json(data)
            except Exception as e:
                print(f"[API /api/orb/watchlist] Error: {e}")
                self._send_json({"error": "Failed to update watchlist"}, 500)
        elif path == "/api/positions":
            if not orb_radar:
                self._send_json({"error": "orb_radar module missing"}, 501)
                return
            body = self._read_json_body()
            if body is None:
                self._send_json({"error": "Request body too large"}, 413)
                return
            action = str(body.get("action") or "add").lower()
            sym = orb_radar.sanitize_ticker(body.get("symbol"))
            with orb_radar.state_lock:
                cfg = orb_radar.load_orb_config()
                positions = dict(cfg.get("positions") or {})
                if action == "add" and sym and len(positions) < 15:
                    direction = str(body.get("direction") or "SHORT").upper()
                    if direction not in ("LONG", "SHORT"):
                        direction = "SHORT"
                    try:
                        entry = float(body.get("entry") or 0)
                    except (TypeError, ValueError):
                        entry = 0.0
                    if 0 < entry < 1_000_000:
                        positions[sym] = {
                            "direction": direction,
                            "entry": round(entry, 4),
                            "added_at": now_myt().strftime("%m-%d %H:%M MYT"),
                        }
                        if sym not in cfg["watchlist"] and len(cfg["watchlist"]) < 30:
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
                "message": "已发送测试消息到你的 Telegram！" if ok else "未配置有效的 TG_BOT_TOKEN / TG_CHAT_ID（请填写 .env 文件并重启 server.py）",
            })
        else:
            self._send_json({"error": "Not found"}, 404)


def main():
    threading.Thread(target=scheduler_loop, daemon=True).start()
    if orb_radar and _tg_ready():
        print("[AutoUpdater] Detected valid TG_BOT_TOKEN & TG_CHAT_ID -> starting 24h Full-Session Telegram Bot in background...")
        bot = orb_radar.TelegramOrbBot()
        bot.start_background()
    else:
        print("[AutoUpdater] Telegram credentials not configured yet (set real TG_BOT_TOKEN & TG_CHAT_ID in .env to enable 24h push).")

    with HardenedThreadingHTTPServer((BIND_HOST, PORT), Handler) as httpd:
        print(f"Golden Radar C+ Hardened Server listening on http://{BIND_HOST}:{PORT}")
        print(f"Security: AdminAuth={'ON' if _get_admin_token() else 'LOCALHOST-ONLY'} | TVWebhook={'ON' if _get_tv_secret() else 'LOCKED(set TV_WEBHOOK_SECRET)'} | MaxConns={MAX_CONCURRENT_CONNS}")
        print(f"Next scheduled auto-scan: {next_schedule_myt_str()}")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
