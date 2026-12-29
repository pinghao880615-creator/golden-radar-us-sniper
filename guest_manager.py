#!/usr/bin/env python3
"""
Multi-Tenant Guest Access, Isolation, Rate-Limiting & Silent Admin Audit Manager
for Golden Radar Telegram Bot.

Security Guarantees:
  1. Default-CLOSED (`guests_enabled: false`) — toggled strictly by Admin via `/guests on|off`.
  2. Strict Multi-Tenant Isolation:
     - Stored in dedicated `guests_state.json` (atomic write, chmod 0600, gitignored).
     - Guests NEVER read or mutate Admin's `orb_config.json` (positions, equity, watchlist, settings).
     - Each guest's positions, watchlist, alerts, briefing & virtual sizing live strictly under `guests[chat_id]`.
  3. Silent Admin Audit Forwarding:
     - Every guest query/command is silently forwarded to Admin (`TG_CHAT_ID`) with HTML-escaped sender & text.
     - Zero disclosure to the guest.
  4. Anti-Abuse / Resource Caps (protects 1GB e2-micro VPS):
     - Max 20 guests, max 8 watchlist symbols/guest, max 5 tracked positions/guest.
     - Per-guest sliding-window rate limit: max 8 cmds/min & 60 cmds/hr.
"""

import datetime
import html
import json
import os
import re
import threading
import time
from zoneinfo import ZoneInfo

try:
    import ticker_analyzer
except Exception:
    ticker_analyzer = None

try:
    import skill_engines
except Exception:
    skill_engines = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GUESTS_FILE = os.path.join(BASE_DIR, "guests_state.json")
LIVE_SCAN_FILE = os.path.join(BASE_DIR, "live_scan_min.json")

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")

MAX_GUESTS_DEFAULT = 20
MAX_GUEST_WATCHLIST = 8
MAX_GUEST_POSITIONS = 5
RATE_LIMIT_PER_MIN = 8
RATE_LIMIT_PER_HOUR = 60

guest_lock = threading.RLock()
_rate_buckets = {}  # chat_id -> list[unix_ts]
_news_alert_cache = {}  # sym -> (ts, items)


def _default_state():
    return {
        "guests_enabled": False,
        "max_guests": MAX_GUESTS_DEFAULT,
        "guests": {},
        "updated_at": datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
    }


def _default_guest_profile(chat_id, sender_info=None):
    now_s = datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M MYT")
    name, uname = extract_sender_identity(sender_info)
    return {
        "chat_id": str(chat_id),
        "name": name,
        "username": uname,
        "first_seen": now_s,
        "last_seen": now_s,
        "query_count": 0,
        "watchlist": [],
        "positions": {},
        "brief_enabled": True,
        "alerts_enabled": True,
        "equity": 50000.0,
        "risk_pct": 1.0,
    }


def extract_sender_identity(sender_info):
    if not isinstance(sender_info, dict):
        return "Unknown", ""
    fn = str(sender_info.get("first_name") or "").strip()
    ln = str(sender_info.get("last_name") or "").strip()
    full = f"{fn} {ln}".strip() or str(sender_info.get("username") or "访客")
    uname = str(sender_info.get("username") or "").strip().lstrip("@")
    return full[:64], uname[:48]


def load_guests_state():
    with guest_lock:
        st = _default_state()
        if os.path.exists(GUESTS_FILE):
            try:
                with open(GUESTS_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    st["guests_enabled"] = bool(raw.get("guests_enabled", False))
                    st["max_guests"] = max(1, min(100, int(raw.get("max_guests", MAX_GUESTS_DEFAULT))))
                    if isinstance(raw.get("guests"), dict):
                        st["guests"] = raw["guests"]
                    st["updated_at"] = raw.get("updated_at") or st["updated_at"]
            except Exception as e:
                print(f"[Guests] Failed to load {GUESTS_FILE}: {e}")
        return st


def save_guests_state(st):
    with guest_lock:
        st["updated_at"] = datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")
        tmp_path = GUESTS_FILE + f".tmp.{os.getpid()}"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, GUESTS_FILE)
        except Exception as e:
            print(f"[Guests] Failed to save {GUESTS_FILE}: {e}")
        return st


def is_guests_enabled():
    return bool(load_guests_state().get("guests_enabled", False))


