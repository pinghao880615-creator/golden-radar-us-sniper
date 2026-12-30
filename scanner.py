#!/usr/bin/env python3
"""
TD九转 + 主图黄金雷达 + 口径C+ 美股全主题多周期扫描与回测引擎
Zero-dependency pure Python 3 scanner using live Yahoo Finance RTH data & fundamentals.
"""
import concurrent.futures
import datetime
import http.cookiejar
import json
import math
import os
import statistics
import time
import urllib.parse
import urllib.request

try:
    import ledger_engine
except ImportError:
    ledger_engine = None

try:
    import orb_radar
except ImportError:
    orb_radar = None

try:
    import mtf_trend_engine
except ImportError:
    mtf_trend_engine = None

try:
    import skill_engines
except ImportError:
    skill_engines = None

# 严格覆盖用户指定的 11 大美股主题板块（~300 只核心标的 + 新上市热门 IPO）
SECTOR_UNIVERSE = {
    "Nasdaq 100": [
        "AMZN", "TSLA", "COST", "PEP", "LIN", "BKNG",
        "ABNB", "MELI", "SBUX", "MDLZ", "ADP", "CTAS", "MAR",
        "ORLY", "MNST", "CSX", "PCAR", "CPRT", "PAYX", "ROST", "ODFL", "FAST",
        "KDP", "AEP", "EXC", "XEL", "EA", "TTWO", "LULU",
        "BKR", "FANG", "CCEP", "KHC", "DLTR", "WBD", "CTSH", "VRSK",
        "PDD", "JD", "BIDU", "NTES", "CDW", "AXON", "DASH", "TTD",
    ],
    "AI / 算力": [
        "NVDA", "PLTR", "SMCI", "APP", "NBIS", "ALAB", "ANT", "CBRS", "CRWV",
        "APLD", "TEM", "AI", "SOUN", "BBAI", "PATH", "UPST", "SYM", "INOD",
        "RXRX", "SERV", "IONQ", "RGTI", "QBTS", "QUBT", "ARM",
    ],
    "科技综合": [
        "IBM", "ACN", "UBER", "SHOP", "FI", "FIS", "APH", "TEL", "KEYS",
        "TRMB", "ZBRA", "EPAM", "IT", "GDDY", "GEN", "AKAM", "FFIV", "TYL",
        "FICO", "TOST", "ADSK", "PTC",
    ],
    "半导体": [
        "AVGO", "AMD", "MU", "TSM", "ASML", "KLAC", "LRCX", "AMAT", "QCOM",
        "TXN", "ADI", "NXPI", "MCHP", "ON", "INTC", "MPWR", "MRVL", "TER",
        "SWKS", "CRDO", "RMBS", "SKHY", "SNPS", "CDNS", "GFS", "ENTG", "LSCC",
        "SLAB", "MTSI", "QRVO", "WOLF", "ACLS", "AMKR", "ONTO", "CAMT", "SITM",
    ],
    "硬体 / 光模块": [
        "AAPL", "DELL", "HPE", "HPQ", "ANET", "CSCO", "GLW", "COHR", "LITE",
        "CIEN", "AAOI", "VRT", "CLS", "FLEX", "JBL", "NTAP", "WDC", "STX",
        "PSTG", "SMTC", "FN", "LOGI", "GRMN", "SANM",
    ],
    "软体 / 云": [
        "MSFT", "ORCL", "CRM", "NOW", "ADBE", "INTU", "SNOW", "DDOG", "MDB",
        "WDAY", "TEAM", "FIG", "HUBS", "VEEV", "DT", "GTLB", "CFLT", "ESTC",
        "IOT", "MNDY", "DOCU", "TWLO", "U", "RBLX", "DUOL", "BILL", "PCOR",
        "BSY", "SAP", "ZM", "BOX", "ASAN",
    ],
    "通信 / 传媒": [
        "META", "GOOGL", "GOOG", "NFLX", "TMUS", "VZ", "T", "CMCSA", "DIS",
        "CHTR", "SPOT", "ROKU", "PINS", "SNAP", "RDDT", "FOXA", "LYV", "OMC",
    ],
    "核电 / 电力": [
        "CEG", "VST", "GEV", "NRG", "OKLO", "SMR", "NNE", "CCJ", "UEC",
        "UUUU", "NXE", "DNN", "LEU", "BWXT", "ETN", "PWR", "NEE", "SO",
        "DUK", "TLN", "BE", "FLNC",
    ],
    "医疗 / 生物科技": [
        "LLY", "NVO", "UNH", "ISRG", "ABBV", "JNJ", "MRK", "TMO", "DHR",
        "ABT", "SYK", "BSX", "AMGN", "GILD", "REGN", "VRTX", "AZN", "EW",
        "MDT", "ELV", "HCA", "IDXX", "DXCM", "GEHC", "PODD", "BIIB",
        "HIMS", "ALNY", "ARGX", "NTRA", "TMDX", "VKTX", "CRSP", "MRNA",
        "EXAS", "OSCR", "NBIX", "BMRN",
    ],
    "虚拟货币相关": [
        "COIN", "MSTR", "MARA", "RIOT", "CLSK", "HUT", "IREN", "CORZ", "CIFR",
        "WULF", "HOOD", "XYZ", "PYPL", "FIGR", "BTBT", "BTDR", "BITF", "HIVE",
        "BKKT", "CAN",
    ],
    "网络安全": [
        "CRWD", "PANW", "FTNT", "ZS", "NET", "OKTA", "S", "CHKP", "TENB",
        "QLYS", "CYBR", "VRNS", "RPD", "RDWR", "SAIL", "FSLY", "BB", "OSPN",
    ],
}

HIGH_VOL_SECTORS = {"AI / 算力", "半导体", "核电 / 电力", "虚拟货币相关"}
HIGH_VOL_TICKERS = {
    "SMCI", "MSTR", "MARA", "RIOT", "CLSK", "WULF", "IREN", "COIN", "OKLO",
    "SMR", "PLTR", "APP", "TSLA", "NVDA", "MU", "AMD", "NBIS", "ANT", "CBRS",
    "CRWV", "APLD", "AAOI", "FIGR", "FIG", "SKHY", "TEM", "IONQ", "RGTI",
    "QBTS", "SOUN", "NNE", "CORZ", "CIFR", "ALAB", "CRDO",
    "HIMS", "VKTX", "TMDX", "CRSP", "NTRA", "MRNA", "OSCR",
}

SYMBOL_TO_SECTOR = {}
ALL_SYMBOLS = []
for sec, syms in SECTOR_UNIVERSE.items():
    for s in syms:
        if s not in SYMBOL_TO_SECTOR:
            SYMBOL_TO_SECTOR[s] = sec
            ALL_SYMBOLS.append(s)