def set_guests_enabled(flag):
    with guest_lock:
        st = load_guests_state()
        st["guests_enabled"] = bool(flag)
        save_guests_state(st)
        return st


def get_or_register_guest(chat_id, sender_info=None, increment_query=True):
    """
    Returns (guest_dict_copy, err_reason_or_None).
    Enforces max_guests cap so unknown traffic cannot exhaust VPS memory.
    """
    cid = str(chat_id).strip()
    if not cid:
        return None, "invalid_chat_id"
    with guest_lock:
        st = load_guests_state()
        guests = st["guests"]
        now_s = datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M MYT")
        name, uname = extract_sender_identity(sender_info)
        if cid not in guests:
            if len(guests) >= st["max_guests"]:
                return None, "max_guests_reached"
            guests[cid] = _default_guest_profile(cid, sender_info)
        g = guests[cid]
        if name and name != "Unknown":
            g["name"] = name
        if uname:
            g["username"] = uname
        g["last_seen"] = now_s
        if increment_query:
            g["query_count"] = int(g.get("query_count") or 0) + 1
        # Ensure all required keys exist (schema upgrade safety)
        g.setdefault("watchlist", [])
        g.setdefault("positions", {})
        g.setdefault("brief_enabled", True)
        g.setdefault("alerts_enabled", True)
        g.setdefault("equity", 50000.0)
        g.setdefault("risk_pct", 1.0)
        save_guests_state(st)
        return json.loads(json.dumps(g)), None


def mutate_guest(chat_id, fn):
    """Strictly mutates ONLY the specified guest_cid's own record (100% isolated)."""
    cid = str(chat_id).strip()
    with guest_lock:
        st = load_guests_state()
        if cid not in st["guests"]:
            st["guests"][cid] = _default_guest_profile(cid)
        g = st["guests"][cid]
        res = fn(g)
        # Enforce strict resource caps
        g["watchlist"] = list(dict.fromkeys(g.get("watchlist") or []))[:MAX_GUEST_WATCHLIST]
        if isinstance(g.get("positions"), dict) and len(g["positions"]) > MAX_GUEST_POSITIONS:
            keys = list(g["positions"].keys())[:MAX_GUEST_POSITIONS]
            g["positions"] = {k: g["positions"][k] for k in keys}
        g["equity"] = max(100.0, min(10_000_000.0, float(g.get("equity") or 50000.0)))
        g["risk_pct"] = max(0.1, min(5.0, float(g.get("risk_pct") or 1.0)))
        save_guests_state(st)
        return json.loads(json.dumps(g)), res


def remove_guest(chat_id):
    cid = str(chat_id).strip()
    with guest_lock:
        st = load_guests_state()
        removed = st["guests"].pop(cid, None)
        if removed is not None:
            save_guests_state(st)
        return removed


def list_all_guests():
    st = load_guests_state()
    return bool(st.get("guests_enabled", False)), json.loads(json.dumps(st.get("guests") or {}))


def check_guest_rate_limit(chat_id):
    """Sliding-window rate limiter per guest chat_id. Returns (allowed: bool, reason: str)."""
    cid = str(chat_id)
    now = time.time()
    with guest_lock:
        ts_list = [t for t in _rate_buckets.get(cid, []) if now - t < 3600.0]
        last_min = [t for t in ts_list if now - t < 60.0]
        if len(last_min) >= RATE_LIMIT_PER_MIN:
            _rate_buckets[cid] = ts_list
            return False, f"每分钟限 {RATE_LIMIT_PER_MIN} 次查询，请稍候再试"
        if len(ts_list) >= RATE_LIMIT_PER_HOUR:
            _rate_buckets[cid] = ts_list
            return False, f"每小时限 {RATE_LIMIT_PER_HOUR} 次查询，请稍后再试"
        ts_list.append(now)
        _rate_buckets[cid] = ts_list
        return True, ""