def make_yahoo_opener():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36")]
    crumb = ""
    try:
        try:
            opener.open("https://fc.yahoo.com", timeout=6)
        except Exception:
            pass
        crumb = opener.open("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=6).read().decode().strip()
    except Exception:
        crumb = ""
    return opener, crumb


def fetch_chart(symbol, range_str="1y", interval="1d"):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range={range_str}&interval={interval}&includePrePost=false"
    for attempt in range(2):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = json.loads(resp.read().decode())
            res = raw["chart"]["result"][0]
            meta = res.get("meta", {})
            ts = res.get("timestamp", []) or []
            q = res["indicators"]["quote"][0]
            opens = q.get("open", [])
            highs = q.get("high", [])
            lows = q.get("low", [])
            closes = q.get("close", [])
            vols = q.get("volume", [])
            bars = []
            for i in range(len(ts)):
                o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
                if o is None or h is None or l is None or c is None:
                    continue
                bars.append({
                    "t": ts[i],
                    "d": datetime.datetime.fromtimestamp(ts[i], tz=datetime.timezone.utc).strftime("%Y-%m-%d" if interval == "1d" else "%m-%d %H:%M"),
                    "o": round(float(o), 4),
                    "h": round(float(h), 4),
                    "l": round(float(l), 4),
                    "c": round(float(c), 4),
                    "v": int(v or 0),
                })
            return {"symbol": symbol, "meta": meta, "bars": bars}
        except Exception as e:
            if attempt == 0:
                time.sleep(0.5)
                continue
            return {"symbol": symbol, "error": str(e), "bars": [], "meta": {}}


SEC_HEADERS = {"User-Agent": "GoldenRadarQuantSuite research@goldenradar.local"}
_SEC_CIK_CACHE = None


def get_sec_cik_map():
    global _SEC_CIK_CACHE
    if _SEC_CIK_CACHE is not None:
        return _SEC_CIK_CACHE
    try:
        req = urllib.request.Request("https://www.sec.gov/files/company_tickers.json", headers=SEC_HEADERS)
        raw = json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        _SEC_CIK_CACHE = {
            v["ticker"].upper(): (str(v["cik_str"]).zfill(10), v.get("title", v["ticker"]))
            for v in raw.values()
        }
    except Exception:
        _SEC_CIK_CACHE = {}
    return _SEC_CIK_CACHE


def fetch_sec_fundamentals(symbol):
    """Official SEC EDGAR 10-K/10-Q CompanyFacts real-time fundamentals."""
    cik_map = get_sec_cik_map()
    entry = cik_map.get(symbol.upper())
    if not entry:
        return {}
    cik, title = entry
    try:
        req = urllib.request.Request(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", headers=SEC_HEADERS)
        facts = json.loads(urllib.request.urlopen(req, timeout=10).read().decode()).get("facts", {}).get("us-gaap", {})

        def latest_val(tags):
            for tag in tags:
                if tag not in facts:
                    continue
                units = facts[tag].get("units", {})
                arr = units.get("USD") or (list(units.values())[0] if units else [])
                valid = [x for x in arr if x.get("val") is not None and x.get("form") in ("10-K", "10-Q")]
                if not valid:
                    valid = [x for x in arr if x.get("val") is not None]
                if valid:
                    valid.sort(key=lambda x: (x.get("end", ""), x.get("filed", "")))
                    return float(valid[-1]["val"])
            return None

        def rev_yoy(tags):
            for tag in tags:
                if tag not in facts:
                    continue
                arr = facts[tag].get("units", {}).get("USD", [])
                # Compare latest 10-K/10-Q revenue vs ~1 year prior
                valid = [x for x in arr if x.get("val") is not None and x.get("form") in ("10-K", "10-Q") and x.get("end")]
                if len(valid) >= 2:
                    valid.sort(key=lambda x: x["end"])
                    latest = valid[-1]
                    l_end = latest["end"]
                    l_yr = int(l_end[:4])
                    l_mo = l_end[5:7]
                    prev = [x for x in valid if x["end"].startswith(f"{l_yr-1}-{l_mo}")]
                    if prev and prev[-1]["val"] > 0:
                        return (float(latest["val"]) - float(prev[-1]["val"])) / float(prev[-1]["val"])
            return None

        debt = latest_val(["LongTermDebt", "LongTermDebtNoncurrent", "DebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligations"])
        cash = latest_val(["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsAndShortTermInvestments"])
        ocf = latest_val(["NetCashProvidedByUsedInOperatingActivities"])
        capex = latest_val(["PaymentsToAcquirePropertyPlantAndEquipment", "CapitalExpendituresIncurredButNotYetPaid"])
        fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None) else ocf
        op_inc = latest_val(["OperatingIncomeLoss"])
        net_inc = latest_val(["NetIncomeLoss"])
        rev = latest_val(["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"])
        equity = latest_val(["StockholdersEquity"])

        op_margin = (op_inc / rev) if (op_inc is not None and rev and rev > 0) else None
        profit_margin = (net_inc / rev) if (net_inc is not None and rev and rev > 0) else None
        dte = (debt / equity * 100.0) if (debt is not None and equity and equity > 0) else None
        rg = rev_yoy(["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"])

        return {
            "name": title.title() if title.isupper() else title,
            "total_debt": debt,
            "total_cash": cash,
            "debt_to_equity": dte,
            "fcf": fcf,
            "ocf": ocf,
            "rev_growth": rg,
            "earnings_growth": None,
            "op_margin": op_margin,
            "profit_margin": profit_margin,
            "ebitda": None,
            "forward_pe": None,
            "ps_ratio": None,
            "next_earnings_ts": None,
            "source": "SEC EDGAR 10-K/10-Q",
        }
    except Exception:
        return {}


def fetch_fundamentals(symbol, opener, crumb):
    if crumb:
        url = (
            f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(symbol)}"
            f"?modules=financialData,defaultKeyStatistics,calendarEvents,summaryDetail,price,earningsHistory,majorHoldersBreakdown,insiderTransactions&crumb={urllib.parse.quote(crumb)}"
        )
        for attempt in range(2):
            try:
                data = json.loads(opener.open(url, timeout=8).read().decode())
                res = data["quoteSummary"]["result"][0]
                fd = res.get("financialData", {}) or {}
                ks = res.get("defaultKeyStatistics", {}) or {}
                sd = res.get("summaryDetail", {}) or {}
                ce = res.get("calendarEvents", {}) or {}
                pr = res.get("price", {}) or {}
                eh = (res.get("earningsHistory") or {}).get("history") or []
                mhb = res.get("majorHoldersBreakdown", {}) or {}
                itx = (res.get("insiderTransactions") or {}).get("transactions") or []

                def rv(d, k):
                    v = d.get(k)
                    if isinstance(v, dict):
                        return v.get("raw")
                    return None

                earnings_dates = ce.get("earnings", {}).get("earningsDate", []) or []
                next_earnings_ts = earnings_dates[0].get("raw") if earnings_dates and isinstance(earnings_dates[0], dict) else None

                eh_parsed = []
                for q in eh:
                    eh_parsed.append({
                        "quarter": (q.get("quarter") or {}).get("fmt", "-"),
                        "actual": rv(q, "epsActual"),
                        "estimate": rv(q, "epsEstimate"),
                        "surprise_pct": rv(q, "surprisePercent"),
                    })

                ins_parsed = []
                for tx in itx[:12]:
                    ins_parsed.append({
                        "date": (tx.get("startDate") or {}).get("fmt", ""),
                        "text": tx.get("transactionText") or "",
                        "shares": rv(tx, "shares"),
                    })

                return {
                    "name": pr.get("shortName") or pr.get("longName") or symbol,
                    "market_cap": rv(pr, "marketCap"),
                    "total_debt": rv(fd, "totalDebt"),
                    "total_cash": rv(fd, "totalCash"),
                    "debt_to_equity": rv(fd, "debtToEquity"),
                    "fcf": rv(fd, "freeCashflow"),
                    "ocf": rv(fd, "operatingCashflow"),
                    "rev_growth": rv(fd, "revenueGrowth"),
                    "earnings_growth": rv(fd, "earningsGrowth"),
                    "op_margin": rv(fd, "operatingMargins"),
                    "profit_margin": rv(fd, "profitMargins"),
                    "ebitda": rv(fd, "ebitda"),
                    "forward_pe": rv(ks, "forwardPE") or rv(sd, "forwardPE"),
                    "ps_ratio": rv(sd, "priceToSalesTrailing12Months"),
                    "next_earnings_ts": next_earnings_ts,
                    "earnings_history": eh_parsed,
                    "inst_pct": rv(mhb, "institutionsPercentHeld"),
                    "insider_pct": rv(mhb, "insidersPercentHeld"),
                    "inst_count": rv(mhb, "institutionsCount"),
                    "insider_txns": ins_parsed,
                    "source": "Yahoo Finance",
                }
            except Exception:
                time.sleep(0.3)
    # Authoritative fallback: Official SEC EDGAR 10-K/10-Q API
    return fetch_sec_fundamentals(symbol)


# --- Technical Indicator Helpers (Exact Golden_Sniper_Pro Pine Script v6 Logic) ---

def sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    valid = 0
    for i, v in enumerate(vals):
        if v is not None:
            s += v
            valid += 1
        if i >= n:
            old = vals[i - n]
            if old is not None:
                s -= old
                valid -= 1
        if i >= n - 1 and valid == n:
            out[i] = s / n
    return out


def ema(vals, n):
    out = [None] * len(vals)
    k = 2.0 / (n + 1.0)
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        if prev is None:
            prev = v
        else:
            prev = v * k + prev * (1.0 - k)
        out[i] = prev
    return out


def rsi_series(vals, n=14):
    out = [None] * len(vals)
    gains = []
    losses = []
    avg_g = None
    avg_l = None
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        if prev is None:
            prev = v
            continue
        diff = v - prev
        prev = v
        g = max(diff, 0.0)
        l = max(-diff, 0.0)
        if avg_g is None:
            gains.append(g)
            losses.append(l)
            if len(gains) == n:
                avg_g = sum(gains) / n
                avg_l = sum(losses) / n
                rs = (avg_g / avg_l) if avg_l > 0 else 100.0
                out[i] = 100.0 - (100.0 / (1.0 + rs))
        else:
            avg_g = (avg_g * (n - 1) + g) / n
            avg_l = (avg_l * (n - 1) + l) / n
            rs = (avg_g / avg_l) if avg_l > 0 else 100.0
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def atr_series(bars, n=14):
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b["h"] - b["l"])
        else:
            pc = bars[i - 1]["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
    return sma(trs, n)


def compute_golden_radar(bars):
    """Exact Pine Script Golden_Sniper_Pro implementation."""
    n = len(bars)
    if n < 12:
        return None
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    closes = [b["c"] for b in bars]
    vols = [b["v"] for b in bars]

    # A. SKSD (14, 3, 3, 3)
    raw_k = [None] * n
    for i in range(13, n):
        hh = max(highs[i - 13 : i + 1])
        ll = min(lows[i - 13 : i + 1])
        raw_k[i] = 0.0 if hh == ll else 100.0 * (closes[i] - ll) / (hh - ll)
    k_line = sma(raw_k, 3)
    sk = sma(k_line, 3)
    sd = sma(sk, 3)

    sksd_gold = [False] * n
    sksd_death = [False] * n
    for i in range(1, n):
        if sk[i] is not None and sd[i] is not None and sk[i - 1] is not None and sd[i - 1] is not None:
            if sk[i - 1] <= sd[i - 1] and sk[i] > sd[i] and sk[i] < 20:
                sksd_gold[i] = True
            if sk[i - 1] >= sd[i - 1] and sk[i] < sd[i] and sk[i] > 80:
                sksd_death[i] = True

    # B. GVR / Volume Filter (vol > sma(vol, 20) * 1.5)
    vol_ma20 = sma(vols, 20)
    rvol = [round(vols[i] / vol_ma20[i], 2) if (vol_ma20[i] and vol_ma20[i] > 0) else 1.0 for i in range(n)]
    gvr_ok = [vols[i] > vol_ma20[i] * 1.5 if (vol_ma20[i] and vol_ma20[i] > 0) else False for i in range(n)]

    # C. TD Sequential (TD 1..9)
    buy_cnt = [0] * n
    sell_cnt = [0] * n
    bc = 0
    sc = 0
    for i in range(n):
        if i >= 4 and closes[i] < closes[i - 4]:
            bc = bc + 1 if bc < 9 else 1
        else:
            bc = 0
        if i >= 4 and closes[i] > closes[i - 4]:
            sc = sc + 1 if sc < 9 else 1
        else:
            sc = 0
        buy_cnt[i] = bc
        sell_cnt[i] = sc

    # D. MAs (EMA20, SMA50, SMA150)
    ema20 = ema(closes, 20)
    ma50 = sma(closes, 50)
    ma150 = sma(closes, 150)

    # E. RSMACD = RSI(EMA12 - EMA26, 14)
    ema12 = ema(closes, 12)
    ema26 = ema(closes, 26)
    macd_line = [(ema12[i] - ema26[i]) if (ema12[i] is not None and ema26[i] is not None) else None for i in range(n)]
    rsmacd = rsi_series(macd_line, 14)

    # F. ATR14
    atr14 = atr_series(bars, 14)

    # G. SOP Dynamic Lock Lines
    key_buy_high = [None] * n
    key_buy_low = [None] * n
    key_sell_high = [None] * n
    key_sell_low = [None] * n
    buy_signals = [False] * n
    sell_signals = [False] * n

    kbh = kbl = ksh = ksl = None
    b_act = s_act = False
    for i in range(1, n):
        is_up = (ma50[i] is not None and ma150[i] is not None and ma50[i] > ma150[i])
        rs_ok = (rsmacd[i] is not None and rsmacd[i] > 50)
        b_trig = (buy_cnt[i] == 1 or sksd_gold[i])
        s_trig = (sell_cnt[i] == 9 or sksd_death[i])

        if b_trig and gvr_ok[i] and is_up and rs_ok:
            kbh = highs[i]
            kbl = lows[i]
            b_act = True

        if b_act and kbh is not None:
            if closes[i - 1] <= kbh and closes[i] > kbh:
                buy_signals[i] = True
                b_act = False
            elif closes[i - 1] >= kbl and closes[i] < kbl:
                b_act = False

        if s_trig:
            ksh = highs[i]
            ksl = lows[i]
            s_act = True

        if s_act and ksl is not None:
            if closes[i - 1] >= ksl and closes[i] < ksl:
                sell_signals[i] = True
                s_act = False
            elif closes[i - 1] <= ksh and closes[i] > ksh:
                s_act = False

        key_buy_high[i] = kbh if b_act else None
        key_buy_low[i] = kbl if b_act else None
        key_sell_high[i] = ksh if s_act else None
        key_sell_low[i] = ksl if s_act else None

    return {
        "sk": sk,
        "sd": sd,
        "sksd_gold": sksd_gold,
        "sksd_death": sksd_death,
        "gvr_ok": gvr_ok,
        "rvol": rvol,
        "buy_cnt": buy_cnt,
        "sell_cnt": sell_cnt,
        "ema20": ema20,
        "ma50": ma50,
        "ma150": ma150,
        "rsmacd": rsmacd,
        "atr14": atr14,
        "key_buy_high": key_buy_high,
        "key_buy_low": key_buy_low,
        "key_sell_high": key_sell_high,
        "key_sell_low": key_sell_low,
        "buy_signals": buy_signals,
        "sell_signals": sell_signals,
    }


def eval_fund_weak(fund):
    """Short Dual-Verification: FUND_WEAK >= 2/4"""
    reasons = []
    score = 0
    if not fund:
        return 0, []

    debt = fund.get("total_debt") or 0
    cash = fund.get("total_cash") or 0
    net_debt = debt - cash
    dte = fund.get("debt_to_equity")
    ebitda = fund.get("ebitda")
    nd_ebitda = (net_debt / ebitda) if (ebitda and ebitda > 0) else None
    if (net_debt > 0 and ((dte is not None and dte > 90) or (nd_ebitda is not None and nd_ebitda > 2.5) or (debt > cash * 1.6 and debt > 5e8))):
        score += 1
        if nd_ebitda:
            reasons.append(f"净负债压力(NetDebt/EBITDA {nd_ebitda:.1f}x)")
        elif dte:
            reasons.append(f"高杠杆负债(D/E {dte:.0f}%)")
        else:
            reasons.append("净负债高于现金储备")

    fcf = fund.get("fcf")
    ocf = fund.get("ocf")
    if (fcf is not None and fcf < 0) or (ocf is not None and ocf < 0):
        score += 1
        if fcf is not None and fcf < 0:
            reasons.append(f"自由现金流为负({fcf/1e9:.2f}B)")
        else:
            reasons.append("经营现金流转负")

    op_m = fund.get("op_margin")
    pr_m = fund.get("profit_margin")
    if (op_m is not None and op_m < 0.06) or (pr_m is not None and pr_m < -0.02 and (op_m is None or op_m < 0.12)):
        score += 1
        if op_m is not None and op_m < 0.06:
            reasons.append(f"盈利承压(营业利润率 {op_m*100:.1f}%)")
        else:
            reasons.append(f"净亏损承压(净利率 {(pr_m or 0)*100:.1f}%)")

    rg = fund.get("rev_growth")
    eg = fund.get("earnings_growth")
    fpe = fund.get("forward_pe")
    ps = fund.get("ps_ratio")
    high_growth_reasonable = (rg is not None and rg >= 0.25 and fpe is not None and 0 < fpe <= 28)
    if not high_growth_reasonable and (
        (rg is not None and rg < 0.05)
        or (eg is not None and eg < -0.05)
        or (fpe is not None and fpe > 35 and (rg is None or rg < 0.12))
        or (fpe is not None and fpe < 0)
        or (ps is not None and ps > 10 and (rg is None or rg < 0.18) and (pr_m is None or pr_m < 0.05))
    ):
        score += 1
        parts = []
        if rg is not None:
            parts.append(f"营收增速{rg*100:.1f}%")
        if eg is not None and eg < -0.05:
            parts.append(f"盈利增速{eg*100:.1f}%")
        if fpe is not None:
            parts.append(f"FwdPE {fpe:.1f}x")
        if ps is not None and ps > 10:
            parts.append(f"P/S {ps:.1f}x")
        reasons.append("估值与增速落差(" + "/".join(parts) + ")")

    return score, reasons


def check_earnings_within_5d(fund):
    ts = fund.get("next_earnings_ts") if fund else None
    if not ts:
        return False, None
    now_ts = time.time()
    diff_days = (ts - now_ts) / 86400.0
    dt_str = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
    return (-1 <= diff_days <= 7), dt_str


def build_c_plus_plan(
    direction, price, trigger, raw_sl, atr14, ema20_30m, atr_30m, risk_gate, is_high_vol,
    bars=None, opt_info=None,
):
    """
    Build 100% honest, zero-inflation, structure-anchored 口径 C+ Pro execution levels.
    NEVER fabricates or artificially floors TP1% — every target is anchored to real chart
    resistance/support (20D/60D swing, Bollinger Band, Options Call/Put Wall) and bounded
    by realistic 1.85x ATR(14) reach. Picks whose honest TP1 < 3.5% are rejected by P1 gate!
    """
    atr = atr14 if (atr14 and atr14 > 0) else (trigger * 0.025)
    # Real structural stop-loss: anchored on raw_sl (Key Box / recent swing) within [0.85*ATR, 1.75*ATR]
    min_r = max(trigger * 0.015, atr * 0.85)
    max_r = min(trigger * 0.065, max(min_r, atr * 1.75))

    # Extract real structural chart levels from strictly causal past bars (zero lookahead)
    hi20 = lo20 = hi60 = lo60 = bb_up = bb_lo = None
    if bars and len(bars) >= 20:
        w20 = bars[-20:]
        hi20 = max(b["h"] for b in w20)
        lo20 = min(b["l"] for b in w20)
        c20 = [b["c"] for b in w20]
        m20 = sum(c20) / len(c20)
        sd20 = math.sqrt(sum((x - m20) ** 2 for x in c20) / len(c20))
        bb_up = m20 + 2.0 * sd20
        bb_lo = max(0.01, m20 - 2.0 * sd20)
        w60 = bars[-min(60, len(bars)):]
        hi60 = max(b["h"] for b in w60)
        lo60 = min(b["l"] for b in w60)

    call_wall = (opt_info or {}).get("call_wall")
    put_wall = (opt_info or {}).get("put_wall")
    max_tp1_reach = 1.85 * atr   # Honest 2-5 trading day volatility reach cap (never fantasy-inflated!)
    max_tp2_reach = 3.30 * atr

    if direction == "LONG":
        dist = abs(trigger - raw_sl)
        r_val = max(min_r, min(max(dist, min_r), max_r))
        sl = round(trigger - r_val, 2)

        # Honest overhead structural targets strictly above trigger
        cands = []
        if call_wall and call_wall > trigger * 1.012:
            cands.append((call_wall * 0.995, f"期权 Call Wall 阻力 (${call_wall:.2f})", f"Options Call Wall (${call_wall:.2f})"))
        if hi20 and hi20 > trigger * 1.015:
            cands.append((hi20, f"20日波段前高阻力 (${hi20:.2f})", f"20D Swing High (${hi20:.2f})"))
        if bb_up and bb_up > trigger * 1.015:
            cands.append((bb_up, f"布林带上轨 2σ (${bb_up:.2f})", f"20D BB Upper (${bb_up:.2f})"))
        if hi60 and hi60 > trigger * 1.025:
            cands.append((hi60, f"60日结构前高 (${hi60:.2f})", f"60D Structural High (${hi60:.2f})"))

        # Respect nearest real resistance if within realistic ATR reach; never shoot past an overhead wall!
        near_cands = [x for x in cands if (x[0] - trigger) <= max_tp1_reach]
        if near_cands:
            # Prefer a barrier that still allows >= 0.85*ATR room; if Call Wall is very close, respect it honestly!
            cw_near = [x for x in near_cands if "Call Wall" in x[1]]
            if cw_near:
                tp1_raw, tp1_basis_zh, tp1_basis_en = cw_near[0]
            else:
                roomy = [x for x in near_cands if (x[0] - trigger) >= 0.95 * atr]
                chosen = min(roomy, key=lambda x: x[0]) if roomy else min(near_cands, key=lambda x: x[0])
                tp1_raw, tp1_basis_zh, tp1_basis_en = chosen
        else:
            # Blue-sky breakout above 20D/60D highs or distant resistance -> realistic 1.35x ATR(14) expansion
            tp1_raw = trigger + 1.35 * atr
            tp1_basis_zh = f"上方无近端阻力 · 1.35×ATR14 真实波幅 (ATR=${atr:.2f})"
            tp1_basis_en = f"Clear overhead room · 1.35×ATR14 expansion (ATR=${atr:.2f})"

        tp1 = round(tp1_raw, 2)
        tp1_dist = max(0.01, tp1 - trigger)

        # Honest TP2: next higher 60D structural resistance or 2.55x ATR14 (capped at 3.3x ATR14)
        tp2_raw = trigger + min(max_tp2_reach, max(tp1_dist * 1.75, 2.55 * atr))
        tp2_basis_zh = f"2.55×ATR14 主升波段延伸"
        tp2_basis_en = f"2.55×ATR14 swing extension"
        if hi60 and (hi60 - trigger) >= tp1_dist * 1.35 and (hi60 - trigger) <= max_tp2_reach:
            tp2_raw = hi60
            tp2_basis_zh = f"60日大箱体前高 (${hi60:.2f})"
            tp2_basis_en = f"60D Major High (${hi60:.2f})"
        tp2 = round(tp2_raw, 2)

        breathe_sl = round(trigger - 0.25 * r_val, 2)
        lock_trig = round(trigger + max(1.40 * r_val, tp1_dist * 1.20), 2)
        lock_sl = round(trigger + 0.25 * r_val, 2)
        left_low = round(sl * 1.005, 2)
        left_high = round(min(price, trigger) * 0.996, 2)
        if left_low > left_high:
            left_low, left_high = round(sl, 2), round(trigger * 0.995, 2)
    else:
        dist = abs(raw_sl - trigger)
        r_val = max(min_r, min(max(dist, min_r), max_r))
        sl = round(trigger + r_val, 2)

        cands = []
        if put_wall and put_wall < trigger * 0.988:
            cands.append((put_wall * 1.005, f"期权 Put Wall 支撑 (${put_wall:.2f})", f"Options Put Wall (${put_wall:.2f})"))
        if lo20 and lo20 < trigger * 0.985:
            cands.append((lo20, f"20日波段前低支撑 (${lo20:.2f})", f"20D Swing Low (${lo20:.2f})"))
        if bb_lo and bb_lo < trigger * 0.985:
            cands.append((bb_lo, f"布林带下轨 2σ (${bb_lo:.2f})", f"20D BB Lower (${bb_lo:.2f})"))
        if lo60 and lo60 < trigger * 0.975:
            cands.append((lo60, f"60日结构前低 (${lo60:.2f})", f"60D Structural Low (${lo60:.2f})"))

        near_cands = [x for x in cands if (trigger - x[0]) <= max_tp1_reach]
        if near_cands:
            pw_near = [x for x in near_cands if "Put Wall" in x[1]]
            if pw_near:
                tp1_raw, tp1_basis_zh, tp1_basis_en = pw_near[0]
            else:
                roomy = [x for x in near_cands if (trigger - x[0]) >= 0.95 * atr]
                chosen = max(roomy, key=lambda x: x[0]) if roomy else max(near_cands, key=lambda x: x[0])
                tp1_raw, tp1_basis_zh, tp1_basis_en = chosen
        else:
            tp1_raw = max(0.01, trigger - 1.35 * atr)
            tp1_basis_zh = f"下方无近端支撑 · 1.35×ATR14 真实跌势波幅 (ATR=${atr:.2f})"
            tp1_basis_en = f"Clear downside room · 1.35×ATR14 drop (ATR=${atr:.2f})"

        tp1 = round(max(0.01, tp1_raw), 2)
        tp1_dist = max(0.01, trigger - tp1)

        tp2_raw = max(0.01, trigger - min(max_tp2_reach, max(tp1_dist * 1.75, 2.55 * atr)))
        tp2_basis_zh = f"2.55×ATR14 主跌波段延伸"
        tp2_basis_en = f"2.55×ATR14 downside extension"
        if lo60 and (trigger - lo60) >= tp1_dist * 1.35 and (trigger - lo60) <= max_tp2_reach:
            tp2_raw = lo60
            tp2_basis_zh = f"60日大箱体前低 (${lo60:.2f})"
            tp2_basis_en = f"60D Major Low (${lo60:.2f})"
        tp2 = round(max(0.01, tp2_raw), 2)

        breathe_sl = round(trigger + 0.25 * r_val, 2)
        lock_trig = round(max(0.01, trigger - max(1.40 * r_val, tp1_dist * 1.20)), 2)
        lock_sl = round(max(0.01, trigger - 0.25 * r_val), 2)
        left_low = round(max(price, trigger) * 1.004, 2)
        left_high = round(sl * 0.995, 2)
        if left_low > left_high:
            left_low, left_high = round(trigger * 1.005, 2), round(sl, 2)

    risk_pct = round((r_val / trigger) * 100, 2) if trigger > 0 else 0.0
    tp1_pct = round((abs(tp1 - trigger) / trigger) * 100, 2) if trigger > 0 else 0.0
    tp2_pct = round((abs(tp2 - trigger) / trigger) * 100, 2) if trigger > 0 else 0.0
    rr_tp1 = round(abs(tp1 - trigger) / r_val, 2) if r_val > 0 else 0.0
    atr_mult_tp1 = round(abs(tp1 - trigger) / atr, 2) if atr > 0 else 0.0

    # Market Risk Gate Dynamic Position Sizing Multiplier
    if risk_gate == "RED":
        pos_mult = 0.35 if direction == "LONG" else (0.55 if is_high_vol else 0.65)
    elif risk_gate == "YELLOW":
        pos_mult = (0.60 if is_high_vol else 0.75) if direction == "LONG" else 0.45
    else:
        pos_mult = (0.75 if is_high_vol else 1.00) if direction == "LONG" else 0.35

    return {
        "left_zone": f"${left_low:.2f} – ${left_high:.2f}",
        "trigger": round(trigger, 2),
        "sl": sl,
        "risk_pct": risk_pct,
        "tp1": tp1,
        "tp1_pct": tp1_pct,
        "tp1_basis_zh": tp1_basis_zh,
        "tp1_basis_en": tp1_basis_en,
        "rr_tp1": rr_tp1,
        "atr_mult_tp1": atr_mult_tp1,
        "breathe_sl": breathe_sl,
        "lock_trig": lock_trig,
        "lock_sl": lock_sl,
        "tp2": tp2,
        "tp2_pct": tp2_pct,
        "tp2_basis_zh": tp2_basis_zh,
        "tp2_basis_en": tp2_basis_en,
        "pos_mult": pos_mult,
        "ema20_30m": round(ema20_30m, 2) if ema20_30m else None,
        "atr_30m": round(atr_30m, 2) if atr_30m else None,
    }


def run_backtest_comparison(all_daily_data):
    """
    Causal 90-day backtest on the scanned 10-sector universe comparing:
    - 口径 B: Bare 5-day directional hold (no SL, no trigger filter)
    - 口径 C: Right-side trigger + TP1(1.0R) sell 50% & 0% BE + TP2(2.2R)
    - 口径 C+: Vol/body anti-wick gate + 0.9R sell 40% & -0.3R breathe SL + 1.4R lock +0.2R + TP2(2.2R) sell 35% + 25% EMA20/ATR tail
    """
    b_pnls = []
    c_pnls = []
    cp_pnls = []
    cp_long_pnls = []
    cp_short_pnls = []
    tail_wins = 0
    breathe_saved = 0
    fee = 0.08  # 0.08% round-trip slippage/commission

    for sym, obj in all_daily_data.items():
        bars = obj["bars"]
        ind = obj["ind"]
        if not ind or len(bars) < 170:
            continue
        start_idx = max(155, len(bars) - 95)
        end_idx = len(bars) - 10

        for i in range(start_idx, end_idx):
            c = bars[i]["c"]
            ma50 = ind["ma50"][i]
            ma150 = ind["ma150"][i]
            ema20 = ind["ema20"][i]
            atr = ind["atr14"][i]
            if not (ma50 and ma150 and ema20 and atr):
                continue

            # Candidate signals (Long L4 Stage2 pullback / TD1+SKSD; Short S5 Stage4 breakdown / S2 below 50MA)
            direction = None
            if c > ma50 > ma150 and (ind["buy_cnt"][i] in (1, 2) or ind["sksd_gold"][i] or (bars[i]["l"] <= ema20 * 1.01 and c > ema20)):
                # Zero reverse triangle check
                if not any(ind["sksd_death"][j] or ind["sell_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1)):
                    direction = "LONG"
            elif c < ma50 < ma150 and (ind["sell_cnt"][i] in (1, 2, 9) or ind["sksd_death"][i] or (bars[i]["h"] >= ema20 * 0.99 and c < ema20)):
                if not any(ind["sksd_gold"][j] or ind["buy_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1)):
                    direction = "SHORT"

            if not direction:
                continue

            # 口径 B: Bare 5-bar return from close[i]
            exit_b = bars[min(i + 5, len(bars) - 1)]["c"]
            ret_b = ((exit_b - c) / c * 100.0) if direction == "LONG" else ((c - exit_b) / c * 100.0)
            b_pnls.append(ret_b - fee)

            # Setup trigger and 1R
            trigger = bars[i]["h"] if direction == "LONG" else bars[i]["l"]
            r_val = max(trigger * 0.015, min(atr * 1.1, trigger * 0.042))
            sl = (trigger - r_val) if direction == "LONG" else (trigger + r_val)

            # Look ahead up to 3 bars for trigger
            trig_idx = None
            cp_ok = False
            for k in range(i + 1, min(i + 4, len(bars))):
                bk = bars[k]
                if direction == "LONG":
                    if bk["l"] <= sl:
                        break
                    if bk["h"] >= trigger and bk["o"] < trigger + 0.9 * r_val:
                        trig_idx = k
                        body_ratio = abs(bk["c"] - bk["o"]) / max(bk["h"] - bk["l"], 1e-6)
                        cp_ok = (ind["rvol"][k] >= 1.15) or (bk["c"] >= trigger and body_ratio >= 0.40)
                        break
                else:
                    if bk["h"] >= sl:
                        break
                    if bk["l"] <= trigger and bk["o"] > trigger - 0.9 * r_val:
                        trig_idx = k
                        body_ratio = abs(bk["c"] - bk["o"]) / max(bk["h"] - bk["l"], 1e-6)
                        cp_ok = (ind["rvol"][k] >= 1.15) or (bk["c"] <= trigger and body_ratio >= 0.40)
                        break

            if trig_idx is None:
                continue

            # Simulate 口径 C
            tp1_c = (trigger + 1.0 * r_val) if direction == "LONG" else (trigger - 1.0 * r_val)
            tp2_c = (trigger + 2.2 * r_val) if direction == "LONG" else (trigger - 2.2 * r_val)
            hit_tp1 = False
            pnl_c = None
            for k in range(trig_idx + 1, min(trig_idx + 14, len(bars))):
                bk = bars[k]
                if direction == "LONG":
                    if not hit_tp1:
                        if bk["l"] <= sl:
                            pnl_c = -(r_val / trigger) * 100.0
                            break
                        if bk["h"] >= tp1_c:
                            hit_tp1 = True
                    else:
                        if bk["l"] <= trigger:
                            pnl_c = 0.5 * (r_val / trigger) * 100.0
                            break
                        if bk["h"] >= tp2_c:
                            pnl_c = (0.5 * 1.0 + 0.5 * 2.2) * (r_val / trigger) * 100.0
                            break
                else:
                    if not hit_tp1:
                        if bk["h"] >= sl:
                            pnl_c = -(r_val / trigger) * 100.0
                            break
                        if bk["l"] <= tp1_c:
                            hit_tp1 = True
                    else:
                        if bk["h"] >= trigger:
                            pnl_c = 0.5 * (r_val / trigger) * 100.0
                            break
                        if bk["l"] <= tp2_c:
                            pnl_c = (0.5 * 1.0 + 0.5 * 2.2) * (r_val / trigger) * 100.0
                            break
            if pnl_c is None:
                last_c = bars[min(trig_idx + 13, len(bars) - 1)]["c"]
                rem = ((last_c - trigger) / trigger * 100.0) if direction == "LONG" else ((trigger - last_c) / trigger * 100.0)
                pnl_c = (0.5 * (r_val / trigger) * 100.0 + 0.5 * rem) if hit_tp1 else rem
            c_pnls.append(pnl_c - fee)

            # Simulate 口径 C+ (only if anti-wick filter passed)
            if not cp_ok:
                continue
            tp1_cp = (trigger + 0.90 * r_val) if direction == "LONG" else (trigger - 0.90 * r_val)
            breathe_sl = (trigger - 0.30 * r_val) if direction == "LONG" else (trigger + 0.30 * r_val)
            lock_trig = (trigger + 1.40 * r_val) if direction == "LONG" else (trigger - 1.40 * r_val)
            lock_sl = (trigger + 0.20 * r_val) if direction == "LONG" else (trigger - 0.20 * r_val)
            tp2_cp = (trigger + 2.20 * r_val) if direction == "LONG" else (trigger - 2.20 * r_val)

            stage = 0  # 0=init, 1=hit 0.9R (60% left, SL=-0.3R), 2=hit 1.4R (60% left, SL=+0.2R), 3=hit TP2 (25% tail)
            realized = 0.0
            rem_w = 1.0
            peak_p = trigger
            dipped_be = False
            pnl_cp = None

            for k in range(trig_idx + 1, min(trig_idx + 18, len(bars))):
                bk = bars[k]
                ek = ind["ema20"][k] or trigger
                ak = ind["atr14"][k] or r_val
                if direction == "LONG":
                    peak_p = max(peak_p, bk["h"])
                    if stage == 0:
                        if bk["l"] <= sl:
                            pnl_cp = -(r_val / trigger) * 100.0
                            break
                        if bk["h"] >= tp1_cp:
                            realized += 0.40 * (0.90 * r_val / trigger) * 100.0
                            rem_w = 0.60
                            stage = 1
                    elif stage == 1:
                        if bk["l"] <= trigger:
                            dipped_be = True
                        if bk["l"] <= breathe_sl:
                            pnl_cp = realized + rem_w * (-0.30 * r_val / trigger) * 100.0
                            break
                        if bk["h"] >= lock_trig:
                            if dipped_be:
                                breathe_saved += 1
                            stage = 2
                    elif stage == 2:
                        if bk["l"] <= lock_sl:
                            pnl_cp = realized + rem_w * (0.20 * r_val / trigger) * 100.0
                            break
                        if bk["h"] >= tp2_cp:
                            realized += 0.35 * (2.20 * r_val / trigger) * 100.0
                            rem_w = 0.25
                            stage = 3
                            tail_wins += 1
                    else:
                        trail_stop = max(ek, peak_p - 2.0 * ak)
                        if bk["c"] < trail_stop:
                            pnl_cp = realized + rem_w * ((bk["c"] - trigger) / trigger) * 100.0
                            break
                else:
                    peak_p = min(peak_p, bk["l"])
                    if stage == 0:
                        if bk["h"] >= sl:
                            pnl_cp = -(r_val / trigger) * 100.0
                            break
                        if bk["l"] <= tp1_cp:
                            realized += 0.40 * (0.90 * r_val / trigger) * 100.0
                            rem_w = 0.60
                            stage = 1
                    elif stage == 1:
                        if bk["h"] >= trigger:
                            dipped_be = True
                        if bk["h"] >= breathe_sl:
                            pnl_cp = realized + rem_w * (-0.30 * r_val / trigger) * 100.0
                            break
                        if bk["l"] <= lock_trig:
                            if dipped_be:
                                breathe_saved += 1
                            stage = 2
                    elif stage == 2:
                        if bk["h"] >= lock_sl:
                            pnl_cp = realized + rem_w * (0.20 * r_val / trigger) * 100.0
                            break
                        if bk["l"] <= tp2_cp:
                            realized += 0.35 * (2.20 * r_val / trigger) * 100.0
                            rem_w = 0.25
                            stage = 3
                            tail_wins += 1
                    else:
                        trail_stop = min(ek, peak_p + 2.0 * ak)
                        if bk["c"] > trail_stop:
                            pnl_cp = realized + rem_w * ((trigger - bk["c"]) / trigger) * 100.0
                            break

            if pnl_cp is None:
                last_c = bars[min(trig_idx + 17, len(bars) - 1)]["c"]
                rem = ((last_c - trigger) / trigger * 100.0) if direction == "LONG" else ((trigger - last_c) / trigger * 100.0)
                pnl_cp = realized + rem_w * rem
            net_cp = pnl_cp - fee
            cp_pnls.append(net_cp)
            if direction == "LONG":
                cp_long_pnls.append(net_cp)
            else:
                cp_short_pnls.append(net_cp)

    def summarize(arr):
        if not arr:
            return {"trades": 0, "win_rate": 0.0, "avg_pnl": 0.0, "pf": 0.0}
        wins = [x for x in arr if x > 0]
        losses = [-x for x in arr if x < 0]
        pf = round(sum(wins) / sum(losses), 2) if sum(losses) > 0 else 9.99
        return {
            "trades": len(arr),
            "win_rate": round(len(wins) / len(arr) * 100.0, 1),
            "avg_pnl": round(statistics.mean(arr), 2),
            "pf": pf,
        }

    return {
        "caliber_B": summarize(b_pnls),
        "caliber_C": summarize(c_pnls),
        "caliber_C_plus": summarize(cp_pnls),
        "cp_long": summarize(cp_long_pnls),
        "cp_short": summarize(cp_short_pnls),
        "tail_wins": tail_wins,
        "breathe_saved": breathe_saved,
    }


def main():
    t0 = time.time()
    print(f"[1/4] Fetching cross-market benchmarks & {len(ALL_SYMBOLS)} US stocks (1D RTH)...")
    benchmarks = ["SPY", "QQQ", "^VIX", "^TNX", "TLT", "DX-Y.NYB", "USDJPY=X", "BTC-USD", "^KLSE", "GC=F"]
    all_fetch = benchmarks + ALL_SYMBOLS

    daily_raw = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_chart, sym, "1y", "1d"): sym for sym in all_fetch}
        for f in concurrent.futures.as_completed(futs):
            res = f.result()
            if res["bars"]:
                daily_raw[res["symbol"]] = res

    # Compute indicators on all daily series (including newly listed IPOs >= 12 bars)
    daily_data = {}
    above_50_cnt = 0
    total_valid = 0
    for sym in ALL_SYMBOLS:
        if sym not in daily_raw or len(daily_raw[sym]["bars"]) < 12:
            continue
        bars = daily_raw[sym]["bars"]
        ind = compute_golden_radar(bars)
        daily_data[sym] = {"bars": bars, "ind": ind, "meta": daily_raw[sym]["meta"]}
        ref_ma = ind["ma50"][-1] if (ind and ind["ma50"][-1] is not None) else (ind["ema20"][-1] if ind else None)
        if ref_ma is not None:
            total_valid += 1
            if bars[-1]["c"] > ref_ma:
                above_50_cnt += 1

    # Market Risk Gate
    spy_bars = daily_raw.get("SPY", {}).get("bars", [])
    qqq_bars = daily_raw.get("QQQ", {}).get("bars", [])
    vix_bars = daily_raw.get("^VIX", {}).get("bars", [])
    tnx_bars = daily_raw.get("^TNX", {}).get("bars", [])

    spy_px = spy_bars[-1]["c"] if spy_bars else 0
    spy_chg = round((spy_bars[-1]["c"] / spy_bars[-2]["c"] - 1) * 100, 2) if len(spy_bars) >= 2 else 0
    spy_ma50 = statistics.mean([b["c"] for b in spy_bars[-50:]]) if len(spy_bars) >= 50 else spy_px
    qqq_px = qqq_bars[-1]["c"] if qqq_bars else 0
    qqq_chg = round((qqq_bars[-1]["c"] / qqq_bars[-2]["c"] - 1) * 100, 2) if len(qqq_bars) >= 2 else 0
    vix_px = vix_bars[-1]["c"] if vix_bars else 20.0
    vix_chg = round((vix_bars[-1]["c"] / vix_bars[-2]["c"] - 1) * 100, 2) if len(vix_bars) >= 2 else 0
    tnx_px = tnx_bars[-1]["c"] if tnx_bars else 4.5
    breadth_pct = round(above_50_cnt / max(total_valid, 1) * 100.0, 1)

    spy_ema10 = ema([b["c"] for b in spy_bars], 10)[-1] if len(spy_bars) >= 10 else spy_px
    spy_ema20 = ema([b["c"] for b in spy_bars], 20)[-1] if len(spy_bars) >= 20 else spy_px
    qqq_ema20 = ema([b["c"] for b in qqq_bars], 20)[-1] if len(qqq_bars) >= 20 else qqq_px
    vix_sma5 = statistics.mean([b["c"] for b in vix_bars[-5:]]) if len(vix_bars) >= 5 else vix_px
    mkt_recovering = (spy_px > spy_ema10) and (vix_px < vix_sma5 or vix_chg < -2.0)

    # Oliver Kell 20 EMA Index Cycle Filter
    if spy_px > spy_ema20 and qqq_px > qqq_ema20:
        kell_mkt_state = "BULL"
        kell_mkt_zh = f"🟢 Kell 20EMA门控：SPY(${spy_ema20:.1f}) & QQQ(${qqq_ema20:.1f}) 均站上 20EMA，允许正常波段进攻"
    elif spy_px < spy_ema20 and qqq_px < qqq_ema20:
        kell_mkt_state = "CORRECTION"
        kell_mkt_zh = f"🔴 Kell 20EMA门控：SPY & QQQ 双双跌破 20EMA，进入调整期（多单总仓位≤30%或顺势做空）"
    else:
        kell_mkt_state = "MIXED"
        kell_mkt_zh = f"🟡 Kell 20EMA门控：SPY(${spy_ema20:.1f}) 与 QQQ(${qqq_ema20:.1f}) 20EMA 分化，轻仓精选强共振股"

    if spy_px > spy_ma50 and vix_px < 19.5 and breadth_pct >= 52:
        risk_gate = "GREEN"
        gate_label = "绿色顺势多头 (标准仓位 / 主攻 4%–12% 大波段做多)"
        gate_zh = "大盘站稳均线且恐慌指数温和，允许按标准 1.0x 仓位主攻超卖回踩企稳与弹性科技龙头做多（TP1 ≥ 4%–6%，TP2 8%–14%）。"
    elif mkt_recovering or (vix_px < 23.0 and spy_px > spy_ema10):
        risk_gate = "YELLOW"
        gate_label = "黄色反弹修复 (主攻高弹性回踩做多 / 慎做空)"
        gate_zh = "大盘站回短期均线且 VIX 回落，市场进入反弹修复期！此时切忌盲目追空：系统已自动切换为主攻高弹性回踩反转做多（0.60x–0.75x），做空仅保留少数反抽遇阻且财报双弱标的（0.45x轻仓）。"
    else:
        risk_gate = "RED"
        gate_label = "红色空头警戒 (严守防守 / 主攻遇阻反弹做空)"
        gate_zh = "大盘跌破短期均线且 VIX 偏高、宽度低迷。系统主攻 Stage 4 反抽 50MA/EMA20 遇阻的财报双弱做空（0.55x–0.65x），做多仅留极少数深度超卖企稳的 150MA 上方龙头（0.35x轻仓）。"

    # Cross-Market Regime Fusion (cross-market-regime) & Cross-Sectional PIT Alpha (alpha-zoo-backtester)
    cross_market = (
        skill_engines.compute_cross_market_regime(daily_raw, spy_px, spy_ma50, vix_px, tnx_px, breadth_pct)
        if skill_engines else {}
    )
    pit_alpha_map = (
        skill_engines.compute_pit_alpha_scores(daily_data, qqq_bars)
        if skill_engines else {}
    )

    print(f"[2/4] Market Risk Gate: {risk_gate} | Regime={cross_market.get('regime','-')} | SPY={spy_px:.2f} ({spy_chg:+.2f}%) | VIX={vix_px:.2f} | Breadth={breadth_pct}% | Scanned={len(daily_data)}")

    # Load historical ledger & adaptive sector/playbook weights before scoring
    ledger_obj = ledger_engine.load_ledger() if ledger_engine else {"entries": [], "adaptive_weights": {}, "playbook_weights": {}}
    if ledger_engine and ledger_obj.get("entries"):
        ledger_engine.update_and_analyze_ledger(ledger_obj)
    adaptive_weights = ledger_obj.get("adaptive_weights", {})
    playbook_weights = ledger_obj.get("playbook_weights", {})

    spy_ret5 = ((spy_bars[-1]["c"] / spy_bars[-6]["c"] - 1) * 100.0) if len(spy_bars) >= 6 else 0.0

    # Permanently exclude ultra-slow defensive utilities/staples that cannot deliver >=3.5-5% swings
    SLOW_TURTLES = {"DUK", "AEP", "SO", "EXC", "XEL", "NEE", "MDLZ", "PEP", "KHC", "KDP", "VZ", "T", "CMCSA", "CCEP", "LIN"}

    # Score every stock using empirically proven >=5% Swing Strategies (180-day backtest winners)
    long_cands = []
    short_cands = []

    for sym, obj in daily_data.items():
        if sym in SLOW_TURTLES:
            continue
        bars = obj["bars"]
        ind = obj["ind"]
        if not ind or len(bars) < 20:
            continue
        i = len(bars) - 1
        c = bars[i]["c"]
        o = bars[i]["o"]
        h = bars[i]["h"]
        l = bars[i]["l"]
        prev_c = bars[i - 1]["c"]
        chg_pct = round((c / prev_c - 1) * 100, 2)
        ema20 = ind["ema20"][i]
        ma50 = ind["ma50"][i] if ind["ma50"][i] is not None else ema20
        ma150 = ind["ma150"][i] if ind["ma150"][i] is not None else ma50
        rsmacd = ind["rsmacd"][i] or 50.0
        atr14 = ind["atr14"][i] or (c * 0.03)
        atr_pct = (atr14 / c) * 100.0
        rvol = ind["rvol"][i]
        sk = ind["sk"][i]
        rsi_arr = rsi_series([b["c"] for b in bars], 14)
        rsi14 = rsi_arr[-1] if rsi_arr and rsi_arr[-1] is not None else 50.0
        if ma50 is None or ma150 is None or ema20 is None:
            continue

        # >=4.5%-8%+ Big-Meat Swing Elasticity Filter: MUST have 2.6% <= ATR% <= 7.8% (eliminates 1-2% sluggish stocks!)
        if atr_pct < 2.6 or atr_pct > 7.8:
            continue

        ret5 = ((c / bars[max(0, i - 5)]["c"] - 1) * 100.0) if i >= 5 else 0.0
        rs_5d = ret5 - spy_ret5

        ma50_prev5 = (ind["ma50"][i - 5] if i >= 5 else None) or (ind["ema20"][i - 5] if i >= 5 else None) or ma50
        ma50_slope = (ma50 - ma50_prev5) / ma50_prev5 * 100

        is_ipo = ind["ma150"][i] is None
        if is_ipo:
            stage = "IPO 强势多头" if (c > ema20 and ma50_slope >= 0) else "IPO 破位转弱"
        elif c > ma50 and ma50 > ma150 and ma50_slope >= -0.3:
            stage = "Stage 2 主升"
        elif c < ma50 and ma50 < ma150 and ma50_slope <= 0.3:
            stage = "Stage 4 主跌"
        elif c < ma50 and ma50 >= ma150:
            stage = "Stage 3 转弱"
        else:
            stage = "Stage 1 筑底"

        has_red_tri_3 = any(ind["sksd_death"][j] or ind["sell_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1))
        has_blue_tri_3 = any(ind["sksd_gold"][j] or ind["buy_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1))
        sec_w = adaptive_weights.get(SYMBOL_TO_SECTOR.get(sym, ""), 1.0)
        is_green_bar = (c > o)
        is_red_bar = (c < o)

        mk_cur = skill_engines.compute_macd_kd_rebound(bars, ind) if skill_engines else None
        if mk_cur:
            obj["macd_kd"] = mk_cur

        # === PROVEN LONG CHAMPIONS (Buying Pullbacks / Oversold Reversals in 150MA Uptrends, NOT Chasing Tops!) ===
        # Avoid chasing stocks that are already overbought (RSI > 68) or >10% above EMA20
        dist_ema20 = (c - ema20) / ema20 * 100
        if not has_red_tri_3 and rsi14 <= 66 and dist_ema20 <= 8.0:
            l_score = 0
            playbook = None
            # Strategy MK1 (macd-kd-rebound-sniper): Red-bg KD<20 Oversold + Green/Blue Ball Key K Box Breakout
            if mk_cur and mk_cur.get("action") in ("BUY_CONFIRMED", "WAIT_BOX_BREAKOUT") and c >= ma150 * 0.90:
                l_score += 44 if mk_cur["action"] == "BUY_CONFIRMED" else 40
                playbook = "MK1 MACD+KD 关键K取箱抄底 (5%+波段)"
            elif c >= ma150 * 0.97:
                # Strategy A (ML4/ML2 Champion): Deep Oversold / SKSD<28 / TD>=4 Reversal above 150MA
                if (rsi14 <= 43 or (sk is not None and sk <= 28) or ind["buy_cnt"][i] >= 4 or ind["buy_cnt"][i - 1] >= 4) and is_green_bar:
                    l_score += 42
                    playbook = "ML4 超卖恐慌反转 (5%+大波段)"
                # Strategy B (ML3 Champion): Stage 2 Pullback into 50MA / EMA20 Support with Green Bounce
                elif ma50 > ma150 and (l <= ma50 * 1.025 or l <= ema20 * 1.015) and c >= ma50 * 0.99 and is_green_bar:
                    l_score += 38
                    playbook = "ML3 50MA/EMA20回踩承接 (5%+波段)"
                # Strategy C (V-Reversal Reclaim in YELLOW/GREEN): High-elasticity leader reclaiming EMA20 on volume
                elif risk_gate in ("YELLOW", "GREEN") and bars[i - 1]["c"] <= ema20 * 1.01 and c > ema20 and is_green_bar and chg_pct >= 1.2:
                    l_score += 36
                    playbook = "L2 放量收复EMA20反转 (5%+波段)"

            if playbook:
                if ind["buy_signals"][i] or ind["sksd_gold"][i]:
                    l_score += 18
                if rvol >= 1.15:
                    l_score += 12
                if ma50 > ma150:
                    l_score += 10
                if rs_5d >= 0.0:
                    l_score += 8
                if atr_pct >= 2.8:
                    l_score += 8  # Stronger >=5% swing capability
                pb_w = playbook_weights.get(playbook, 1.0)
                l_score = round(l_score * sec_w * pb_w, 1)
                if l_score >= 56:
                    long_cands.append((l_score, sym, playbook, stage))

        # === PROVEN SHORT CHAMPIONS (Selling Overbought Rallies into 50MA/EMA20 Resistance in Stage 4, NOT Chasing Bottoms!) ===
        # Avoid chasing deeply oversold stocks (RSI < 32) or shorting violent green surges (chg_pct > +2.0%)
        if not has_blue_tri_3 and c <= ma150 * 1.02 and ma50 <= ma150 * 1.01 and rsi14 >= 34 and chg_pct <= 2.0:
            s_score = 0
            playbook = None
            # Strategy A (MS3 Champion): Stage 4 Rally Kissing 50MA/EMA20 Resistance + Red Rejection Candle
            if (h >= ma50 * 0.975 or h >= ema20 * 0.985) and c < ma50 and is_red_bar:
                s_score += 42
                playbook = "MS3 反抽50MA/EMA20遇阻空 (5%+大波段)"
            # Strategy B (MS4 Champion): Stage 4 Multi-day Bounce Overbought (SKSD>68 or TD Sell>=4 or RSI>50) Fading
            elif (ind["sell_cnt"][i] >= 4 or (sk is not None and sk >= 68) or rsi14 >= 50) and c < ma150 and (is_red_bar or chg_pct < 0.5):
                s_score += 38
                playbook = "MS4 空头趋势超买反抽空 (5%+波段)"

            if playbook:
                if ind["sell_signals"][i] or ind["sksd_death"][i]:
                    s_score += 18
                if c < ema20:
                    s_score += 10
                if rvol >= 1.1:
                    s_score += 10
                if rs_5d <= -1.0:
                    s_score += 8
                if atr_pct >= 2.8:
                    s_score += 8
                pb_w = playbook_weights.get(playbook, 1.0)
                s_score = round(s_score * sec_w * pb_w, 1)
                if s_score >= 56:
                    short_cands.append((s_score, sym, playbook, stage))

    long_cands.sort(key=lambda x: x[0], reverse=True)
    short_cands.sort(key=lambda x: x[0], reverse=True)

    # Fetch Fundamentals, 30m Intraday, Options Chain (GEX/MaxPain) & SEC 8-K/Form 4 for top candidates
    top_long_syms = [x[1] for x in long_cands[:16]]
    top_short_syms = [x[1] for x in short_cands[:28]]
    inspect_syms = list(dict.fromkeys(top_long_syms + top_short_syms))

    print(f"[3/4] Fetching live fundamentals, 30m RTH, Options GEX & SEC 8-K/Form 4 for {len(inspect_syms)} candidates...")
    time.sleep(1.0)
    opener, crumb = make_yahoo_opener()
    if not crumb:
        time.sleep(1.5)
        opener, crumb = make_yahoo_opener()
    cik_map = get_sec_cik_map() if skill_engines else {}
    fund_map = {}
    intra_map = {}
    opt_map = {}
    event_map = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_fund = {ex.submit(fetch_fundamentals, s, opener, crumb): s for s in inspect_syms}
        f_30m = {ex.submit(fetch_chart, s, "15d", "30m"): s for s in inspect_syms}
        f_opt = (
            {ex.submit(skill_engines.fetch_options_gamma_flow, s, daily_data[s]["bars"][-1]["c"], opener, crumb, tnx_px / 100.0): s for s in inspect_syms}
            if skill_engines else {}
        )
        for f in concurrent.futures.as_completed(f_fund):
            fund_map[f_fund[f]] = f.result()
        for f in concurrent.futures.as_completed(f_30m):
            intra_map[f_30m[f]] = f.result()
        for f in concurrent.futures.as_completed(f_opt):
            opt_map[f_opt[f]] = f.result()

    # Run SEC EDGAR 8-K & Form 4 event radar politely (max_workers=2 to respect SEC rate limits)
    if skill_engines and inspect_syms:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_ev = {}
            for s in inspect_syms:
                e_soon, e_dt = check_earnings_within_5d(fund_map.get(s, {}))
                f_ev[ex.submit(skill_engines.fetch_sec_event_radar, s, cik_map, e_soon, e_dt)] = s
            for f in concurrent.futures.as_completed(f_ev):
                event_map[f_ev[f]] = f.result()

    # 100% Real 1-Year Causal Backtest per Playbook & per Stock (Zero Fabricated Win-Rate!)
    empirical_bt = (
        skill_engines.run_empirical_playbook_backtest(daily_data, SLOW_TURTLES, rsi_series, build_c_plus_plan)
        if skill_engines else {"by_playbook": {}, "by_stock": {}}
    )

    def pack_pick(direction, score, sym, playbook, stage):
        obj = daily_data[sym]
        bars = obj["bars"]
        ind = obj["ind"]
        fund = fund_map.get(sym, {})
        intra = intra_map.get(sym, {}).get("bars", [])
        i = len(bars) - 1
        c = bars[i]["c"]
        chg_pct = round((c / bars[i - 1]["c"] - 1) * 100, 2)
        atr14 = ind["atr14"][i] or c * 0.025
        sector = SYMBOL_TO_SECTOR.get(sym, "美股精选")
        is_hv = (sector in HIGH_VOL_SECTORS) or (sym in HIGH_VOL_TICKERS)

        # 5-day earnings avoidance check
        earn_soon, earn_dt = check_earnings_within_5d(fund)
        if earn_soon:
            return None

        # Short dual-verification gate: FUND_WEAK >= 2/4
        fw_score, fw_reasons = eval_fund_weak(fund)
        if direction == "SHORT" and fw_score < 2:
            return None

        # 30m EMA20 & ATR14(30m) + Mandatory 30m Intraday Resonance Gate
        ema20_30m = None
        atr_30m = None
        if len(intra) >= 25:
            e30 = ema([b["c"] for b in intra], 20)
            a30 = atr_series(intra, 14)
            ema20_30m = e30[-1]
            atr_30m = a30[-1]
            last_30c = intra[-1]["c"]
            # Reject picks whose 30m momentum is actively contradicting the 1D direction (allow +/-1.2% pullback to EMA20)
            if ema20_30m:
                if direction == "LONG" and last_30c < ema20_30m * 0.988:
                    return None
                if direction == "SHORT" and last_30c > ema20_30m * 1.012:
                    return None

        # Determine Trigger, Raw SL, and Freshness Status
        mk_cur = obj.get("macd_kd")
        if direction == "LONG":
            kbh = ind["key_buy_high"][i]
            kbl = ind["key_buy_low"][i]
            recent_high = max(b["h"] for b in bars[-3:])
            recent_low = min(b["l"] for b in bars[-3:])
            if playbook.startswith("MK1") and mk_cur and mk_cur.get("box_high") and mk_cur.get("box_low"):
                if mk_cur.get("action") == "BUY_CONFIRMED":
                    status = "CONFIRMED_NOW"
                    trigger = c
                else:
                    status = "PENDING_CONFIRM"
                    trigger = round(mk_cur["box_high"] * 1.001, 2)
                raw_sl = mk_cur.get("atr_sl") or (mk_cur["box_low"] - atr14)
            elif ind["buy_signals"][i]:
                status = "CONFIRMED_NOW"
                trigger = c
                raw_sl = min(recent_low, ind["ema20"][i] or recent_low)
            else:
                status = "PENDING_CONFIRM"
                trigger = kbh if (kbh and kbh > c * 0.995) else round(recent_high * 1.002, 2)
                raw_sl = kbl if (kbl and kbl < trigger) else recent_low
        else:
            ksl = ind["key_sell_low"][i]
            ksh = ind["key_sell_high"][i]
            recent_low = min(b["l"] for b in bars[-3:])
            recent_high = max(b["h"] for b in bars[-3:])
            if ind["sell_signals"][i] or (c < recent_low * 1.005 and chg_pct < -1.0):
                status = "CONFIRMED_NOW"
                trigger = c
                raw_sl = max(recent_high, ind["ema20"][i] or recent_high)
            else:
                status = "PENDING_CONFIRM"
                trigger = ksl if (ksl and ksl < c * 1.005) else round(recent_low * 0.998, 2)
                raw_sl = ksh if (ksh and ksh > trigger) else recent_high

        # Freshness check: deviation from trigger < 3.5%
        dev_pct = abs(c - trigger) / c * 100
        if dev_pct > 3.5:
            trigger = round(c * (1.008 if direction == "LONG" else 0.992), 2)

        plan = build_c_plus_plan(
            direction, c, trigger, raw_sl, atr14, ema20_30m, atr_30m, risk_gate, is_hv,
            bars=bars, opt_info=opt_map.get(sym),
        )

        # Plain Chinese beginner guide (explicitly cites real structural TP1 basis — zero hype!)
        if direction == "LONG":
            plain = (
                f"{sym} 目前处于 {stage}，日均波动 ATR={round((atr14/c)*100,2)}%。"
                f"不要盲目追买：等价格放量站稳 ${plan['trigger']:.2f}（15m 实体站稳或放量 RVOL≥1.2）再轻仓进场（当前大盘建议 {plan['pos_mult']}x 仓位）；"
                f"跌破 ${plan['sl']:.2f} 必须果断止损认错。第一目标 TP1 ${plan['tp1']:.2f}（+{plan['tp1_pct']}% · 依据：{plan['tp1_basis_zh']}）先卖 40% 落袋，并把止损缩到 ${plan['breathe_sl']:.2f} 防毛刺洗盘；"
                f"涨到 ${plan['lock_trig']:.2f} 后止损推到 ${plan['lock_sl']:.2f} 锁定净赚，TP2 ${plan['tp2']:.2f}（+{plan['tp2_pct']}% · {plan['tp2_basis_zh']}）再卖 35%，留 25% 跟着 30m 均线吃大波段。"
            )
        else:
            fw_txt = "、".join(fw_reasons[:2]) if fw_reasons else "财务结构偏弱"
            plain = (
                f"{sym} 同时满足「财务排雷（{fw_txt}）+ 技术面 {stage} 受 50MA 压制」双核查，日均波动 ATR={round((atr14/c)*100,2)}%。"
                f"不要在暴跌后盲目追空：等价格有效跌破 ${plan['trigger']:.2f}（放量或 15m 收盘跌穿）再顺势轻仓做空（建议 {plan['pos_mult']}x 仓位）；"
                f"若反抽涨破 ${plan['sl']:.2f} 立刻止损离场。第一目标 TP1 ${plan['tp1']:.2f}（+{plan['tp1_pct']}% · 依据：{plan['tp1_basis_zh']}）先平 40% 落袋，止损下移至 ${plan['breathe_sl']:.2f}；"
                f"跌破 ${plan['lock_trig']:.2f} 后止损推至 ${plan['lock_sl']:.2f} 锁死盈利，TP2 ${plan['tp2']:.2f}（+{plan['tp2_pct']}% · {plan['tp2_basis_zh']}）再平 35%，尾仓 25% 追踪 30m 均线吃满主跌浪。"
            )

        # Last 65 daily bars for interactive canvas chart
        chart_bars = []
        start_c = max(0, len(bars) - 65)
        for j in range(start_c, len(bars)):
            chart_bars.append({
                "d": bars[j]["d"],
                "o": round(bars[j]["o"], 2),
                "h": round(bars[j]["h"], 2),
                "l": round(bars[j]["l"], 2),
                "c": round(bars[j]["c"], 2),
                "v": bars[j]["v"],
                "ma50": round(ind["ma50"][j], 2) if ind["ma50"][j] else None,
                "ma150": round(ind["ma150"][j], 2) if ind["ma150"][j] else None,
                "ema20": round(ind["ema20"][j], 2) if ind["ema20"][j] else None,
                "td_b": ind["buy_cnt"][j],
                "td_s": ind["sell_cnt"][j],
                "gold": ind["sksd_gold"][j],
                "death": ind["sksd_death"][j],
                "gvr": ind["gvr_ok"][j],
                "buy_sig": ind["buy_signals"][j],
                "sell_sig": ind["sell_signals"][j],
                "kbh": round(ind["key_buy_high"][j], 2) if ind["key_buy_high"][j] else None,
                "kbl": round(ind["key_buy_low"][j], 2) if ind["key_buy_low"][j] else None,
                "ksl": round(ind["key_sell_low"][j], 2) if ind["key_sell_low"][j] else None,
            })

        # Signal Validity / Expiry Window (Strict Caliber C+ Freshness Rule)
        is_4h_pb = ("4H" in playbook)
        valid_days = 2 if is_4h_pb else 3
        tf_label = "4H 中短线" if is_4h_pb else "1D 日线波段"
        try:
            base_dt = datetime.datetime.strptime(bars[-1]["d"], "%Y-%m-%d").date()
        except Exception:
            base_dt = datetime.date.today()
        rem_d = valid_days
        cur_d = base_dt
        while rem_d > 0:
            cur_d += datetime.timedelta(days=1)
            if cur_d.weekday() < 5:  # Mon-Fri trading days
                rem_d -= 1
        valid_until = cur_d.strftime("%Y-%m-%d")

        if direction == "LONG":
            expiry_rule = (
                f"仅在 {valid_days} 个交易日内（截至 {valid_until} 美股收盘）有效："
                f"若期间一直未带量突破 ${plan['trigger']:.2f}，或未触发前先跌破硬止损 ${plan['sl']:.2f}，"
                f"则本信号自动作废（直接撤单空仓，0亏损），切勿过期沿用旧价！"
            )
        else:
            expiry_rule = (
                f"仅在 {valid_days} 个交易日内（截至 {valid_until} 美股收盘）有效："
                f"若期间一直未有效跌破 ${plan['trigger']:.2f}，或未触发前先反抽涨破硬止损 ${plan['sl']:.2f}，"
                f"则本信号自动作废（直接撤单空仓，0亏损），切勿过期追空！"
            )

        pick_obj = {
            "symbol": sym,
            "name": fund.get("name", sym),
            "direction": direction,
            "sector": sector,
            "playbook": playbook,
            "stage": stage,
            "status": status,
            "score": score,
            "real_win_rate": 0.0,
            "real_avg_pnl": 0.0,
            "real_pf": 0.0,
            "real_trades_n": 0,
            "est_win_rate": 0.0,
            "ev_score": 0.0,
            "timeframe": tf_label,
            "valid_days": valid_days,
            "valid_until": valid_until,
            "expiry_rule": expiry_rule,
            "price": round(c, 2),
            "chg_pct": chg_pct,
            "atr_pct": round((atr14 / c) * 100.0, 2) if c > 0 else 0.0,
            "rvol": ind["rvol"][i],
            "rsmacd": round(ind["rsmacd"][i] or 50.0, 1),
            "ma50": round(ind["ma50"][i] or ind["ema20"][i] or c, 2),
            "ma150": round(ind["ma150"][i] or ind["ma50"][i] or ind["ema20"][i] or c, 2),
            "td_buy": ind["buy_cnt"][i],
            "td_sell": ind["sell_cnt"][i],
            "gvr_ok": ind["gvr_ok"][i],
            "is_high_vol": is_hv,
            "fund_weak_score": fw_score,
            "fund_weak_reasons": fw_reasons,
            "next_earnings": earn_dt or "非5日窗口",
            "plan": plan,
            "plain_zh": plain,
            "chart": chart_bars,
        }

        # Multi-Skill CIO Deep Research & P0-P4 Risk-First Veto Gate (100% Real Empirical Stats)
        if skill_engines:
            s4 = skill_engines.compute_structure_4d(bars, ind, spy_bars)
            sc_info = skill_engines.get_supply_chain_info(sym, sector)
            alpha_info = pit_alpha_map.get(sym)
            ev_radar = event_map.get(sym)
            opt_flow = opt_map.get(sym)
            val_mos = skill_engines.compute_valuation_mos(fund, c, tnx_px, is_hv)
            eh_info = skill_engines.summarize_earnings_and_holders(fund)
            pb_bt_stats = empirical_bt["by_playbook"].get(playbook)
            stock_bt_stats = empirical_bt["by_stock"].get((sym, direction))
            passed, veto_reason, _ = skill_engines.cio_evaluate_pick(
                pick_obj, s4, alpha_info, ev_radar, opt_flow, val_mos, sc_info,
                eh_info, pb_bt_stats, stock_bt_stats,
                risk_gate, cross_market.get("regime", "ROTATION_DIVERGENCE"),
                macd_kd=mk_cur,
            )
            if not passed:
                return None

        return pick_obj

    final_longs = []
    for sc, sym, pb, st in long_cands[:16]:
        p = pack_pick("LONG", sc, sym, pb, st)
        if p:
            final_longs.append(p)
    final_longs.sort(key=lambda x: (x.get("cio_score", x["score"]), x.get("real_avg_pnl", 0.0), x.get("real_win_rate", 0.0)), reverse=True)
    final_longs = final_longs[:5]

    final_shorts = []
    for sc, sym, pb, st in short_cands[:28]:
        p = pack_pick("SHORT", sc, sym, pb, st)
        if p:
            final_shorts.append(p)
    final_shorts.sort(key=lambda x: (x.get("cio_score", x["score"]), x.get("real_avg_pnl", 0.0), x.get("real_win_rate", 0.0)), reverse=True)
    final_shorts = final_shorts[:5]

    # CIO Daily Top 2-5 Elite Selection (combined LONG/SHORT, TP1 >= 3.5-5%+, sector diversity <= 2)
    elite_picks = (
        skill_engines.select_daily_elite_2_to_5(final_longs, final_shorts, risk_gate)
        if skill_engines else (final_longs[:3] + final_shorts[:2])
    )
    basket_risk = (
        skill_engines.optimize_daily_basket(elite_picks, daily_data, risk_gate)
        if skill_engines else {}
    )

    print(f"[4/4] Running causal 90-day backtest (Caliber B vs C vs C+)...")
    bt = run_backtest_comparison(daily_data)

    # Sector strength heatmap
    sector_stats = []
    for sec, syms in SECTOR_UNIVERSE.items():
        chgs = []
        abv = 0
        cnt = 0
        for s in syms:
            if s in daily_data and len(daily_data[s]["bars"]) >= 2:
                b = daily_data[s]["bars"]
                chgs.append((b[-1]["c"] / b[-2]["c"] - 1) * 100)
                m50 = daily_data[s]["ind"]["ma50"][-1]
                if m50:
                    cnt += 1
                    if b[-1]["c"] > m50:
                        abv += 1
        sector_stats.append({
            "sector": sec,
            "avg_chg": round(statistics.mean(chgs), 2) if chgs else 0.0,
            "above_50_pct": round(abv / max(cnt, 1) * 100, 0),
            "count": len(chgs),
        })
    sector_stats.sort(key=lambda x: x["avg_chg"], reverse=True)

    now_utc = datetime.datetime.now(tz=datetime.timezone.utc)
    now_myt = now_utc + datetime.timedelta(hours=8)
    mkt_date = spy_bars[-1]["d"] if spy_bars else now_utc.strftime("%Y-%m-%d")

    # Closed-loop Historical Ledger: record today's CIO elite picks (2-5) & run strict causal 15m RTH audit
    ledger_summary = None
    if ledger_engine:
        ledger_picks = elite_picks if elite_picks else (final_longs + final_shorts)
        ledger_engine.record_picks_into_ledger(ledger_obj, ledger_picks, mkt_date, int(now_utc.timestamp()))
        ledger_summary = ledger_engine.update_and_analyze_ledger(ledger_obj)
        ledger_engine.save_ledger(ledger_obj)
        os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs"), exist_ok=True)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "picks_ledger.json"), "w", encoding="utf-8") as lf:
            json.dump(ledger_obj, lf, ensure_ascii=False, indent=2)

    # Intraday 5m ORB Dual Radar synced with today's Golden Radar elite picks + Watchlist
    intraday_orb = None
    mtf_trends = []
    orb_ctx_data = {
        "market_date": mkt_date,
        "market": {"risk_gate": risk_gate, "gate_label": gate_label},
        "longs": final_longs,
        "shorts": final_shorts,
    }
    if orb_radar:
        print(f"[5/6] Scanning 5m Intraday ORB Dual Radar (Watchlist + Today's Golden Radar Picks)...")
        try:
            intraday_orb = orb_radar.scan_orb_watchlist(
                scan_data=orb_ctx_data,
                include_golden_picks=True,
            )
        except Exception as e:
            print(f"[ORB] Intraday ORB scan skipped due to error: {e}")

    if mtf_trend_engine:
        print(f"[6/6] Scanning 7-Timeframe (5m/15m/30m/1h/4h/1D/1W) Trend & Stop-Loss Matrix...")
        try:
            ctx = orb_radar.load_golden_radar_context(orb_ctx_data) if orb_radar else {"picks_map": {}, "pick_symbols": []}
            mtf_syms = list((intraday_orb or {}).get("config", {}).get("watchlist") or [])
            if not mtf_syms:
                mtf_syms = ["SPY", "QQQ", "NVDA", "TSLA"] + list(ctx.get("pick_symbols") or [])
            mtf_trends = mtf_trend_engine.scan_mtf_batch(mtf_syms, picks_map=ctx.get("picks_map") or {})
        except Exception as e:
            print(f"[MTF] 7-TF scan skipped due to error: {e}")

    output = {
        "generated_at_utc": now_utc.strftime("%Y-%m-%d %H:%M UTC"),
        "generated_at_myt": now_myt.strftime("%Y-%m-%d %H:%M MYT"),
        "data_source": "Yahoo Finance RTH + Live Options Chain GEX + Quarterly Earnings + Official SEC EDGAR 10-K/10-Q/8-K/Form4 (100% Real Empirical Backtest)",
        "market_date": mkt_date,
        "universe_count": len(daily_data),
        "sector_count": len(SECTOR_UNIVERSE),
        "market": {
            "risk_gate": risk_gate,
            "gate_label": gate_label,
            "gate_zh": gate_zh,
            "kell_mkt_state": kell_mkt_state,
            "kell_mkt_zh": kell_mkt_zh,
            "spy": {"price": round(spy_px, 2), "chg": spy_chg, "ma50": round(spy_ma50, 2), "ema20": round(spy_ema20, 2)},
            "qqq": {"price": round(qqq_px, 2), "chg": qqq_chg, "ema20": round(qqq_ema20, 2)},
            "vix": {"price": round(vix_px, 2), "chg": vix_chg},
            "tnx": {"price": round(tnx_px, 2)},
            "breadth_pct": breadth_pct,
            "macro_events": cross_market.get("dynamic_macro_events", []),
        },
        "cross_market": {k: v for k, v in cross_market.items() if k != "dynamic_macro_events"},
        "basket_risk": basket_risk,
        "playbook_backtest": empirical_bt.get("by_playbook", {}),
        "backtest": bt,
        "sectors": sector_stats,
        "elite_picks": elite_picks,
        "longs": final_longs,
        "shorts": final_shorts,
        "ledger": ledger_summary,
        "intraday_orb": intraday_orb,
        "mtf_trends": mtf_trends,
        "sector_etf_flows": {},
        "quick_analyses": {},
    }
    try:
        import ticker_analyzer as _ta
        output["sector_etf_flows"] = _ta.fetch_sector_etf_flows(force=True)
        q_syms = list(dict.fromkeys(
            ["NVDA", "MU", "CRWV", "ORCL", "AMD", "SMCI", "TSLA", "PLTR", "AAPL", "AVGO", "SPY", "QQQ"]
            + [p["symbol"] for p in elite_picks[:5]]
        ))[:15]
        qa = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as _qex:
            _qfuts = {_qex.submit(_ta.analyze_ticker_full, s, "1D", "auto", risk_gate): s for s in q_syms}
            for _f in concurrent.futures.as_completed(_qfuts):
                _s = _qfuts[_f]
                try:
                    _r = _f.result()
                    if _r and not _r.get("error"):
                        qa[_s] = _r
                except Exception:
                    pass
        output["quick_analyses"] = qa
    except Exception as _e:
        print(f"[Scanner] ticker_analyzer snapshot skipped: {_e}")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = os.path.join(base_dir, "live_scan_data.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # Generate Daily CIO Markdown Briefing (daily_briefing.md & docs/daily_briefing.md)
    if skill_engines:
        briefing_md = skill_engines.build_daily_briefing_markdown(output)
        os.makedirs(os.path.join(base_dir, "docs"), exist_ok=True)
        for bf in (os.path.join(base_dir, "daily_briefing.md"), os.path.join(base_dir, "docs", "daily_briefing.md")):
            with open(bf, "w", encoding="utf-8") as f:
                f.write(briefing_md)

    # Compact chart arrays for fast web loading (safe against duplicate references)
    min_output = json.loads(json.dumps(output, ensure_ascii=False))
    for arr in (min_output.get("elite_picks", []), min_output["longs"], min_output["shorts"]):
        for item in arr:
            if item.get("chart") and isinstance(item["chart"][0], dict):
                cb = []
                for b in item["chart"][-50:]:
                    fl = (1 if b["gold"] else 0) | (2 if b["death"] else 0) | (4 if b["gvr"] else 0) | (8 if b["buy_sig"] else 0) | (16 if b["sell_sig"] else 0)
                    cb.append([b["d"][5:], b["o"], b["h"], b["l"], b["c"], b["v"], b["ma50"], b["ma150"], b["ema20"], b["td_b"], b["td_s"], fl])
                item["chart"] = cb

    min_str = json.dumps(min_output, ensure_ascii=False, separators=(",", ":"))
    min_path = os.path.join(base_dir, "live_scan_min.json")
    with open(min_path, "w", encoding="utf-8") as f:
        f.write(min_str)

    # Automatically rebuild static HTML pages if template.html is present
    tpl_path = os.path.join(base_dir, "template.html")
    if os.path.exists(tpl_path):
        tpl = open(tpl_path, encoding="utf-8").read()
        safe_json = min_str.replace("</", "<\\/")
        built_html = tpl.replace("/*__LIVE_DATA__*/null", safe_json, 1)
        pine_path = os.path.join(base_dir, "pine", "orb_dual_radar_v5.pine")
        if os.path.exists(pine_path):
            pine_json = json.dumps(open(pine_path, encoding="utf-8").read(), ensure_ascii=False).replace("</", "<\\/")
            built_html = built_html.replace('/*__PINE_ORB__*/""', pine_json, 1)
        os.makedirs(os.path.join(base_dir, "docs"), exist_ok=True)
        for target in (os.path.join(base_dir, "index.html"), os.path.join(base_dir, "docs", "index.html")):
            with open(target, "w", encoding="utf-8") as f:
                f.write(built_html)
        with open(os.path.join(base_dir, "docs", "live_scan_min.json"), "w", encoding="utf-8") as f:
            f.write(min_str)

    print(f"\nDone in {time.time()-t0:.1f}s -> {min_path}")
    print(f"CIO Elite Top {len(elite_picks)}: {[(x['symbol'], x['direction'], 'TP1+'+str(x['plan']['tp1_pct'])+'%') for x in elite_picks]}")
    print(f"Long picks ({len(final_longs)}): {[x['symbol'] for x in final_longs]}")
    print(f"Short picks ({len(final_shorts)}): {[x['symbol'] for x in final_shorts]}")
    print("Backtest:", json.dumps(bt, ensure_ascii=False))


if __name__ == "__main__":
    main()