def format_admin_audit_forward(sender_info, chat_id, raw_text, action_note="", rejected_closed=False):
    """
    Build HTML-escaped silent audit message sent ONLY to Admin (TG_CHAT_ID).
    Never shown to the guest!
    """
    name, uname = extract_sender_identity(sender_info)
    esc_name = html.escape(name)
    esc_user = f"@{html.escape(uname)} · " if uname else ""
    esc_text = html.escape(str(raw_text or "")[:300])
    esc_note = html.escape(str(action_note or "")[:200])
    now_hm = datetime.datetime.now(tz=MYT).strftime("%H:%M:%S MYT")
    if rejected_closed:
        return (
            f"🔒 <b>[访客访问拦截 · 当前已关闭]</b> {now_hm}\n"
            f"• 访客: <b>{esc_name}</b> ({esc_user}ID <code>{html.escape(str(chat_id))}</code>)\n"
            f"• 发送内容: <code>{esc_text}</code>\n"
            f"<i>发送 <code>/guests on</code> 可开放访客访问</i>"
        )
    note_line = f"\n• 处理结果: {esc_note}" if esc_note else ""
    return (
        f"🕵️ <b>[访客查询转发]</b> {now_hm}\n"
        f"• 访客: <b>{esc_name}</b> ({esc_user}ID <code>{html.escape(str(chat_id))}</code>)\n"
        f"• 询问内容: <code>{esc_text}</code>{note_line}"
    )


def format_guests_admin_status():
    st = load_guests_state()
    enabled = st.get("guests_enabled", False)
    guests = st.get("guests") or {}
    badge = "🟢 已开放（访客可独立使用，每条查询都会静默转发给你）" if enabled else "🔒 已关闭（仅限管理员本人使用）"
    lines = [
        f"👥 <b>访客模式管理</b>",
        f"• 当前状态: <b>{badge}</b>",
        f"• 已登记访客: <b>{len(guests)} / {st.get('max_guests', MAX_GUESTS_DEFAULT)}</b> 人",
        f"• 隔离保护: 访客各自独立，<b>完全无法看到或修改你的持仓、资金、监控列表与系统设定</b>",
        "",
    ]
    if guests:
        lines.append("<b>访客列表：</b>")
        for cid, g in list(guests.items())[:20]:
            nm = html.escape(str(g.get("name") or "访客"))
            un = f"@{html.escape(str(g['username']))}" if g.get("username") else "无用户名"
            wl_n = len(g.get("watchlist") or [])
            pos_n = len(g.get("positions") or {})
            br = "早晚报开" if g.get("brief_enabled", True) else "早晚报关"
            al = "提醒开" if g.get("alerts_enabled", True) else "提醒关"
            lines.append(
                f"• <b>{nm}</b> ({un} · ID <code>{html.escape(cid)}</code>)\n"
                f"  查询 {g.get('query_count', 0)} 次 | 关注 {wl_n} 股 | 持仓 {pos_n} 股 | {br}/{al} | 最近 {g.get('last_seen', '-')}"
            )
    else:
        lines.append("暂无访客记录。")
    lines.append(
        "\n<b>管理指令：</b>\n"
        "• <code>/guests on</code> — 开放访客使用\n"
        "• <code>/guests off</code> — 关闭访客使用\n"
        "• <code>/guests kick &lt;ID&gt;</code> — 移除指定访客"
    )
    return "\n".join(lines)


def format_public_scan_report(scan_path=LIVE_SCAN_FILE):
    """Public read-only Golden Radar daily scan report (ZERO admin private data!)."""
    if not os.path.exists(scan_path):
        return "⚠️ 暂无最新扫描结果，请稍后再试。"
    try:
        with open(scan_path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        return f"⚠️ 读取扫描快照失败：{html.escape(str(e))}"

    mkt = d.get("market") or {}
    spy = mkt.get("spy") or {}
    qqq = mkt.get("qqq") or {}
    vix = mkt.get("vix") or {}
    gate = mkt.get("risk_gate", "YELLOW")
    elite = d.get("elite_picks") or []
    longs = d.get("longs") or []
    shorts = d.get("shorts") or []
    gen_myt = d.get("generated_at_myt") or d.get("market_date") or "-"

    lines = [
        f"📡 <b>黄金雷达 · 今日严选扫描（零虚标结构空间）</b>",
        f"• 同步时间: <code>{html.escape(str(gen_myt))}</code> | 门控: <b>{html.escape(str(gate))}</b>",
        f"• 大盘: SPY <code>${spy.get('price', 0)}</code> ({spy.get('chg', 0):+.2f}%) | QQQ <code>${qqq.get('price', 0)}</code> ({qqq.get('chg', 0):+.2f}%) | VIX <code>{vix.get('price', 0)}</code>",
        f"• 覆盖全美股 <b>{d.get('universe_count', 0)}</b> 只 → 严选 <b>{len(elite)}</b> 只核心大肉（候补 {len(longs)} 多 / {len(shorts)} 空）",
        "",
    ]
    if not elite:
        lines.append("当前市场暂无同时满足黄金雷达指标与真实结构空间 TP1≥3.5% 的标的，宁缺毋滥，建议耐心观望。")
    else:
        for idx, p in enumerate(elite[:6], 1):
            pl = p.get("plan") or {}
            icon = "📈 做多" if p.get("direction") == "LONG" else "📉 做空"
            basis = html.escape(str(pl.get("tp1_basis_zh") or ""))
            pb = html.escape(str(p.get("playbook") or ""))
            lines.append(
                f"{idx}. <b>{html.escape(str(p.get('symbol')))}</b> {icon} · 现价 <code>${p.get('price', 0):.2f}</code> ({p.get('chg_pct', 0):+.2f}%)\n"
                f"   • 触发 <code>${pl.get('trigger', 0):.2f}</code> | SL <code>${pl.get('sl', 0):.2f}</code> (-{pl.get('risk_pct', 0)}%) | "
                f"TP1 <code>${pl.get('tp1', 0):.2f}</code> (+{pl.get('tp1_pct', 0)}% · {pl.get('rr_tp1', '-')}R)\n"
                f"   • 战法: {pb}" + (f"\n   • 📐 TP1 依据: {basis}" if basis else "")
            )
    lines.append("\n发送 <code>/check 代码</code> 看 7 周期深度诊断与交易计划，<code>/news 代码</code> 看最新消息与财报窗口。")
    return "\n".join(lines)


def format_stock_news_report(symbol):
    """Public real-time stock news, earnings window & SEC 8-K event check (zero API key!)."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return "⚠️ 请输入股票代码，例如: <code>/news NVDA</code>"

    news_items = []
    if ticker_analyzer is not None and hasattr(ticker_analyzer, "fetch_yahoo_news"):
        try:
            news_items = ticker_analyzer.fetch_yahoo_news(sym, limit=6) or []
        except Exception:
            news_items = []

    sec_summary = None
    if ticker_analyzer is not None and skill_engines is not None:
        try:
            cik_map = ticker_analyzer._get_cik_map() if hasattr(ticker_analyzer, "_get_cik_map") else {}
            ev = skill_engines.fetch_sec_event_radar(sym, cik_map, earn_soon=False, earn_dt=None)
            if isinstance(ev, dict) and ev.get("summary"):
                sec_summary = ev["summary"]
        except Exception:
            sec_summary = None

    now_myt = datetime.datetime.now(tz=MYT).strftime("%H:%M MYT")
    lines = [f"📰 <b>[{html.escape(sym)}] 实时新闻与重大事件雷达</b> ({now_myt})"]
    if sec_summary:
        lines.append(f"• 🏛️ SEC 8-K 排雷: {html.escape(str(sec_summary))}")

    risk_cnt = sum(1 for n in news_items if n.get("risk_flag"))
    if risk_cnt > 0:
        lines.append(f"• ⚠️ <b>检测到 {risk_cnt} 条高风险关键词新闻（财报/调查/增发/下调等），请谨慎评估跳空风险！</b>")
    lines.append("")

    if not news_items:
        lines.append("暂未拉取到最新公开新闻标题。")
    else:
        for n in news_items[:6]:
            flag = "🚨 " if n.get("risk_flag") else "• "
            title = html.escape(str(n.get("title") or ""))
            src = html.escape(str(n.get("source") or ""))
            pub = html.escape(str(n.get("published_utc") or ""))
            link = str(n.get("link") or "").strip()
            if link.startswith("http"):
                lines.append(f'{flag}<a href="{html.escape(link, quote=True)}">{title}</a>\n  <i>{src} · {pub}</i>')
            else:
                lines.append(f"{flag}{title}\n  <i>{src} · {pub}</i>")
    lines.append(f"\n发 <code>/check {html.escape(sym)}</code> 查看完整 7 周期趋势、量价与止损计划。")
    return "\n".join(lines)


def fetch_cached_risk_news(symbol, ttl_sec=1800):
    """Cached news fetch for periodic risk-headline alerts across multiple isolated users."""
    sym = str(symbol or "").strip().upper()
    now = time.time()
    cached = _news_alert_cache.get(sym)
    if cached and (now - cached[0]) < ttl_sec:
        return cached[1]
    items = []
    if ticker_analyzer is not None and hasattr(ticker_analyzer, "fetch_yahoo_news"):
        try:
            items = ticker_analyzer.fetch_yahoo_news(sym, limit=4) or []
        except Exception:
            items = []
    _news_alert_cache[sym] = (now, items)
    return items


def format_personal_briefing(
    is_morning,
    user_watchlist,
    user_positions,
    live_quotes_fn=None,
    scan_path=LIVE_SCAN_FILE,
):
    """
    Build an isolated Morning (08:30 ET) or Evening (16:15 ET) briefing tailored ONLY to
    public market + public radar picks + THAT SPECIFIC USER's own watchlist & positions.
    """
    title = "🌅 美股盘前早报 (08:30 ET)" if is_morning else "🌙 美股盘后晚报 (16:15 ET)"
    now_myt = datetime.datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M MYT")
    lines = [f"<b>{title}</b> · {now_myt}"]

    wl = list(user_watchlist or [])[:10]
    pos = dict(user_positions or {})
    core = ["SPY", "QQQ", "^VIX"]
    query_syms = list(dict.fromkeys(core + list(pos.keys()) + wl))
    qmap = {}
    if live_quotes_fn is not None:
        try:
            qmap = (live_quotes_fn(query_syms) or {}).get("quotes") or {}
        except Exception:
            qmap = {}

    # 1. Public Market Overview
    def _qtxt(s):
        q = qmap.get(s)
        if not q or not q.get("price"):
            return "-"
        return f"${q['price']:.2f} ({q.get('chg_pct', 0):+.2f}%)"

    lines.append(
        f"• 大盘快照: SPY <code>{_qtxt('SPY')}</code> | QQQ <code>{_qtxt('QQQ')}</code> | VIX <code>{_qtxt('^VIX')}</code>"
    )

    # 2. Public Golden Radar Elite Picks (from live_scan_min.json)
    if os.path.exists(scan_path):
        try:
            with open(scan_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            gate = (d.get("market") or {}).get("risk_gate", "YELLOW")
            elite = (d.get("elite_picks") or [])[:4]
            picks_s = ", ".join(
                f"{p['symbol']}({'多' if p['direction']=='LONG' else '空'} TP1+{p['plan']['tp1_pct']}%)"
                for p in elite if p.get("plan")
            )
            lines.append(f"• 🚦 雷达门控: <b>{html.escape(str(gate))}</b>" + (f" | 今日精选: <code>{html.escape(picks_s)}</code>" if picks_s else ""))
        except Exception:
            pass

    # 3. User's OWN Positions (Strictly isolated!)
    if pos:
        lines.append("\n📌 <b>你的持仓追踪：</b>")
        for sym, pv in pos.items():
            q = qmap.get(sym)
            ent = float(pv.get("entry") or 0)
            pdir = pv.get("direction", "LONG")
            if q and q.get("price") and ent > 0:
                px = float(q["price"])
                pnl = ((px - ent) / ent * 100.0) if pdir == "LONG" else ((ent - px) / ent * 100.0)
                lines.append(f"• <b>{html.escape(sym)}</b> {pdir} @ <code>${ent:.2f}</code> → <code>${px:.2f}</code> ({pnl:+.2f}%)")
            else:
                lines.append(f"• <b>{html.escape(sym)}</b> {pdir} @ <code>${ent:.2f}</code>")

    # 4. User's OWN Watchlist (Strictly isolated!)
    if wl:
        lines.append("\n👀 <b>你的关注列表：</b>")
        for sym in wl:
            q = qmap.get(sym)
            if q and q.get("price"):
                lines.append(f"• <b>{html.escape(sym)}</b> <code>${q['price']:.2f}</code> ({q.get('chg_pct', 0):+.2f}% · {html.escape(str(q.get('session_zh', '')))})")
            else:
                lines.append(f"• <b>{html.escape(sym)}</b> 暂无实时价")
    else:
        lines.append("\n💡 你还未添加关注股，发 <code>/add NVDA TSLA</code> 即可每日自动追踪。")

    lines.append("\n发 <code>/scan</code> 看完整精选 | <code>/check 代码</code> 看7周期诊断 | <code>/brief off</code> 关闭早晚报")
    return "\n".join(lines)
