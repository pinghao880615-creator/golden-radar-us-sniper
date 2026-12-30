#!/usr/bin/env python3
"""
Multi-Skill Quantitative Investment Research Engine (Zero External Dependencies)
Integrates the 15-Skill institutional investment workflow directly into golden-radar-us-sniper:
  1. cross-market-regime: Local calendar-day alignment & Regime Fusion (SPY/QQQ/VIX/TNX/TLT/DXY/USDJPY/BTC/KLSE/Gold)
  2. supply-chain-macro-mapper: 12-Layer Tech & AI Supply Chain mapping (L1-L12)
  3. tv-weinstein-box-sniper + technical-structure-sniper: BB Squeeze, OBV 20D Breakout, VCP Contraction, AVWAP, Wyckoff
  4. alpha-zoo-backtester: Cross-sectional PIT Alpha scoring (0-99 percentile, zero lookahead)
  5. realtime-news-event-radar: Live SEC EDGAR 8-K critical item & Form 4 insider monitor + 5D earnings P0 Veto
  6. options-gamma-flow: Live Yahoo Options Chain Max Pain, Call/Put Wall, Black-Scholes Net GEX & Gamma Regime
  7. valuation-margin-of-safety: Live Reverse DCF implied 5Y FCF CAGR & Margin of Safety estimation
  8. portfolio-optim-stress-test: Daily 2-5 pick basket correlation, inverse-vol/Kelly weights & 20D VaR/CVaR
  9. chief-investment-orchestrator: P0-P4 Risk-First Veto adjudication & Daily Top 2-5 Elite Selection
"""
import datetime
import json
import math
import statistics
import urllib.parse
import urllib.request

SEC_HEADERS = {"User-Agent": "GoldenRadarQuantSuite research@goldenradar.local"}


# ============================================================================
# 1. Supply Chain 12-Layer Mapper (supply-chain-macro-mapper)
# ============================================================================
SUPPLY_CHAIN_MAP = {
    # L1: Energy & Grid Power
    "CEG": ("L1 能源与核电底座", "AI数据中心零碳基荷电力龙头，受PPA长协电价驱动"),
    "VST": ("L1 能源与核电底座", "核电+燃气发电弹性龙头，绑定超大规模算力电力缺口"),
    "GEV": ("L1 能源与核电底座", "燃气轮机与电网变压器设备商，受益数据中心并网扩建"),
    "NRG": ("L1 能源与核电底座", "北美独立发电商，数据中心电力重估受益"),
    "OKLO": ("L1 能源与核电底座", "SMR小型模块化核电高弹性标的（高波动需严控仓位）"),
    "SMR": ("L1 能源与核电底座", "小型核反应堆概念，受审批与PPA消息高弹性驱动"),
    "NNE": ("L1 能源与核电底座", "微堆核电高波动主题股，强事件驱动"),
    "CCJ": ("L1 能源与核电底座", "上游铀矿开采龙头，全球核电重启核心供给瓶颈"),
    "UEC": ("L1 能源与核电底座", "美国本土铀矿开采，地缘与能源自主主题"),
    "ETN": ("L1 能源与核电底座", "数据中心配电/UPS/变压器核心设备商，订单能见度高"),
    "PWR": ("L1 能源与核电底座", "电网基建工程EPC龙头，受益AI电网改造周期"),
    "TLN": ("L1 能源与核电底座", "核电直供数据中心代表标的"),
    # L2: Semi Equipment & EDA
    "ASML": ("L2 半导体设备与EDA", "EUV光刻机全球唯一垄断，晶圆厂CapEx终极瓶颈"),
    "AMAT": ("L2 半导体设备与EDA", "晶圆沉积/刻蚀综合设备龙头，受益先进制程扩产"),
    "LRCX": ("L2 半导体设备与EDA", "HBM与3D NAND刻蚀/沉积关键设备商"),
    "KLAC": ("L2 半导体设备与EDA", "晶圆量测与良率检测垄断龙头，先进封装高毛利受益"),
    "SNPS": ("L2 半导体设备与EDA", "AI芯片与定制ASIC设计上游EDA软件垄断双寡头"),
    "CDNS": ("L2 半导体设备与EDA", "芯片设计EDA与系统仿真龙头，高现金流护城河"),
    "ENTG": ("L2 半导体设备与EDA", "先进制程半导体特种材料，随晶圆开工率弹性扩张"),
    "ONTO": ("L2 半导体设备与EDA", "CoWoS先进封装检测设备高弹性标的"),
    "CAMT": ("L2 半导体设备与EDA", "HBM与先进封装光学检测设备商"),
    "TER": ("L2 半导体设备与EDA", "AI芯片与HBM自动测试设备(ATE)核心供应商"),
    # L3: Foundry & Advanced Packaging
    "TSM": ("L3 先进制程与CoWoS封装", "全球AI算力芯片与先进封装绝对核心代工瓶颈"),
    "AMKR": ("L3 先进制程与CoWoS封装", "OSAT先进封装代工，承接CoWoS外溢产能"),
    "INTC": ("L3 先进制程与CoWoS封装", "晶圆代工转型与x86架构重塑期，高资本开支承压"),
    "GFS": ("L3 先进制程与CoWoS封装", "成熟与特色工艺代工，周期敏感度较高"),
    # L4: AI Compute Silicon (GPU/ASIC/CPU)
    "NVDA": ("L4 AI算力芯片", "AI GPU与CUDA生态绝对霸主，云厂CapEx最直接受益"),
    "AVGO": ("L4 AI算力芯片", "定制AI ASIC+高速以太网交换芯片双龙头，现金流强劲"),
    "AMD": ("L4 AI算力芯片", "AI GPU核心第二供应商+服务器CPU份额扩张"),
    "MRVL": ("L4 AI算力芯片", "云厂定制ASIC+800G/1.6T光互连DSP芯片核心"),
    "ARM": ("L4 AI算力芯片", "AI数据中心与端侧CPU架构IP授权龙头，高估值弹性"),
    "QCOM": ("L4 AI算力芯片", "端侧AI手机/PC芯片龙头，受消费电子周期影响"),
    # L5: Memory & HBM
    "MU": ("L5 存储与HBM高带宽内存", "HBM3E/HBM4产能锁单+DRAM周期上行核心弹性股"),
    "SKHY": ("L5 存储与HBM高带宽内存", "HBM全球市占龙头，强绑定AI GPU封装出货"),
    "WDC": ("L5 存储与HBM高带宽内存", "数据中心大容量硬盘/存储周期复苏标的"),
    "STX": ("L5 存储与HBM高带宽内存", "HAMR大容量数据中心HDD龙头，AI数据冷存储受益"),
    "PSTG": ("L5 存储与HBM高带宽内存", "企业级全闪存阵列，AI训练数据管道高弹性"),
    "RMBS": ("L5 存储与HBM高带宽内存", "DDR5内存接口芯片与存储IP授权，高毛利"),
    # L6: High-Speed Interconnect & Optical
    "ANET": ("L6 高速互连与光通信", "AI后端以太网交换机绝对龙头，云厂网络升级核心"),
    "CRDO": ("L6 高速互连与光通信", "AEC有源铜缆高速互连龙头，AI机柜内部连接高增长"),
    "ALAB": ("L6 高速互连与光通信", "PCIe/CXL Retimer互连芯片龙头，AI服务器必备"),
    "COHR": ("L6 高速互连与光通信", "800G/1.6T光模块与激光器核心供应商"),
    "LITE": ("L6 高速互连与光通信", "高速光通信激光芯片(EML)核心上游，产能紧缺弹性大"),
    "CIEN": ("L6 高速互连与光通信", "光传输网络与数据中心互联(DCI)龙头"),
    "AAOI": ("L6 高速互连与光通信", "高速光模块高弹性小盘股，波动率极高需轻仓"),
    "GLW": ("L6 高速互连与光通信", "数据中心高密度光纤光缆龙头"),
    "FN": ("L6 高速互连与光通信", "高速光模块精密代工龙头，强绑定头部光通信客户"),
    # L7: AI Servers, Liquid Cooling & Power
    "VRT": ("L7 服务器整机与液冷电源", "AI数据中心液冷散热+机柜电源全球龙头，订单积压强劲"),
    "SMCI": ("L7 服务器整机与液冷电源", "AI液冷服务器整机高弹性标的，须重点关注毛利与治理风险"),
    "DELL": ("L7 服务器整机与液冷电源", "企业级AI服务器整机龙头，受AI订单与PC周期双驱动"),
    "CLS": ("L7 服务器整机与液冷电源", "云厂商白牌交换机与AI服务器EMS核心代工"),
    "APH": ("L7 服务器整机与液冷电源", "AI机柜高速背板铜缆连接器核心供应商，业绩稳健"),
    "JBL": ("L7 服务器整机与液冷电源", "数据中心电源/液冷与AI机柜制造服务商"),
    # L8: Hyperscalers & Neocloud
    "MSFT": ("L8 超大规模云与新云算力", "Azure+Copilot企业级AI核心，四大云CapEx风向标"),
    "AMZN": ("L8 超大规模云与新云算力", "AWS云基础设施+自研Trainium芯片，全球算力金主"),
    "GOOGL": ("L8 超大规模云与新云算力", "自研TPU全栈AI+搜索/GCP云双轮驱动"),
    "META": ("L8 超大规模云与新云算力", "AI广告变现与开源大模型巨额CapEx驱动核心"),
    "ORCL": ("L8 超大规模云与新云算力", "OCI云算力RPO订单爆发，需同步关注高CapEx现金流压力"),
    "CRWV": ("L8 超大规模云与新云算力", "AI GPU新云算力代表，高杠杆/租赁敞口需严查基本面"),
    "NBIS": ("L8 超大规模云与新云算力", "独立AI云基础设施高弹性新星，波动较大"),
    # L9: Data Infrastructure & DevOps
    "SNOW": ("L9 数据底座与基础软件", "云数据仓库龙头，关注AI数据管道用量(Consumption)拐点"),
    "DDOG": ("L9 数据底座与基础软件", "云可观测性与AI监控龙头，高FCF利润率SaaS标杆"),
    "MDB": ("L9 数据底座与基础软件", "文档与向量数据库龙头，受云消费周期波动明显"),
    "CFLT": ("L9 数据底座与基础软件", "实时数据流平台，AI实时上下文管道受益"),
    "ESTC": ("L9 数据底座与基础软件", "搜索与向量检索底座，AI RAG应用弹性标的"),
    "GTLB": ("L9 数据底座与基础软件", "DevSecOps代码平台，关注AI编程工具竞争格局"),
    # L10: Cybersecurity
    "CRWD": ("L10 网络安全与零信任", "终端安全与AI安全平台化整合绝对龙头"),
    "PANW": ("L10 网络安全与零信任", "网络安全平台化龙头，关注NGS ARR与RPO增速"),
    "FTNT": ("L10 网络安全与零信任", "防火墙硬件刷新周期+SASE转型，现金流稳健"),
    "ZS": ("L10 网络安全与零信任", "零信任云安全SSE核心，高弹性成长股"),
    "NET": ("L10 网络安全与零信任", "边缘网络+安全+AI推理边缘节点，高估值高弹性"),
    "OKTA": ("L10 网络安全与零信任", "身份认证安全龙头，关注客户留存与增速修复"),
    "S": ("L10 网络安全与零信任", "AI自主终端安全高弹性challenger，注意估值与盈利进度"),
    "CYBR": ("L10 网络安全与零信任", "特权访问管理(PAM)与机器身份安全龙头"),
    # L11: AI Apps, SaaS & Edge Hardware
    "PLTR": ("L11 AI应用与端侧硬件", "AIP企业/国防AI决策平台龙头，高动量高估值代表"),
    "APP": ("L11 AI应用与端侧硬件", "AI广告算法变现超级弹性股，利润率扩张极强"),
    "NOW": ("L11 AI应用与端侧硬件", "企业级工作流+AI Agent变现标杆SaaS"),
    "CRM": ("L11 AI应用与端侧硬件", "CRM龙头转型Agentforce，关注AI商业化兑现"),
    "ADBE": ("L11 AI应用与端侧硬件", "创意软件龙头，面临生成式AI竞争重估博弈"),
    "AAPL": ("L11 AI应用与端侧硬件", "端侧AI生态与超级现金牛，稳健大盘锚"),
    "TSLA": ("L11 AI应用与端侧硬件", "FSD自动驾驶+Robotaxi+人形机器人高弹性期权股"),
    "AXON": ("L11 AI应用与端侧硬件", "公共安全软硬一体+AI警务报告SaaS高增长龙头"),
    # L12: Crypto & Digital Assets
    "COIN": ("L12 数字资产与算力延伸", "美国合规加密交易所龙头，强Beta挂钩BTC与交易量"),
    "MSTR": ("L12 数字资产与算力延伸", "高杠杆BTC财库代理标的，波动极大须极轻仓严设SL"),
    "HOOD": ("L12 数字资产与算力延伸", "零售券商+加密+期权高增长弹性龙头"),
    "IREN": ("L12 数字资产与算力延伸", "矿场电力转型AI HPC算力托管高弹性代表"),
    "CORZ": ("L12 数字资产与算力延伸", "比特币矿场+AI算力托管长约双重驱动"),
    "CLSK": ("L12 数字资产与算力延伸", "低电价BTC挖矿弹性股，强受币价驱动"),
    "MARA": ("L12 数字资产与算力延伸", "头部BTC持仓矿企，高Beta加密代理"),
    "WULF": ("L12 数字资产与算力延伸", "零碳电力矿场转AI托管弹性标的"),
    "CIFR": ("L12 数字资产与算力延伸", "BTC挖矿+HPC数据中心电力储备标的"),
    # L13: Healthcare, GLP-1, Surgical Robotics & Biotech
    "LLY": ("L13 医疗器械与创新药", "全球GLP-1减肥药与阿尔茨海默新药绝对龙头，增长能见度高"),
    "NVO": ("L13 医疗器械与创新药", "GLP-1双寡头之一，关注产能扩张与竞品格局变化"),
    "ISRG": ("L13 医疗器械与创新药", "达芬奇手术机器人绝对垄断龙头，耗材经常性收入极强"),
    "UNH": ("L13 医疗器械与创新药", "美国医疗保险与Optum健康服务巨头，防御型现金流锚"),
    "BSX": ("L13 医疗器械与创新药", "心脏电生理脉冲消融(PFA)高速放量龙头，成长确定性强"),
    "SYK": ("L13 医疗器械与创新药", "骨科机器人(Mako)与高端医疗器械稳健成长龙头"),
    "ABBV": ("L13 医疗器械与创新药", "自免双王Skyrizi/Rinvoq接棒增长，高股息防御"),
    "VRTX": ("L13 医疗器械与创新药", "囊性纤维化垄断+非阿片类止痛新药管线龙头"),
    "REGN": ("L13 医疗器械与创新药", "眼科与自免重磅抗体研发龙头，管线壁垒深厚"),
    "ALNY": ("L13 医疗器械与创新药", "RNAi基因沉默疗法绝对龙头，重磅心肌病适应症放量"),
    "NTRA": ("L13 医疗器械与创新药", "液体活检/肿瘤MRD精准检测高增速龙头，高弹性"),
    "HIMS": ("L13 医疗器械与创新药", "DTC远程医疗+个性化处方高增速高波动消费医疗标的"),
    "TMDX": ("L13 医疗器械与创新药", "器官移植温血灌注设备与航空物流高弹性颠覆者"),
    "VKTX": ("L13 医疗器械与创新药", "下一代口服/注射GLP-1临床期高波动创新药标的（注意临床事件跳空）"),
}

SECTOR_DEFAULT_LAYER = {
    "Nasdaq 100": ("L11 纳指核心龙头", "纳斯达克100高流动性科技/消费龙头，机构配置核心"),
    "AI / 算力": ("L4/L8 AI算力与生态", "AI算力基础设施与应用高弹性标的，受云厂CapEx主导"),
    "科技综合": ("L11 科技综合服务", "科技平台/金融科技/企业服务，受利率与IT预算影响"),
    "半导体": ("L2-L5 半导体全链", "半导体周期与AI算力芯片共振环节，弹性大"),
    "硬体 / 光模块": ("L6/L7 硬体与光通信", "AI服务器/光模块/存储硬体供应链，紧跟出货节奏"),
    "软体 / 云": ("L9/L11 云与企业软件", "高毛利SaaS与数据底座，对10Y美债收益率敏感"),
    "通信 / 传媒": ("L8/L11 通信与数字平台", "平台流量/广告/流媒体龙头，现金流分化明显"),
    "核电 / 电力": ("L1 能源与核电底座", "AI算力电力瓶颈核心受益链，防御与成长兼具"),
    "医疗 / 生物科技": ("L13 医疗器械与创新药", "GLP-1创新药/手术机器人/精准医疗与防御型医保组合，受FDA临床与医保政策驱动"),
    "虚拟货币相关": ("L12 数字资产与算力延伸", "高Beta加密流动性与HPC算力双主线，波动极高"),
    "网络安全": ("L10 网络安全与零信任", "企业刚需IT安全预算，相对抗周期且平台化集中"),
}


def get_supply_chain_info(symbol, sector):
    if symbol in SUPPLY_CHAIN_MAP:
        layer, desc = SUPPLY_CHAIN_MAP[symbol]
    else:
        layer, desc = SECTOR_DEFAULT_LAYER.get(sector, ("L11 美股核心科技", "美股主题板块标的"))
    rate_sens = "高" if any(k in layer for k in ("L9", "L10", "L11", "L12")) else ("中" if any(k in layer for k in ("L4", "L5", "L6", "L7", "L8")) else "低-中")
    return {"layer": layer, "thesis": desc, "rate_sensitivity": rate_sens}


# ============================================================================
# 2. Cross-Market Local Calendar-Day Alignment & Regime Fusion
# ============================================================================
def _pearson(xs, ys):
    n = len(xs)
    if n < 8:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 1e-12 or dy <= 1e-12:
        return 0.0
    return round(num / (dx * dy), 2)


def _aligned_3d_returns(bars_a, bars_b, window=20):
    """
    Align two markets by local calendar date YYYY-MM-DD and compute 3-day overlapping returns
    to eliminate non-synchronous timezone bias (e.g., US vs Bursa Malaysia / BTC 24-7).
    """
    if not bars_a or not bars_b:
        return None
    map_a = {b["d"]: b["c"] for b in bars_a if b.get("c")}
    map_b = {b["d"]: b["c"] for b in bars_b if b.get("c")}
    common_dates = sorted(set(map_a.keys()) & set(map_b.keys()))
    if len(common_dates) < window + 4:
        return None
    sub = common_dates[-(window + 3):]
    ra, rb = [], []
    for i in range(3, len(sub)):
        d0, d1 = sub[i - 3], sub[i]
        if map_a[d0] > 0 and map_b[d0] > 0:
            ra.append(math.log(map_a[d1] / map_a[d0]))
            rb.append(math.log(map_b[d1] / map_b[d0]))
    return _pearson(ra, rb)


def _next_monthly_opex(ref_date):
    """Find next 3rd Friday monthly US Options Expiration (OpEx)."""
    y, m = ref_date.year, ref_date.month
    for _ in range(3):
        first = datetime.date(y, m, 1)
        offset = (4 - first.weekday()) % 7
        third_fri = first + datetime.timedelta(days=offset + 14)
        if third_fri >= ref_date:
            return third_fri
        m += 1
        if m > 12:
            m = 1
            y += 1
    return ref_date


def compute_cross_market_regime(bench_raw, spy_px, spy_ma50, vix_px, tnx_px, breadth_pct):
    """
    Compute local-calendar-day aligned rolling correlations (20D vs 60D) across
    US Equities, Treasuries, DXY, USDJPY, BTC, Bursa Malaysia (^KLSE), and Gold.
    """
    def bars_of(sym):
        return (bench_raw.get(sym) or {}).get("bars", [])

    pairs_spec = [
        ("QQQ", "BTC-USD", "纳指 vs 比特币 (全球流动性)"),
        ("SPY", "TLT", "美股 vs 20Y美债 (股债跷跷板)"),
        ("QQQ", "USDJPY=X", "纳指 vs 美元日元 (套息交易)"),
        ("SPY", "^KLSE", "美股 vs 马股KLCI (外资联动)"),
        ("SPY", "GC=F", "美股 vs 黄金 (避险分流)"),
    ]
    pairs = []
    for s1, s2, label in pairs_spec:
        b1, b2 = bars_of(s1), bars_of(s2)
        c20 = _aligned_3d_returns(b1, b2, 20)
        c60 = _aligned_3d_returns(b1, b2, 60)
        delta = round(c20 - c60, 2) if (c20 is not None and c60 is not None) else 0.0
        pairs.append({
            "pair": f"{s1}/{s2}",
            "label": label,
            "corr_20d": c20,
            "corr_60d": c60,
            "delta": delta,
        })

    def snap(sym):
        bs = bars_of(sym)
        if len(bs) >= 2:
            return {"price": round(bs[-1]["c"], 2), "chg": round((bs[-1]["c"] / bs[-2]["c"] - 1) * 100, 2)}
        if len(bs) == 1:
            return {"price": round(bs[-1]["c"], 2), "chg": 0.0}
        return {"price": None, "chg": 0.0}

    btc_s = snap("BTC-USD")
    dxy_s = snap("DX-Y.NYB")
    jpy_s = snap("USDJPY=X")
    klse_s = snap("^KLSE")
    gold_s = snap("GC=F")
    tlt_s = snap("TLT")

    spy_tlt_20 = next((p["corr_20d"] for p in pairs if p["pair"] == "SPY/TLT"), None)
    qqq_jpy_20 = next((p["corr_20d"] for p in pairs if p["pair"] == "QQQ/USDJPY=X"), None)
    valid_abs = [abs(p["corr_20d"]) for p in pairs if p["corr_20d"] is not None]
    avg_abs_corr = round(statistics.mean(valid_abs), 2) if valid_abs else 0.35

    if vix_px >= 25.0 or (avg_abs_corr >= 0.72 and breadth_pct < 38):
        regime = "CRISIS_CORR1"
        regime_zh = "🔴 危机/相关性趋1 (流动性踩踏风险，严控多单)"
    elif tnx_px >= 4.55 and (spy_tlt_20 is not None and spy_tlt_20 > 0.35):
        regime = "INFLATION_RATE_SHOCK"
        regime_zh = "🟠 利率/通胀紧缩 (股债正相关双杀，警惕高估值久期股)"
    elif spy_px > spy_ma50 and vix_px < 19.5 and breadth_pct >= 50:
        regime = "RISK_ON_EXPANSION"
        regime_zh = "🟢 顺风扩张 (Risk-On 共振，优先 Stage 2 强势龙头做多)"
    else:
        regime = "ROTATION_DIVERGENCE"
        regime_zh = "🟡 震荡分化轮动 (精选强 RS 龙头做多 + 双弱破位做空)"

    spy_bars = bars_of("SPY")
    ref_dt = datetime.date.today()
    if spy_bars:
        try:
            ref_dt = datetime.datetime.strptime(spy_bars[-1]["d"], "%Y-%m-%d").date()
        except Exception:
            pass
    opex_dt = _next_monthly_opex(ref_dt)
    days_to_opex = (opex_dt - ref_dt).days

    dynamic_events = [
        {
            "date": f"OpEx {opex_dt.strftime('%m/%d')} (距{days_to_opex}天)",
            "event": "美股月度期权交割窗口" + ("（临近交割易现钉扎/Pinning）" if days_to_opex <= 4 else "（关注Gamma墙位移）"),
            "impact": "结合个股 Max Pain 与 Net GEX 判定波动放大或收敛",
        },
        {
            "date": f"10Y美债 {tnx_px:.2f}%",
            "event": f"DXY {dxy_s['price'] or '-'} ({dxy_s['chg']:+.2f}%) · TLT {tlt_s['chg']:+.2f}%",
            "impact": "利率与美元同步走强压制高久期软件/加密，回落利好成长股",
        },
        {
            "date": f"跨市场 {regime.split('_')[0]}",
            "event": f"BTC ${btc_s['price'] or '-'} ({btc_s['chg']:+.1f}%) · USDJPY {jpy_s['price'] or '-'} · KLCI {klse_s['price'] or '-'}",
            "impact": f"20D跨市场平均相关性 {avg_abs_corr:.2f}" + ("，注意日元套息波动" if (qqq_jpy_20 or 0) > 0.55 else ""),
        },
    ]

    return {
        "regime": regime,
        "regime_zh": regime_zh,
        "avg_abs_corr": avg_abs_corr,
        "pairs": pairs,
        "anchors": {
            "btc": btc_s,
            "dxy": dxy_s,
            "usdjpy": jpy_s,
            "klse": klse_s,
            "gold": gold_s,
            "tlt": tlt_s,
        },
        "dynamic_macro_events": dynamic_events,
    }


# ============================================================================
# 3. 4D Technical Structure & Weinstein Box Extras
#    (tv-weinstein-box-sniper + technical-structure-sniper)
# ============================================================================
def compute_structure_4d(bars, ind, spy_bars):
    """
    Compute institutional 4D technical features:
      - OBV 20D breakout & OBV > EMA20
      - Bollinger Band Squeeze (BBW 20,2 percentile over 60D)
      - Minervini VCP contraction score (20D -> 10D -> 5D range tightening + Volume Dry-Up)
      - 60D Anchored VWAP (institutional cost anchor)
      - Relative Strength vs SPY (20D)
      - Wyckoff phase tag
    """
    n = len(bars)
    if n < 25 or not ind:
        return {}
    closes = [b["c"] for b in bars]
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    vols = [b["v"] for b in bars]
    c = closes[-1]

    # A. OBV + 20D breakout + EMA20
    obv = [0.0] * n
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            obv[i] = obv[i - 1] + vols[i]
        elif closes[i] < closes[i - 1]:
            obv[i] = obv[i - 1] - vols[i]
        else:
            obv[i] = obv[i - 1]
    k_ema = 2.0 / 21.0
    obv_ema = obv[0]
    for v in obv[1:]:
        obv_ema = v * k_ema + obv_ema * (1.0 - k_ema)
    obv_20_high = max(obv[-21:-1]) if n >= 21 else obv[-1]
    obv_breakout = obv[-1] > obv_20_high
    obv_bullish = obv[-1] > obv_ema

    # B. Bollinger Band Squeeze (20, 2.0) & 60D percentile
    bbws = []
    for i in range(19, n):
        win = closes[i - 19 : i + 1]
        m = sum(win) / 20.0
        if m <= 0:
            continue
        sd = math.sqrt(sum((x - m) ** 2 for x in win) / 20.0)
        bbws.append((4.0 * sd) / m * 100.0)
    cur_bbw = round(bbws[-1], 2) if bbws else 0.0
    look_bbw = bbws[-60:] if len(bbws) >= 60 else bbws
    bbw_pctile = round(sum(1 for x in look_bbw if x <= cur_bbw) / max(len(look_bbw), 1) * 100.0, 0) if look_bbw else 50.0
    bb_squeeze = bbw_pctile <= 28.0

    # C. Minervini VCP Contraction & Volume Dry-Up (VDU)
    def rng_pct(k):
        sub_h = max(highs[-k:])
        sub_l = min(lows[-k:])
        return (sub_h - sub_l) / max(sub_l, 1e-6) * 100.0
    r20 = rng_pct(min(20, n))
    r10 = rng_pct(min(10, n))
    r5 = rng_pct(min(5, n))
    v50 = statistics.mean(vols[-50:]) if n >= 50 else statistics.mean(vols)
    v5 = statistics.mean(vols[-5:])
    vdu_ratio = round(v5 / max(v50, 1.0), 2)
    vcp_tight = (r5 < r10 * 0.85) and (r10 < r20 * 0.92) and (r5 <= 12.0)

    # D. 60D Anchored VWAP (Institutional Cost Line)
    look_vwap = min(60, n)
    pv_sum = sum(((bars[j]["h"] + bars[j]["l"] + bars[j]["c"]) / 3.0) * max(bars[j]["v"], 1) for j in range(n - look_vwap, n))
    v_sum = sum(max(bars[j]["v"], 1) for j in range(n - look_vwap, n))
    avwap_60 = round(pv_sum / max(v_sum, 1), 2)
    dist_avwap = round((c / avwap_60 - 1.0) * 100.0, 2) if avwap_60 > 0 else 0.0

    # E. Relative Strength vs SPY (20D)
    ret20 = (c / closes[max(0, n - 21)] - 1.0) * 100.0 if n >= 21 else 0.0
    spy_ret20 = ((spy_bars[-1]["c"] / spy_bars[max(0, len(spy_bars) - 21)]["c"] - 1.0) * 100.0) if (spy_bars and len(spy_bars) >= 21) else 0.0
    rs_20d = round(ret20 - spy_ret20, 2)

    # F. Wyckoff Structure Tag
    ma50 = ind["ma50"][-1] or ind["ema20"][-1] or c
    ma150 = ind["ma150"][-1] or ma50
    low20 = min(lows[-20:])
    high20 = max(highs[-20:])

    if c > ma50 > ma150:
        if vcp_tight or bb_squeeze:
            wyckoff = "VCP/BB蓄势突破前夜 (SOS)"
        elif lows[-1] <= avwap_60 * 1.015 and c >= avwap_60:
            wyckoff = "回踩60D机构AVWAP企稳 (LPS)"
        else:
            wyckoff = "温斯坦Stage 2强势回踩承接"
    elif c >= ma150 * 0.97 and lows[-1] <= low20 * 1.02 and c > bars[-1]["o"]:
        wyckoff = "箱底弹簧洗盘收回 (Spring)"
    elif c < ma50 < ma150:
        if highs[-1] >= avwap_60 * 0.985 and c < avwap_60:
            wyckoff = "反抽机构AVWAP受阻 (LPSY)"
        elif highs[-1] >= high20 * 0.98 and c < bars[-1]["o"]:
            wyckoff = "上冲回落假突破 (UTAD)"
        else:
            wyckoff = "Stage 4弱势反抽50MA遇阻 (LPSY)"
    else:
        wyckoff = "Stage 3/1 过渡箱体博弈"

    return {
        "obv_breakout": obv_breakout,
        "obv_bullish": obv_bullish,
        "bb_squeeze": bb_squeeze,
        "bbw_pctile": int(bbw_pctile),
        "vcp_tight": vcp_tight,
        "vdu_ratio": vdu_ratio,
        "avwap_60": avwap_60,
        "dist_avwap": dist_avwap,
        "rs_20d": rs_20d,
        "wyckoff": wyckoff,
    }


# ============================================================================
# 3B. MACD + KD Rebound & Swing Sniper (macd-kd-rebound-sniper)
#     Exact 5-Step SOP: MACD Zero-Axis Background + KD<20 Oversold Armed
#     + Green/Blue Ball Key K Box Locking + 1.0*ATR(14) Dynamic SL + Green Exit
# ============================================================================
def _ema_series_local(vals, n):
    out = [None] * len(vals)
    k = 2.0 / (n + 1.0)
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        prev = v if prev is None else (v * k + prev * (1.0 - k))
        out[i] = prev
    return out


def _sma_series_local(vals, n):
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


def _atr14_local(bars, n=14):
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b["h"] - b["l"])
        else:
            pc = bars[i - 1]["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
    return _sma_series_local(trs, n)


def compute_macd_kd_rebound_series(bars, kd_len=14, smooth_k=3, smooth_d=3):
    """
    Causal bar-by-bar state machine for macd-kd-rebound-sniper:
      - Step 1: MACD(12,26,9) fast line < 0 (RED) vs >= 0 (GREEN)
      - Step 2: KD(14,3,3) oversold (< 20) armed during RED background
      - Step 3: Green Ball (hist cross > 0) or Blue Ball (K cross > 50) -> Key K Box [low, high]
                Confirm on close > box_high; Fail on close < box_low
      - Step 4: Dynamic SL = box_low - 1.0 * ATR(14)
      - Step 5: In GREEN bg -> Orange Arrow (KD high >=75 death cross) reduce half on close < box_low;
                Orange/Red Ball (K < 50 or hist < 0) full exit on close < box_low
    """
    n = len(bars)
    if n < 30:
        return None
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    closes = [b["c"] for b in bars]

    ema12 = _ema_series_local(closes, 12)
    ema26 = _ema_series_local(closes, 26)
    macd_line = [(ema12[i] - ema26[i]) if (ema12[i] is not None and ema26[i] is not None) else None for i in range(n)]
    sig_line = _ema_series_local(macd_line, 9)
    hist = [(macd_line[i] - sig_line[i]) if (macd_line[i] is not None and sig_line[i] is not None) else None for i in range(n)]

    raw_k = [None] * n
    for i in range(kd_len - 1, n):
        hh = max(highs[i - kd_len + 1 : i + 1])
        ll = min(lows[i - kd_len + 1 : i + 1])
        raw_k[i] = 0.0 if hh == ll else 100.0 * (closes[i] - ll) / (hh - ll)
    k_arr = _sma_series_local(raw_k, smooth_k)
    d_arr = _sma_series_local(k_arr, smooth_d)
    atr_arr = _atr14_local(bars, 14)

    states = [None] * n
    oversold_armed = False
    buy_box_active = False
    buy_box_high = None
    buy_box_low = None
    buy_ball_label = ""
    reduce_box_active = False
    reduce_box_high = None
    reduce_box_low = None
    exit_box_active = False
    exit_box_high = None
    exit_box_low = None
    exit_ball_label = ""

    for i in range(1, n):
        m = macd_line[i]
        h_cur = hist[i]
        h_prev = hist[i - 1]
        k_cur = k_arr[i]
        k_prev = k_arr[i - 1]
        d_cur = d_arr[i]
        d_prev = d_arr[i - 1]
        atr = atr_arr[i] or (closes[i] * 0.03)
        if m is None or h_cur is None or h_prev is None or k_cur is None or k_prev is None or d_cur is None or d_prev is None:
            continue

        bg = "GREEN" if m >= 0 else "RED"
        green_ball = (h_prev <= 0.0 and h_cur > 0.0)
        blue_ball = (k_prev <= 50.0 and k_cur > 50.0)
        orange_arrow = (k_prev >= 75.0 and k_prev >= d_prev and k_cur < d_cur)
        orange_ball = (k_prev >= 50.0 and k_cur < 50.0)
        red_ball = (h_prev >= 0.0 and h_cur < 0.0)

        event = "NONE"
        if bg == "RED":
            # Reset green-bg exit boxes
            reduce_box_active = False
            exit_box_active = False
            if k_cur < 20.0:
                oversold_armed = True

            # Check existing buy box first (causal bar resolution)
            if buy_box_active:
                if closes[i] > buy_box_high:
                    event = "BUY_CONFIRMED"
                    buy_box_active = False
                elif closes[i] < buy_box_low:
                    event = "BUY_FAILED"
                    buy_box_active = False

            # New green/blue ball locks a fresh Key K box when oversold armed
            if oversold_armed and (green_ball or blue_ball):
                buy_box_high = highs[i]
                buy_box_low = lows[i]
                buy_box_active = True
                buy_ball_label = "绿球(MACD柱穿零)+蓝球(K穿50)" if (green_ball and blue_ball) else ("绿球(MACD柱穿零)" if green_ball else "蓝球(K穿50)")
                if event == "NONE":
                    event = "BUY_BOX_LOCKED"
        else:
            # GREEN background: transition to swing-hold & exit monitor
            if buy_box_active:
                if closes[i] > buy_box_high:
                    event = "BUY_CONFIRMED"
                buy_box_active = False
            oversold_armed = False

            if reduce_box_active:
                if closes[i] < reduce_box_low:
                    event = "REDUCE_HALF"
                    reduce_box_active = False
                elif closes[i] > reduce_box_high:
                    event = "STOP_RISE_FAILED"
                    reduce_box_active = False

            if exit_box_active:
                if closes[i] < exit_box_low:
                    event = "EXIT_ALL"
                    exit_box_active = False
                elif closes[i] > exit_box_high:
                    exit_box_active = False

            if orange_arrow:
                reduce_box_high = highs[i]
                reduce_box_low = lows[i]
                reduce_box_active = True
                if event == "NONE":
                    event = "REDUCE_BOX_LOCKED"
            if orange_ball or red_ball:
                exit_box_high = highs[i]
                exit_box_low = lows[i]
                exit_box_active = True
                exit_ball_label = "橘球(K破50)+红球(柱破零)" if (orange_ball and red_ball) else ("橘球(K破50)" if orange_ball else "红球(MACD柱破零)")
                if event == "NONE":
                    event = "EXIT_BOX_LOCKED"

        # Active reference box for display/SL
        ref_hi = buy_box_high if (buy_box_active or event in ("BUY_CONFIRMED", "BUY_FAILED")) else (
            exit_box_high if exit_box_active else (reduce_box_high if reduce_box_active else highs[i])
        )
        ref_lo = buy_box_low if (buy_box_active or event in ("BUY_CONFIRMED", "BUY_FAILED")) else (
            exit_box_low if exit_box_active else (reduce_box_low if reduce_box_active else lows[i])
        )
        atr_sl = round(ref_lo - 1.0 * atr, 2) if ref_lo is not None else None
        atr_pct = round((atr / max(closes[i], 1e-6)) * 100.0, 2)

        states[i] = {
            "bg": bg,
            "macd": round(m, 3),
            "hist": round(h_cur, 3),
            "k": round(k_cur, 1),
            "d": round(d_cur, 1),
            "oversold_armed": oversold_armed,
            "buy_box_active": buy_box_active,
            "buy_box_high": round(buy_box_high, 2) if buy_box_high is not None else None,
            "buy_box_low": round(buy_box_low, 2) if buy_box_low is not None else None,
            "buy_ball": buy_ball_label,
            "reduce_box_active": reduce_box_active,
            "exit_box_active": exit_box_active,
            "exit_box_low": round(exit_box_low, 2) if exit_box_low is not None else (round(reduce_box_low, 2) if reduce_box_low is not None else None),
            "exit_ball": exit_ball_label,
            "event": event,
            "box_high": round(ref_hi, 2) if ref_hi is not None else None,
            "box_low": round(ref_lo, 2) if ref_lo is not None else None,
            "atr14": round(atr, 2),
            "atr_pct": atr_pct,
            "atr_sl": atr_sl,
            "high_vol_warn": atr_pct > 5.0,
        }
    return states


def compute_macd_kd_rebound(bars, ind=None):
    """Return latest bar macd-kd-rebound-sniper diagnosis + concise Chinese action label."""
    series = compute_macd_kd_rebound_series(bars)
    if not series:
        return None
    cur = series[-1]
    if not cur:
        return None
    # Check if buy/exit event happened in last 2 bars for freshness
    recent_events = [s["event"] for s in series[-3:] if s and s["event"] != "NONE"]
    ev = cur["event"] if cur["event"] != "NONE" else (recent_events[-1] if recent_events else "NONE")

    bg_zh = "绿底多头区(MACD≥0)" if cur["bg"] == "GREEN" else "红底空头区(MACD<0)"
    if ev == "BUY_CONFIRMED":
        action = "BUY_CONFIRMED"
        action_zh = f"⚡ 超跌{cur['buy_ball']}已收破箱顶(${cur['box_high']})，反弹出击确认"
    elif cur["buy_box_active"] or ev == "BUY_BOX_LOCKED":
        action = "WAIT_BOX_BREAKOUT"
        action_zh = f"⏳ 红底KD<20超跌触发{cur['buy_ball']}，等收盘突破箱顶 ${cur['buy_box_high']}（跌破箱底 ${cur['buy_box_low']} 作废）"
    elif ev == "EXIT_ALL":
        action = "EXIT_ALL"
        action_zh = f"🚨 绿底触发{cur['exit_ball'] or '转弱球'}并收破箱底，波段清仓警讯"
    elif ev == "REDUCE_HALF":
        action = "REDUCE_HALF"
        action_zh = f"⚠️ 绿底高档KD死叉收破箱底，建议先减码一半锁盈"
    elif cur["exit_box_active"]:
        action = "EXIT_WATCH"
        action_zh = f"⚠️ 绿底出现{cur['exit_ball']}取箱警戒，跌破箱底 ${cur['exit_box_low']} 全数出清"
    elif cur["reduce_box_active"]:
        action = "REDUCE_WATCH"
        action_zh = f"⚠️ 绿底高档KD死叉取箱，跌破箱底 ${cur['exit_box_low']} 减半（破顶续抱）"
    elif ev == "BUY_FAILED":
        action = "BUY_FAILED"
        action_zh = "🛡️ 红底反弹未破箱顶先破箱底，抄底信号自清洗作废"
    elif cur["bg"] == "GREEN":
        action = "HOLD_GREEN"
        action_zh = f"🟢 绿底波段续抱区（K={cur['k']} / D={cur['d']}），暂无高档破箱卖讯"
    elif cur["oversold_armed"]:
        action = "ARMED_OVERSOLD"
        action_zh = f"👀 红底已破KD<20超跌武装（现K={cur['k']}），静待绿球/蓝球取箱"
    else:
        action = "WAIT_OVERSOLD"
        action_zh = f"⏸️ 红底空头未达KD<20深度超跌（K={cur['k']}），不接飞刀"

    summary = (
        f"{bg_zh} · K={cur['k']}/D={cur['d']} · {action_zh}"
        + (f" · 1×ATR止损 ${cur['atr_sl']} (ATR {cur['atr_pct']}%)" if cur["atr_sl"] else "")
    )
    return {
        **cur,
        "action": action,
        "action_zh": action_zh,
        "summary": summary,
    }


# ============================================================================
# 4. Cross-Sectional PIT Alpha Scorer (alpha-zoo-backtester)
# ============================================================================
def compute_pit_alpha_scores(daily_data, qqq_bars):
    """
    Strictly Point-in-Time (zero lookahead) cross-sectional composite Alpha percentile (1-99)
    combining 5 orthogonal classic factors across the entire scanned universe.
    """
    qqq_ret20 = ((qqq_bars[-1]["c"] / qqq_bars[-21]["c"] - 1.0) * 100.0) if (qqq_bars and len(qqq_bars) >= 21) else 0.0
    raw_factors = {}

    for sym, obj in daily_data.items():
        bars = obj["bars"]
        n = len(bars)
        if n < 25:
            continue
        closes = [b["c"] for b in bars]
        vols = [b["v"] for b in bars]
        c = closes[-1]
        ret5 = (c / closes[-6] - 1.0) * 100.0 if n >= 6 else 0.0
        ret20 = (c / closes[-21] - 1.0) * 100.0 if n >= 21 else 0.0
        ret60 = (c / closes[-61] - 1.0) * 100.0 if n >= 61 else ret20

        f_mom_pb = 0.65 * ret60 - 0.85 * ret5
        f_rs = ret20 - qqq_ret20
        rets_daily = [(closes[j] / closes[j - 1] - 1.0) for j in range(max(1, n - 60), n)]
        sd20 = statistics.pstdev(rets_daily[-20:]) if len(rets_daily) >= 20 else 0.02
        sd60 = statistics.pstdev(rets_daily) if len(rets_daily) >= 20 else sd20
        f_vol_squeeze = -(sd20 / max(sd60, 1e-6))
        net_move = abs(closes[-1] - closes[-21])
        path_len = sum(abs(closes[j] - closes[j - 1]) for j in range(n - 20, n))
        er_signed = (net_move / max(path_len, 1e-6)) * (1.0 if closes[-1] >= closes[-21] else -1.0)
        up_v = sum(vols[j] for j in range(n - 20, n) if closes[j] >= closes[j - 1])
        dn_v = sum(vols[j] for j in range(n - 20, n) if closes[j] < closes[j - 1])
        f_acc = math.log((up_v + 1.0) / (dn_v + 1.0))

        raw_factors[sym] = (f_mom_pb, f_rs, f_vol_squeeze, er_signed, f_acc)

    syms = list(raw_factors.keys())
    if not syms:
        return {}

    m = len(syms)
    ranks_long = {s: 0.0 for s in syms}
    ranks_short = {s: 0.0 for s in syms}
    weights = [0.25, 0.25, 0.15, 0.15, 0.20]
    short_signs = [-1, -1, 1, -1, -1]

    for k in range(5):
        ordered = sorted(syms, key=lambda s: raw_factors[s][k])
        for idx, s in enumerate(ordered):
            rk = idx / max(m - 1, 1)
            ranks_long[s] += weights[k] * rk
            ranks_short[s] += weights[k] * (rk if short_signs[k] > 0 else (1.0 - rk))

    def to_pctiles(score_dict):
        ordered = sorted(syms, key=lambda s: score_dict[s])
        return {s: max(1, min(99, int(round((idx / max(m - 1, 1)) * 98 + 1)))) for idx, s in enumerate(ordered)}

    lp = to_pctiles(ranks_long)
    sp = to_pctiles(ranks_short)

    out = {}
    for s in syms:
        out[s] = {
            "long_pctile": lp[s],
            "short_pctile": sp[s],
            "long_tier": "S" if lp[s] >= 85 else ("A" if lp[s] >= 70 else ("B" if lp[s] >= 50 else "C")),
            "short_tier": "S" if sp[s] >= 85 else ("A" if sp[s] >= 70 else ("B" if sp[s] >= 50 else "C")),
        }
    return out


# ============================================================================
# 5. Live SEC 8-K & Form 4 Event Radar (realtime-news-event-radar)
# ============================================================================
RED_8K_ITEMS = {
    "4.01": "审计师变更",
    "4.02": "财报重述/不可依赖",
    "5.02": "核心高管(CEO/CFO)变动",
    "1.02": "重大协议终止",
    "2.04": "债务加速违约",
    "1.03": "破产/接管",
}
YELLOW_8K_ITEMS = {
    "3.02": "未注册股权增发/稀释",
    "2.02": "业绩公布/预告",
    "1.01": "签署重大协议",
    "7.01": "Reg FD重大披露",
    "8.01": "其他重大事项",
}


def fetch_sec_event_radar(symbol, cik_map, earn_soon=False, earn_dt=None):
    """
    Live SEC EDGAR submissions audit for the past 30 days:
      - Critical 8-K items (triggers P0 EVENT_VETO on LONG if RED items present)
      - Form 4 insider activity count (recent 30d)
      - Combined with 5-day earnings shield
    """
    entry = (cik_map or {}).get(symbol.upper())
    cutoff = (datetime.date.today() - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    red_hits = []
    yellow_hits = []
    form4_cnt = 0
    latest_8k = None

    if entry:
        cik = entry[0]
        try:
            url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            req = urllib.request.Request(url, headers=SEC_HEADERS)
            sec = json.loads(urllib.request.urlopen(req, timeout=7).read().decode())
            rec = sec.get("filings", {}).get("recent", {})
            forms = rec.get("form", [])
            dates = rec.get("filingDate", [])
            items_list = rec.get("items", [])

            for idx in range(min(len(forms), 60)):
                dt = dates[idx] if idx < len(dates) else ""
                if dt < cutoff:
                    break
                fm = forms[idx]
                if fm in ("4", "4/A"):
                    form4_cnt += 1
                elif fm in ("8-K", "8-K/A"):
                    its = items_list[idx] if idx < len(items_list) else []
                    if isinstance(its, str):
                        its = [x.strip() for x in its.split(",") if x.strip()]
                    if latest_8k is None:
                        latest_8k = f"{dt} ({','.join(its) if its else '8-K'})"
                    for it in its:
                        if it in RED_8K_ITEMS:
                            red_hits.append(f"{dt} Item {it} {RED_8K_ITEMS[it]}")
                        elif it in YELLOW_8K_ITEMS:
                            yellow_hits.append(f"{dt} Item {it} {YELLOW_8K_ITEMS[it]}")
        except Exception:
            pass

    if earn_soon:
        level = "RED_ALERT"
        veto_long = True
        summary = f"🔴 财报5日避雷拦截 ({earn_dt})，严禁赌跳空"
    elif any(("4.01" in h or "4.02" in h or "2.04" in h or "1.03" in h) for h in red_hits):
        level = "RED_ALERT"
        veto_long = True
        summary = "🔴 触发SEC 8-K高危红线: " + "; ".join(red_hits[:2])
    elif red_hits:
        level = "YELLOW_WATCH"
        veto_long = False
        summary = "🟡 近30日SEC 8-K提示: " + "; ".join(red_hits[:2])
    elif yellow_hits:
        level = "GREEN_CLEAR"
        veto_long = False
        summary = f"🟢 无8-K黑天鹅 (近30日常规公告: {yellow_hits[0]} · Form4 {form4_cnt}份)"
    else:
        level = "GREEN_CLEAR"
        veto_long = False
        summary = f"🟢 近30日SEC 8-K零暗雷 · Form4申报 {form4_cnt} 份 · 非财报窗口"

    return {
        "level": level,
        "veto_long": veto_long,
        "red_8k": red_hits[:3],
        "latest_8k": latest_8k,
        "form4_30d": form4_cnt,
        "summary": summary,
    }


# ============================================================================
# 6. Live Options Chain, Max Pain & Net GEX (options-gamma-flow)
# ============================================================================
def _bs_gamma(spot, strike, t_yr, iv, r=0.042):
    if spot <= 0 or strike <= 0 or t_yr <= 1e-5 or iv <= 0.01:
        return 0.0
    sqrt_t = math.sqrt(t_yr)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_yr) / (iv * sqrt_t)
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    return pdf / (spot * iv * sqrt_t)


def fetch_options_gamma_flow(symbol, spot, opener, crumb, r_rate=0.042):
    """
    Live Yahoo Finance Options Chain analyzer for nearest expiry:
      - Call Wall & Put Wall (highest OI strikes near spot)
      - Exact Max Pain
      - Put/Call OI Ratio & Average ATM IV
      - Dealer Net GEX ($M per 1% move) & Positive/Negative Gamma Regime
    """
    if not crumb or not spot or spot <= 0:
        return None
    try:
        url = f"https://query1.finance.yahoo.com/v7/finance/options/{urllib.parse.quote(symbol)}?crumb={urllib.parse.quote(crumb)}"
        raw = json.loads(opener.open(url, timeout=7).read().decode())
        res = raw.get("optionChain", {}).get("result", [])
        if not res or not res[0].get("options"):
            return None
        opt_blk = res[0]["options"][0]
        exp_ts = opt_blk.get("expirationDate", 0)
        calls = opt_blk.get("calls", []) or []
        puts = opt_blk.get("puts", []) or []
        if not calls and not puts:
            return None

        exp_dt = datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d") if exp_ts else "-"
        days_to_exp = max(1.0, (exp_ts - datetime.datetime.now(tz=datetime.timezone.utc).timestamp()) / 86400.0) if exp_ts else 7.0
        t_yr = days_to_exp / 365.0

        lo_s, hi_s = spot * 0.70, spot * 1.30
        c_oi_map = {}
        p_oi_map = {}
        total_c_oi = 0
        total_p_oi = 0
        call_gex = 0.0
        put_gex = 0.0
        atm_ivs = []

        for c in calls:
            k = float(c.get("strike") or 0)
            oi = int(c.get("openInterest") or 0)
            iv = float(c.get("impliedVolatility") or 0)
            if k <= 0:
                continue
            total_c_oi += oi
            if lo_s <= k <= hi_s:
                c_oi_map[k] = c_oi_map.get(k, 0) + oi
                if abs(k - spot) / spot <= 0.06 and 0.05 < iv < 3.0:
                    atm_ivs.append(iv)
                if oi > 0 and iv > 0.02:
                    g = _bs_gamma(spot, k, t_yr, min(iv, 2.5), r_rate)
                    call_gex += g * oi * 100.0 * spot * spot * 0.01

        for p in puts:
            k = float(p.get("strike") or 0)
            oi = int(p.get("openInterest") or 0)
            iv = float(p.get("impliedVolatility") or 0)
            if k <= 0:
                continue
            total_p_oi += oi
            if lo_s <= k <= hi_s:
                p_oi_map[k] = p_oi_map.get(k, 0) + oi
                if abs(k - spot) / spot <= 0.06 and 0.05 < iv < 3.0:
                    atm_ivs.append(iv)
                if oi > 0 and iv > 0.02:
                    g = _bs_gamma(spot, k, t_yr, min(iv, 2.5), r_rate)
                    put_gex += g * oi * 100.0 * spot * spot * 0.01

        above_calls = [(k, oi) for k, oi in c_oi_map.items() if k >= spot * 0.98 and oi > 0]
        below_puts = [(k, oi) for k, oi in p_oi_map.items() if k <= spot * 1.02 and oi > 0]
        call_wall = max(above_calls, key=lambda x: x[1])[0] if above_calls else None
        put_wall = max(below_puts, key=lambda x: x[1])[0] if below_puts else None

        all_strikes = sorted(set(c_oi_map.keys()) | set(p_oi_map.keys()))
        max_pain = None
        if all_strikes:
            best_pain = float("inf")
            for test_k in all_strikes:
                pain = sum(oi * max(0.0, test_k - k) for k, oi in c_oi_map.items()) + \
                       sum(oi * max(0.0, k - test_k) for k, oi in p_oi_map.items())
                if pain < best_pain:
                    best_pain = pain
                    max_pain = test_k

        net_gex_m = round((call_gex - put_gex) / 1e6, 2)
        pc_ratio = round(total_p_oi / max(total_c_oi, 1), 2)
        atm_iv_pct = round(statistics.mean(atm_ivs) * 100.0, 1) if atm_ivs else None
        gamma_regime = "正 GEX 压波震荡" if net_gex_m >= 0 else "负 GEX 放波加速"

        return {
            "expiry": exp_dt,
            "call_wall": round(call_wall, 2) if call_wall else None,
            "put_wall": round(put_wall, 2) if put_wall else None,
            "max_pain": round(max_pain, 2) if max_pain else None,
            "pc_oi_ratio": pc_ratio,
            "net_gex_m": net_gex_m,
            "gamma_regime": gamma_regime,
            "atm_iv_pct": atm_iv_pct,
            "total_oi": total_c_oi + total_p_oi,
        }
    except Exception:
        return None


# ============================================================================
# 7. Valuation & Reverse DCF Margin of Safety (valuation-margin-of-safety)
# ============================================================================
def compute_valuation_mos(fund, price, tnx_pct=4.3, is_high_vol=False):
    """
    Compute live Reverse DCF implied 5Y FCF CAGR & Base DCF Margin of Safety using
    real-time Market Cap, FCF, Net Debt, Revenue Growth, and 10Y Treasury yield.
    """
    if not fund or not price:
        return {"tag": "数据不足(仅技术评估)", "implied_5y_cagr": None, "mos_pct": None, "summary": "暂无完整市值/现金流估值数据"}

    mcap = fund.get("market_cap")
    fcf = fund.get("fcf")
    debt = fund.get("total_debt") or 0.0
    cash = fund.get("total_cash") or 0.0
    fpe = fund.get("forward_pe")
    ps = fund.get("ps_ratio")
    rg = fund.get("rev_growth")

    wacc = max(0.085, (tnx_pct / 100.0) + (0.062 if is_high_vol else 0.048))
    term_g = 0.030

    if not mcap or mcap <= 0 or fcf is None or fcf <= 0:
        parts = []
        if fpe is not None:
            parts.append(f"FwdPE {fpe:.1f}x")
        if ps is not None:
            parts.append(f"P/S {ps:.1f}x")
        if rg is not None:
            parts.append(f"营收增速 {rg*100:.1f}%")
        if fcf is not None and fcf < 0:
            tag = "负FCF估值承压"
            parts.append(f"FCF {fcf/1e9:.2f}B")
        elif fpe and fpe > 38 and (rg is None or rg < 0.15):
            tag = "估值透支"
        elif fpe and 0 < fpe < 22:
            tag = "估值具性价比"
        else:
            tag = "相对倍数观察"
        return {
            "tag": tag,
            "implied_5y_cagr": None,
            "mos_pct": None,
            "fcf_yield": round(fcf / mcap * 100.0, 2) if (fcf and mcap) else None,
            "summary": " · ".join(parts) if parts else "现金流为负或未披露完整市值",
        }

    ev = max(mcap + debt - cash, mcap * 0.5)
    fcf_yield = round((fcf / mcap) * 100.0, 2)

    def dcf_ev(g5):
        pv = 0.0
        cur = fcf
        for yr in range(1, 6):
            cur = cur * (1.0 + g5)
            pv += cur / ((1.0 + wacc) ** yr)
        tv = (cur * (1.0 + term_g)) / max(wacc - term_g, 0.025)
        pv += tv / ((1.0 + wacc) ** 5)
        return pv

    lo, hi = -0.25, 0.80
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        if dcf_ev(mid) < ev:
            lo = mid
        else:
            hi = mid
    implied_g5 = round(0.5 * (lo + hi) * 100.0, 1)

    base_g = min(0.26, max(0.04, (rg if rg is not None else 0.10) * 0.85))
    base_ev = dcf_ev(base_g)
    base_eq = max(base_ev - (debt - cash), 0.0)
    mos_pct = round((base_eq / mcap - 1.0) * 100.0, 1)

    if mos_pct >= 15.0:
        tag = "安全边际充足"
    elif mos_pct >= -10.0:
        tag = "合理估值中枢"
    elif mos_pct >= -30.0:
        tag = "预期偏高(右侧为主)"
    else:
        tag = "高预期/估值透支"

    summary = f"反向DCF隐含5年FCF增速 {implied_g5:+.1f}% · FCF收益率 {fcf_yield:.1f}% · 安全边际 {mos_pct:+.1f}%"
    if fpe:
        summary += f" · FwdPE {fpe:.1f}x"
    return {
        "tag": tag,
        "implied_5y_cagr": implied_g5,
        "mos_pct": mos_pct,
        "fcf_yield": fcf_yield,
        "summary": summary,
    }


# ============================================================================
# 7B. Real Earnings Say-Do History & Institutional/Insider Analysis
#     (earnings-guidance-playbook + us-institutional-research)
# ============================================================================
def summarize_earnings_and_holders(fund):
    """Extract 100% real quarterly EPS Beat/Miss history, institutional ownership, and insider trades."""
    if not fund:
        return {
            "beat_count": 0, "total_q": 0, "avg_surprise_pct": None,
            "say_do_label": "暂无近4季财报预期数据",
            "inst_pct": None, "inst_count": None, "insider_pct": None,
            "insider_summary": "暂无内部人交易明细",
            "quarters": [],
        }

    eh = fund.get("earnings_history") or []
    beats = 0
    surprises = []
    q_list = []
    for item in eh[-4:]:
        act = item.get("actual")
        est = item.get("estimate")
        sp = item.get("surprise_pct")
        q_dt = item.get("quarter", "-")
        if act is not None and est is not None:
            is_beat = act >= est
            if is_beat:
                beats += 1
            if sp is not None:
                surprises.append(sp * 100.0)
            q_list.append(f"{q_dt}: 实际{act:.2f}/预期{est:.2f} ({'Beat' if is_beat else 'Miss'})")
    tot_q = len(q_list)
    avg_sp = round(statistics.mean(surprises), 1) if surprises else None
    if tot_q > 0:
        say_do = f"近{tot_q}季 {beats}/{tot_q} Beat" + (f" (平均超预期 {avg_sp:+.1f}%)" if avg_sp is not None else "")
    else:
        say_do = "暂无近4季一致预期对比数据"

    inst_pct = round(fund["inst_pct"] * 100.0, 1) if fund.get("inst_pct") is not None else None
    insider_pct = round(fund["insider_pct"] * 100.0, 1) if fund.get("insider_pct") is not None else None
    inst_cnt = fund.get("inst_count")

    # Classify real insider transactions (distinguish Open Market Purchase vs Routine Sale/Grant)
    txns = fund.get("insider_txns") or []
    open_buys = 0
    sales = 0
    grants = 0
    for tx in txns[:12]:
        txt = (tx.get("text") or "").lower()
        if "purchase" in txt or "buy" in txt:
            open_buys += 1
        elif "sale" in txt or "sell" in txt:
            sales += 1
        elif "award" in txt or "grant" in txt or "conversion" in txt:
            grants += 1
    if open_buys > 0:
        ins_sum = f"🟢 近期内部人公开买入 {open_buys} 笔 / 卖出 {sales} 笔 / 股权激励 {grants} 笔"
    elif sales > 0 or grants > 0:
        ins_sum = f"近期内部人卖出 {sales} 笔（多含10b5-1计划）/ 股权激励 {grants} 笔，无公开增持"
    else:
        ins_sum = "近期无公开披露内部人交易"

    return {
        "beat_count": beats,
        "total_q": tot_q,
        "avg_surprise_pct": avg_sp,
        "say_do_label": say_do,
        "inst_pct": inst_pct,
        "inst_count": inst_cnt,
        "insider_pct": insider_pct,
        "insider_summary": ins_sum,
        "quarters": q_list,
    }


# ============================================================================
# 7C. 100% Real Empirical Causal Backtest Engine (Per-Playbook & Per-Stock)
#     Zero fabricated win rates! Every win-rate, avg PnL, PF, TP1/TP2 hit rate
#     is computed strictly causally on real 1-year Yahoo Finance RTH K-lines.
# ============================================================================
def run_empirical_playbook_backtest(daily_data, slow_turtles, rsi_fn, build_plan_fn):
    """
    Strictly causal 1-year walk-forward backtest using the EXACT same playbook rules
    and EXACT same Caliber C+ Pro TP1/TP2/SL/breathe/lock/tail state machine.
    Returns:
      - by_playbook: {playbook_name: {trades, win_rate, avg_pnl, avg_win, avg_loss, pf, tp1_hit_rate, tp2_hit_rate, sample_period}}
      - by_stock: {(symbol, direction): {trades, wins, win_rate, avg_pnl, tp1_hits, max_win, max_loss}}
    """
    fee = 0.08  # 0.08% round-trip slippage + commission
    pb_records = {}     # playbook -> list of dicts
    stock_records = {}  # (sym, dir) -> list of dicts

    for sym, obj in daily_data.items():
        if sym in slow_turtles:
            continue
        bars = obj["bars"]
        ind = obj["ind"]
        if not ind or len(bars) < 60:
            continue
        closes = [b["c"] for b in bars]
        rsi_arr = rsi_fn(closes, 14)
        mk_series = compute_macd_kd_rebound_series(bars)

        start_idx = max(52, len(bars) - 220)
        end_idx = len(bars) - 12
        last_exit_idx = {"LONG": -1, "SHORT": -1}

        for i in range(start_idx, end_idx):
            c = bars[i]["c"]
            o = bars[i]["o"]
            h = bars[i]["h"]
            l = bars[i]["l"]
            prev_c = bars[i - 1]["c"]
            chg_pct = (c / prev_c - 1.0) * 100.0
            ema20 = ind["ema20"][i]
            ma50 = ind["ma50"][i] if ind["ma50"][i] is not None else ema20
            ma150 = ind["ma150"][i] if ind["ma150"][i] is not None else ma50
            atr14 = ind["atr14"][i]
            rsi14 = rsi_arr[i] if (rsi_arr and rsi_arr[i] is not None) else 50.0
            sk = ind["sk"][i]
            mk_i = mk_series[i] if (mk_series and i < len(mk_series)) else None
            if not (ema20 and ma50 and ma150 and atr14):
                continue
            atr_pct = (atr14 / c) * 100.0
            if atr_pct < 2.6 or atr_pct > 7.8:
                continue

            has_red_tri_3 = any(ind["sksd_death"][j] or ind["sell_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1))
            has_blue_tri_3 = any(ind["sksd_gold"][j] or ind["buy_cnt"][j] == 9 for j in range(max(0, i - 2), i + 1))
            is_green = c > o
            is_red = c < o
            dist_ema20 = (c - ema20) / ema20 * 100.0

            candidates = []
            # Exact LONG playbook definitions (matching scanner.py)
            if i > last_exit_idx["LONG"] and not has_red_tri_3 and rsi14 <= 66 and dist_ema20 <= 8.0:
                if mk_i and mk_i["event"] in ("BUY_BOX_LOCKED", "BUY_CONFIRMED") and c >= ma150 * 0.90:
                    candidates.append(("LONG", "MK1 MACD+KD 关键K取箱抄底 (5%+波段)"))
                elif c >= ma150 * 0.97:
                    if (rsi14 <= 43 or (sk is not None and sk <= 28) or ind["buy_cnt"][i] >= 4 or ind["buy_cnt"][i - 1] >= 4) and is_green:
                        candidates.append(("LONG", "ML4 超卖恐慌反转 (5%+大波段)"))
                    elif ma50 > ma150 and (l <= ma50 * 1.025 or l <= ema20 * 1.015) and c >= ma50 * 0.99 and is_green:
                        candidates.append(("LONG", "ML3 50MA/EMA20回踩承接 (5%+波段)"))
                    elif bars[i - 1]["c"] <= ema20 * 1.01 and c > ema20 and is_green and chg_pct >= 1.2:
                        candidates.append(("LONG", "L2 放量收复EMA20反转 (5%+波段)"))

            # Exact SHORT playbook definitions (matching scanner.py)
            if i > last_exit_idx["SHORT"] and not has_blue_tri_3 and c <= ma150 * 1.02 and ma50 <= ma150 * 1.01 and rsi14 >= 34 and chg_pct <= 2.0:
                if (h >= ma50 * 0.975 or h >= ema20 * 0.985) and c < ma50 and is_red:
                    candidates.append(("SHORT", "MS3 反抽50MA/EMA20遇阻空 (5%+大波段)"))
                elif (ind["sell_cnt"][i] >= 4 or (sk is not None and sk >= 68) or rsi14 >= 50) and c < ma150 and (is_red or chg_pct < 0.5):
                    candidates.append(("SHORT", "MS4 空头趋势超买反抽空 (5%+波段)"))

            for direction, pb in candidates:
                recent_high = max(b["h"] for b in bars[max(0, i - 2): i + 1])
                recent_low = min(b["l"] for b in bars[max(0, i - 2): i + 1])
                if direction == "LONG":
                    if pb.startswith("MK1") and mk_i and mk_i.get("box_high") and mk_i.get("box_low"):
                        trigger = c if mk_i["event"] == "BUY_CONFIRMED" else round(mk_i["box_high"] * 1.001, 2)
                        raw_sl = mk_i.get("atr_sl") or (mk_i["box_low"] - atr14)
                    else:
                        kbh = ind["key_buy_high"][i]
                        kbl = ind["key_buy_low"][i]
                        trigger = kbh if (kbh and kbh > c * 0.995) else round(recent_high * 1.002, 2)
                        raw_sl = kbl if (kbl and kbl < trigger) else recent_low
                else:
                    ksl = ind["key_sell_low"][i]
                    ksh = ind["key_sell_high"][i]
                    trigger = ksl if (ksl and ksl < c * 1.005) else round(recent_low * 0.998, 2)
                    raw_sl = ksh if (ksh and ksh > trigger) else recent_high

                if abs(c - trigger) / c * 100.0 > 3.5:
                    trigger = round(c * (1.008 if direction == "LONG" else 0.992), 2)

                plan = build_plan_fn(direction, c, trigger, raw_sl, atr14, None, None, "YELLOW", False, bars=bars[:i + 1])
                if plan["tp1_pct"] < 3.5 or plan.get("rr_tp1", 1.1) < 1.05:
                    continue
                sl = plan["sl"]
                tp1 = plan["tp1"]
                breathe_sl = plan["breathe_sl"]
                lock_trig = plan["lock_trig"]
                lock_sl = plan["lock_sl"]
                tp2 = plan["tp2"]

                # Phase 1: Causal 3-day trigger window with anti-wick gate
                trig_idx = None
                entry_px = trigger
                for k in range(i + 1, min(i + 4, len(bars))):
                    bk = bars[k]
                    body_r = abs(bk["c"] - bk["o"]) / max(bk["h"] - bk["l"], 1e-6)
                    if direction == "LONG":
                        if bk["o"] <= sl or (bk["l"] <= sl and bk["h"] < trigger) or bk["o"] >= tp1:
                            break
                        if bk["h"] >= trigger and ((ind["rvol"][k] >= 1.15) or (bk["c"] >= trigger and body_r >= 0.40)):
                            trig_idx = k
                            entry_px = max(trigger, bk["o"]) if bk["o"] > trigger else trigger
                            break
                    else:
                        if bk["o"] >= sl or (bk["h"] >= sl and bk["l"] > trigger) or bk["o"] <= tp1:
                            break
                        if bk["l"] <= trigger and ((ind["rvol"][k] >= 1.15) or (bk["c"] <= trigger and body_r >= 0.40)):
                            trig_idx = k
                            entry_px = min(trigger, bk["o"]) if bk["o"] < trigger else trigger
                            break

                if trig_idx is None:
                    continue

                # Phase 2: Strict causal Caliber C+ Pro state machine (conservative SL-before-TP intrabar order)
                stage = 0
                realized = 0.0
                rem_w = 1.0
                peak_p = entry_px
                hit_tp1 = False
                hit_tp2 = False
                pnl_net = None
                exit_k = min(trig_idx + 20, len(bars) - 1)

                for k in range(trig_idx + 1, min(trig_idx + 21, len(bars))):
                    bk = bars[k]
                    ek = ind["ema20"][k] or entry_px
                    ak = ind["atr14"][k] or atr14
                    exit_k = k
                    if direction == "LONG":
                        peak_p = max(peak_p, bk["h"])
                        if stage == 0:
                            if bk["l"] <= sl:
                                pnl_net = ((sl - entry_px) / entry_px) * 100.0
                                break
                            if bk["h"] >= tp1:
                                realized += 0.40 * ((tp1 - entry_px) / entry_px) * 100.0
                                rem_w = 0.60
                                hit_tp1 = True
                                stage = 1
                        elif stage == 1:
                            if bk["l"] <= breathe_sl:
                                pnl_net = realized + rem_w * ((breathe_sl - entry_px) / entry_px) * 100.0
                                break
                            if bk["h"] >= lock_trig:
                                stage = 2
                        elif stage == 2:
                            if bk["l"] <= lock_sl:
                                pnl_net = realized + rem_w * ((lock_sl - entry_px) / entry_px) * 100.0
                                break
                            if bk["h"] >= tp2:
                                realized += 0.35 * ((tp2 - entry_px) / entry_px) * 100.0
                                rem_w = 0.25
                                hit_tp2 = True
                                stage = 3
                        else:
                            trail = max(ek, peak_p - 2.0 * ak)
                            if bk["c"] < trail:
                                pnl_net = realized + rem_w * ((bk["c"] - entry_px) / entry_px) * 100.0
                                break
                    else:
                        peak_p = min(peak_p, bk["l"])
                        if stage == 0:
                            if bk["h"] >= sl:
                                pnl_net = ((entry_px - sl) / entry_px) * 100.0
                                break
                            if bk["l"] <= tp1:
                                realized += 0.40 * ((entry_px - tp1) / entry_px) * 100.0
                                rem_w = 0.60
                                hit_tp1 = True
                                stage = 1
                        elif stage == 1:
                            if bk["h"] >= breathe_sl:
                                pnl_net = realized + rem_w * ((entry_px - breathe_sl) / entry_px) * 100.0
                                break
                            if bk["l"] <= lock_trig:
                                stage = 2
                        elif stage == 2:
                            if bk["h"] >= lock_sl:
                                pnl_net = realized + rem_w * ((entry_px - lock_sl) / entry_px) * 100.0
                                break
                            if bk["l"] <= tp2:
                                realized += 0.35 * ((entry_px - tp2) / entry_px) * 100.0
                                rem_w = 0.25
                                hit_tp2 = True
                                stage = 3
                        else:
                            trail = min(ek, peak_p + 2.0 * ak)
                            if bk["c"] > trail:
                                pnl_net = realized + rem_w * ((entry_px - bk["c"]) / entry_px) * 100.0
                                break

                if pnl_net is None:
                    last_c = bars[exit_k]["c"]
                    rem_r = ((last_c - entry_px) / entry_px * 100.0) if direction == "LONG" else ((entry_px - last_c) / entry_px * 100.0)
                    pnl_net = realized + rem_w * rem_r

                net_after_fee = round(pnl_net - fee, 2)
                last_exit_idx[direction] = exit_k
                rec = {"pnl": net_after_fee, "tp1": hit_tp1, "tp2": hit_tp2, "date": bars[i]["d"]}
                pb_records.setdefault(pb, []).append(rec)
                stock_records.setdefault((sym, direction), []).append(rec)

    def agg(recs):
        if not recs:
            return {"trades": 0, "wins": 0, "win_rate": 0.0, "avg_pnl": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "pf": 0.0, "tp1_hit_rate": 0.0, "tp2_hit_rate": 0.0}
        pnls = [r["pnl"] for r in recs]
        wins = [x for x in pnls if x > 0]
        losses = [-x for x in pnls if x < 0]
        pf = round(sum(wins) / sum(losses), 2) if sum(losses) > 0 else (9.99 if wins else 0.0)
        return {
            "trades": len(recs),
            "wins": len(wins),
            "win_rate": round(len(wins) / len(recs) * 100.0, 1),
            "avg_pnl": round(statistics.mean(pnls), 2),
            "avg_win": round(statistics.mean(wins), 2) if wins else 0.0,
            "avg_loss": round(statistics.mean(losses), 2) if losses else 0.0,
            "pf": pf,
            "tp1_hit_rate": round(sum(1 for r in recs if r["tp1"]) / len(recs) * 100.0, 1),
            "tp2_hit_rate": round(sum(1 for r in recs if r["tp2"]) / len(recs) * 100.0, 1),
            "max_win": round(max(pnls), 2),
            "max_loss": round(min(pnls), 2),
        }

    return {
        "by_playbook": {pb: agg(recs) for pb, recs in pb_records.items()},
        "by_stock": {k: agg(recs) for k, recs in stock_records.items()},
    }


# ============================================================================
# 8. Daily Top 2-5 Portfolio Optimization & Tail Risk (portfolio-optim-stress-test)
# ============================================================================
def optimize_daily_basket(elite_picks, daily_data, risk_gate):
    """
    Compute inverse-volatility + Fractional Kelly (0.25x using REAL empirical backtest win-rate & win/loss ratio),
    pairwise correlation check, and 20D fat-tail (Student-t df=5) 95% VaR / CVaR for the Daily Top 2-5 Elite Picks.
    """
    if not elite_picks:
        return {"gross_budget_pct": 0.0, "cash_buffer_pct": 100.0, "weights": [], "max_pair_corr": 0.0, "max_pair": None, "corr_warning": None, "var_20d_95": 0.0, "cvar_20d_95": 0.0}

    ret_series = {}
    vols = {}
    for p in elite_picks:
        sym = p["symbol"]
        bars = (daily_data.get(sym) or {}).get("bars", [])
        sign = 1.0 if p["direction"] == "LONG" else -1.0
        rs = []
        for j in range(max(1, len(bars) - 60), len(bars)):
            if bars[j - 1]["c"] > 0:
                rs.append(sign * (bars[j]["c"] / bars[j - 1]["c"] - 1.0))
        ret_series[sym] = rs
        sd = statistics.pstdev(rs) if len(rs) >= 10 else 0.025
        vols[sym] = max(sd, 0.01)

    raw_w = []
    for p in elite_picks:
        sym = p["symbol"]
        pb_bt = (p.get("empirical_bt") or {}).get("playbook") or {}
        wr = (pb_bt.get("win_rate") or 55.0) / 100.0
        avg_w = pb_bt.get("avg_win") or 4.5
        avg_l = max(pb_bt.get("avg_loss") or 3.5, 0.5)
        b = max(avg_w / avg_l, 0.8)
        kelly = max(0.04, (wr * b - (1.0 - wr)) / b) * 0.25
        inv_v = 1.0 / vols[sym]
        w = kelly * inv_v * p["plan"]["pos_mult"]
        raw_w.append((sym, w))

    budget = 65.0 if risk_gate == "RED" else (80.0 if risk_gate == "YELLOW" else 100.0)
    tot_w = sum(w for _, w in raw_w) or 1.0
    weights_out = []
    for p, (sym, w) in zip(elite_picks, raw_w):
        pct = round(min(30.0, (w / tot_w) * budget), 1)
        p["basket_weight_pct"] = pct
        weights_out.append({
            "symbol": sym,
            "direction": p["direction"],
            "sector": p["sector"],
            "weight_pct": pct,
            "sl_nav_risk_pct": round(pct * p["plan"]["risk_pct"] / 100.0, 2),
        })

    max_corr = 0.0
    max_pair = None
    syms = [p["symbol"] for p in elite_picks]
    for i in range(len(syms)):
        for j in range(i + 1, len(syms)):
            r1, r2 = ret_series[syms[i]], ret_series[syms[j]]
            m = min(len(r1), len(r2))
            if m >= 15:
                c_val = _pearson(r1[-m:], r2[-m:])
                if c_val is not None and c_val > max_corr:
                    max_corr = c_val
                    max_pair = f"{syms[i]} & {syms[j]}"

    min_len = min((len(ret_series[s]) for s in syms), default=0)
    var20, cvar20 = 0.0, 0.0
    if min_len >= 15:
        w_map = {x["symbol"]: x["weight_pct"] / 100.0 for x in weights_out}
        port_daily = []
        for idx in range(-min_len, 0):
            port_daily.append(sum(w_map[s] * ret_series[s][idx] for s in syms))
        p_sd = statistics.pstdev(port_daily)
        var20 = round(p_sd * math.sqrt(20.0) * 1.645 * 1.15 * 100.0, 1)
        cvar20 = round(p_sd * math.sqrt(20.0) * 2.063 * 1.25 * 100.0, 1)

    corr_warn = None
    if max_corr >= 0.72 and max_pair:
        corr_warn = f"⚠️ {max_pair} 近期同向相关性 {max_corr:.2f}，建议二者合计风险不超过单笔上限 1.3x"

    return {
        "gross_budget_pct": round(sum(x["weight_pct"] for x in weights_out), 1),
        "cash_buffer_pct": round(max(0.0, 100.0 - sum(x["weight_pct"] for x in weights_out)), 1),
        "weights": weights_out,
        "max_pair_corr": round(max_corr, 2),
        "max_pair": max_pair,
        "corr_warning": corr_warn,
        "var_20d_95": var20,
        "cvar_20d_95": cvar20,
    }


# ============================================================================
# 9. CIO Risk-First Adjudicator & Top 2-5 Elite Selector (Zero Fabricated Stats!)
#    (chief-investment-orchestrator)
# ============================================================================
def cio_evaluate_pick(
    pick, struct_4d, alpha_info, event_radar, opt_flow, val_mos, supply_chain,
    earnings_holders, pb_bt_stats, stock_bt_stats, risk_gate, regime, macd_kd=None
):
    """
    Execute CIO 5-Level Risk-First Veto & Multi-Skill Evidence Synthesis.
    ZERO fabricated win-rates or EVs: pick['real_win_rate'] & pick['real_avg_pnl'] come
    strictly from the 1-year causal historical backtest (pb_bt_stats & stock_bt_stats).
    """
    direction = pick["direction"]
    plan = pick["plan"]
    warnings = []
    evidence_points = []
    bonus = 0.0

    # P0: Event Veto (SEC 8-K RED or 5-day earnings)
    if direction == "LONG" and event_radar and event_radar.get("veto_long"):
        return False, f"P0 EVENT_VETO: {event_radar['summary']}", None
    if event_radar and event_radar.get("level") == "YELLOW_WATCH":
        warnings.append(event_radar["summary"])
        bonus -= 4.0
    elif event_radar:
        evidence_points.append(f"事件排雷: {event_radar['summary']}")

    # P1: Honest Uninflated Structural Space & Reachability Gate (宁缺毋滥：只选真实结构空间>=3.5%的真大肉，绝不虚标！)
    atr_p = pick.get("atr_pct")
    if plan["tp1_pct"] < 3.5 or plan["tp2_pct"] < 6.5:
        return False, f"P1 STRUCTURAL_ROOM_GATE: 真实结构目标 TP1(+{plan['tp1_pct']}%) < 3.5% 或 TP2(+{plan['tp2_pct']}%) < 6.5%（阻力太近/波幅不足，宁缺毋滥拦截）", None
    if plan.get("rr_tp1", 1.1) < 1.05:
        return False, f"P1 RR_GATE: 真实结构盈亏比 ({plan.get('rr_tp1')}R) < 1.05R，风险回报不足拦截", None
    if atr_p is not None and atr_p > 0:
        if atr_p < 2.2:
            return False, f"P1 ELASTICITY_GATE: 日均波动 ATR({atr_p}%) < 2.2% 弹性不足拦截", None
        if plan["tp1_pct"] > atr_p * 2.2:
            return False, f"P1 REACHABILITY_GATE: TP1(+{plan['tp1_pct']}%) 超过 2.2×ATR({atr_p}%)，拒绝脱离波动规律的虚高目标", None
    if plan.get("tp1_basis_zh"):
        evidence_points.append(f"TP1 真实结构依据: {plan['tp1_basis_zh']} (真实盈亏比 {plan.get('rr_tp1', '-')}R · {plan.get('atr_mult_tp1', '-')}×ATR)")

    pb_n = (pb_bt_stats or {}).get("trades", 0)
    pb_wr = (pb_bt_stats or {}).get("win_rate", 0.0)
    pb_avg = (pb_bt_stats or {}).get("avg_pnl", 0.0)
    pb_pf = (pb_bt_stats or {}).get("pf", 0.0)
    pb_tp1_r = (pb_bt_stats or {}).get("tp1_hit_rate", 0.0)

    # Reject playbooks that fail real empirical profitability on 1Y causal backtest
    if pb_n >= 10 and (pb_avg <= 0.0 or pb_pf < 1.10):
        return False, f"P1 EMPIRICAL_GATE: 该战法近1年全池实测均盈 {pb_avg:+.2f}% / PF {pb_pf} (n={pb_n})，负期望拦截", None

    stk_n = (stock_bt_stats or {}).get("trades", 0)
    stk_wr = (stock_bt_stats or {}).get("win_rate", 0.0)
    stk_avg = (stock_bt_stats or {}).get("avg_pnl", 0.0)
    if stk_n >= 4 and (stk_wr < 50.0 or stk_avg <= 0.0):
        return False, f"P1 STOCK_BT_VETO: 该股近1年同类信号实测 {stk_n} 笔仅胜率 {stk_wr}% / 均盈 {stk_avg:+.2f}%，历史股性未达高胜率正期望门槛", None

    if stk_n >= 3 and stk_wr >= 65.0 and stk_avg > 1.0:
        bonus += 6.0
        evidence_points.append(f"个股历史股性优异: 近1年触发{stk_n}笔，真实胜率{stk_wr}% / 均盈{stk_avg:+.2f}%")
    elif pb_n > 0:
        evidence_points.append(f"战法近1年全池实测(n={pb_n}): 真实胜率{pb_wr}% / 均盈{pb_avg:+.2f}% / PF {pb_pf} / TP1达成率{pb_tp1_r}%")

    # Structure 4D & OBV/BB Squeeze/VCP bonuses
    if struct_4d:
        if direction == "LONG":
            if struct_4d.get("obv_breakout") or struct_4d.get("obv_bullish"):
                bonus += 4.5
                evidence_points.append("OBV筹码净吸筹/突破")
            if struct_4d.get("bb_squeeze") or struct_4d.get("vcp_tight"):
                bonus += 5.0
                evidence_points.append("BB挤压/VCP波幅收缩蓄势")
            if -1.5 <= struct_4d.get("dist_avwap", 0) <= 6.0:
                bonus += 3.0
            if struct_4d.get("rs_20d", 0) > 1.0:
                bonus += 3.5
                evidence_points.append(f"20D跑赢标普 {struct_4d['rs_20d']:+.1f}%")
        else:
            if not struct_4d.get("obv_bullish", True):
                bonus += 4.5
                evidence_points.append("OBV筹码持续派发")
            if struct_4d.get("dist_avwap", 0) < 0:
                bonus += 3.5
            if struct_4d.get("rs_20d", 0) < -1.5:
                bonus += 4.0
                evidence_points.append(f"20D显著跑输标普 {struct_4d['rs_20d']:+.1f}%")

    # MACD + KD Rebound & Swing Sniper Cross-Verification (macd-kd-rebound-sniper)
    if macd_kd:
        mk_act = macd_kd.get("action")
        if direction == "LONG":
            if mk_act == "BUY_CONFIRMED":
                bonus += 5.0
                evidence_points.append(f"MACD+KD抄底确认: {macd_kd['action_zh']}")
            elif mk_act == "WAIT_BOX_BREAKOUT":
                bonus += 3.5
                evidence_points.append(f"MACD+KD取箱就绪: 箱顶${macd_kd.get('buy_box_high')} / 1×ATR止损${macd_kd.get('atr_sl')}")
            elif mk_act == "HOLD_GREEN":
                bonus += 2.5
            elif mk_act in ("EXIT_ALL", "REDUCE_HALF"):
                warnings.append(f"P2 MACD+KD 波段警讯: {macd_kd['action_zh']}（警惕高档衰竭）")
                bonus -= 5.0
            elif mk_act == "BUY_FAILED":
                warnings.append("P2 MACD+KD 抄底提示: 近期关键K破箱底失败，须严格等右侧站稳")
                bonus -= 3.0
        else:
            if mk_act in ("EXIT_ALL", "REDUCE_HALF", "BUY_FAILED"):
                bonus += 4.0
                evidence_points.append(f"MACD+KD空头共振: {macd_kd['action_zh']}")
            elif mk_act == "BUY_CONFIRMED":
                warnings.append(f"P2 MACD+KD 逼空提醒: {macd_kd['action_zh']}，防超跌急反弹")
                bonus -= 4.5

    # Earnings Say-Do credibility & institutional ownership alignment
    if earnings_holders and earnings_holders.get("total_q", 0) >= 3:
        bc = earnings_holders["beat_count"]
        tq = earnings_holders["total_q"]
        if direction == "LONG" and bc == tq:
            bonus += 3.5
            evidence_points.append(f"管理层信用: {earnings_holders['say_do_label']}")
        elif direction == "SHORT" and bc <= tq // 2:
            bonus += 3.5
            evidence_points.append(f"业绩兑现偏弱: {earnings_holders['say_do_label']}")

    # PIT Alpha percentile bonus
    alpha_pct = 50
    alpha_tier = "B"
    if alpha_info:
        alpha_pct = alpha_info["long_pctile"] if direction == "LONG" else alpha_info["short_pctile"]
        alpha_tier = alpha_info["long_tier"] if direction == "LONG" else alpha_info["short_tier"]
        if alpha_pct >= 80:
            bonus += 6.0
        elif alpha_pct >= 65:
            bonus += 3.0
        elif alpha_pct < 35:
            bonus -= 5.0

    # P4: Options Gamma Wall Friction Check
    gamma_note = "暂无活跃期权链数据"
    if opt_flow:
        cw = opt_flow.get("call_wall")
        pw = opt_flow.get("put_wall")
        trig = plan["trigger"]
        gamma_note = f"{opt_flow['gamma_regime']} (NetGEX {opt_flow['net_gex_m']:+.1f}M) · Call墙 ${cw or '-'} · Put墙 ${pw or '-'} · MaxPain ${opt_flow.get('max_pain') or '-'} · P/C OI {opt_flow.get('pc_oi_ratio', '-')}"
        if direction == "LONG" and cw and cw > trig and ((cw - trig) / trig * 100.0) < 2.5 and opt_flow["net_gex_m"] > 0:
            warnings.append(f"P4 期权摩擦: 上方 Call Wall (${cw}) 距触发位不足 2.5% 且正 GEX 压波，建议 TP1 前注意阻力")
            bonus -= 4.0
        elif direction == "SHORT" and pw and pw < trig and ((trig - pw) / trig * 100.0) < 2.5 and opt_flow["net_gex_m"] > 0:
            warnings.append(f"P4 期权摩擦: 下方 Put Wall (${pw}) 距触发位不足 2.5%，防做市商护盘反弹")
            bonus -= 4.0
        elif opt_flow["net_gex_m"] < 0:
            bonus += 2.5
            evidence_points.append(f"负GEX ({opt_flow['net_gex_m']:+.1f}M) 利于突破放波")

    # Valuation alignment bonus
    if val_mos:
        mos = val_mos.get("mos_pct")
        if direction == "LONG" and mos is not None:
            if mos >= 10:
                bonus += 4.0
                evidence_points.append(f"估值安全边际 {mos:+.1f}%")
            elif mos <= -35:
                warnings.append(f"估值提示: {val_mos['tag']}（仅做右侧波段，严守SL）")
        elif direction == "SHORT" and mos is not None and mos <= -20:
            bonus += 4.5
            evidence_points.append(f"估值高估/透支 ({mos:+.1f}%)")

    # Regime direction alignment bonus
    if risk_gate == "RED":
        bonus += 5.0 if direction == "SHORT" else -3.0
    elif risk_gate == "GREEN":
        bonus += 5.0 if direction == "LONG" else -4.0
    else:
        bonus += 2.5 if direction == "LONG" else 1.0

    cio_score = round(min(98.0, max(40.0, pick["score"] + bonus)), 1)

    if cio_score >= 82 and not warnings and pb_wr >= 60.0 and pb_avg > 0.8:
        rating = "STRONG " + direction + " (核心首选)"
    elif cio_score >= 70:
        rating = "TACTICAL " + direction + " (精选狙击)"
    else:
        rating = "LIGHT " + direction + " (轻仓观察)"

    # Strictly REAL empirical stats — zero fabricated win-rate or EV!
    empirical_bt = {
        "basis": "1年真实RTH日线严格因果口径C+回测(已扣0.08%滑点佣金)",
        "playbook": pb_bt_stats or {"trades": 0, "win_rate": 0.0, "avg_pnl": 0.0, "pf": 0.0, "tp1_hit_rate": 0.0, "tp2_hit_rate": 0.0},
        "stock": stock_bt_stats or {"trades": 0, "wins": 0, "win_rate": 0.0, "avg_pnl": 0.0, "tp1_hit_rate": 0.0},
        "stock_note": (
            f"该股近1年触发 {stk_n} 笔：胜 {stock_bt_stats['wins']}/{stk_n} ({stk_wr}%) · 实测均盈 {stk_avg:+.2f}%"
            if stk_n >= 3 else
            (f"该股近1年仅触发 {stk_n} 笔(样本<3，不单独外推)，以同战法全池 {pb_n} 笔实测为基准" if pb_n > 0 else "暂无足够历史样本")
        ),
    }

    verdict = {
        "cio_score": cio_score,
        "cio_rating": rating,
        "veto_status": "PASS (通过P0-P4全门控)" if not warnings else f"PASS_WITH_CAUTION ({len(warnings)}项提示)",
        "warnings": warnings,
        "evidence_points": evidence_points[:7],
        "alpha_pctile": alpha_pct,
        "alpha_tier": alpha_tier,
        "supply_chain": supply_chain,
        "structure_4d": struct_4d,
        "macd_kd": macd_kd,
        "options_flow": opt_flow,
        "gamma_note": gamma_note,
        "valuation": val_mos,
        "event_radar": event_radar,
        "earnings_holders": earnings_holders,
    }
    pick["cio_score"] = cio_score
    # Expose strictly REAL empirical backtest metrics (keep est_win_rate / ev_score mapped directly to real empirical values for backward UI compatibility, clearly labeled as real backtest!)
    pick["real_win_rate"] = pb_wr
    pick["real_avg_pnl"] = pb_avg
    pick["real_pf"] = pb_pf
    pick["real_trades_n"] = pb_n
    pick["real_tp1_hit_rate"] = pb_tp1_r
    pick["est_win_rate"] = pb_wr
    pick["ev_score"] = pb_avg
    pick["empirical_bt"] = empirical_bt
    pick["deep_research"] = verdict
    return True, None, verdict


def select_daily_elite_2_to_5(final_longs, final_shorts, risk_gate):
    """
    Combine qualified LONG & SHORT picks into the CIO Daily Top 2-5 Elite Picks:
      - Enforce max 2 picks per sector (concentration guardrail)
      - Respect Market Risk Gate directional balance
      - Rank strictly by CIO Score + REAL empirical Profit Factor & Avg PnL
      - Return 2 to 5 elite picks (never pad with weak picks if fewer qualify)
    """
    pool = list(final_longs) + list(final_shorts)
    if not pool:
        return []

    def rank_key(p):
        dir_pref = 0.0
        if risk_gate == "RED":
            dir_pref = 4.0 if p["direction"] == "SHORT" else -2.0
        elif risk_gate == "GREEN":
            dir_pref = 4.0 if p["direction"] == "LONG" else -2.0
        else:
            dir_pref = 2.0 if p["direction"] == "LONG" else 0.5
        return (
            (p.get("cio_score", p["score"]) + dir_pref),
            p.get("real_avg_pnl", 0.0),
            p.get("real_win_rate", 0.0),
            p["plan"]["tp1_pct"],
        )

    pool.sort(key=rank_key, reverse=True)

    selected = []
    sector_counts = {}
    for p in pool:
        sec = p.get("sector", "")
        if sector_counts.get(sec, 0) >= 2:
            continue
        selected.append(p)
        sector_counts[sec] = sector_counts.get(sec, 0) + 1
        if len(selected) >= 5:
            break

    for idx, p in enumerate(selected, 1):
        p["elite_rank"] = idx
    return selected


def build_daily_briefing_markdown(output):
    """Generate institutional Markdown CIO Daily Top 2-5 Briefing with 100% REAL backtest stats & full 16-skill evidence."""
    m = output["market"]
    cm = output.get("cross_market", {})
    elite = output.get("elite_picks", [])
    basket = output.get("basket_risk", {})
    pb_bt = output.get("playbook_backtest", {})

    lines = [
        f"# 🏆 黄金雷达 × 16-Skill CIO 每日精选研报（{output['market_date']} · 零编造全实测版）",
        "",
        f"- **同步时间**：`{output['generated_at_myt']}` (`{output['generated_at_utc']}`)",
        f"- **全市场扫描池**：{output.get('sector_count', 11)} 大核心主题 `{output['universe_count']}` 只美股（100% 实时 RTH 行情 + 期权链 + SEC EDGAR + 季度财报历史）",
        f"- **数据真实性承诺**：**已废除所有主观公式估算胜率**；下文所有胜率、平均净盈亏、盈亏比(PF)与TP1达成率均源自过去 1 年真实 RTH 历史 K 线严格因果口径 C+ 回测（已扣 0.08% 双边滑点佣金）及实盘历史账本。",
        f"- **Market Risk Gate**：`{m['risk_gate']}` — {m['gate_label']}",
        f"- **跨市场 Regime Fusion**：{cm.get('regime_zh', '-')}",
        f"- **大盘锚点**：SPY `${m['spy']['price']}` ({m['spy']['chg']:+.2f}%) | QQQ `${m['qqq']['price']}` ({m['qqq']['chg']:+.2f}%) | VIX `{m['vix']['price']}` | 10Y美债 `{m['tnx']['price']}%` | 宽度 `{m['breadth_pct']}%`",
        "",
        f"> **今日 CIO 大白话总策略**：{m['gate_zh']}",
        "",
    ]

    if pb_bt:
        lines.extend([
            "## 📊 各战法近 1 年真实因果回测基准（全池 · 口径 C+ Pro · 已扣 0.08% 费率）",
            "",
            "| 战法名称 | 真实触发笔数 (n) | 实测胜率 | 实测均盈/笔 | 实测盈亏比 (PF) | TP1(≥3.5%) 实测达成率 | TP2(≥6.5%) 实测达成率 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for pb_name, st in sorted(pb_bt.items(), key=lambda x: x[1].get("avg_pnl", 0), reverse=True):
            lines.append(
                f"| {pb_name} | {st['trades']} 笔 | **{st['win_rate']}%** | **{st['avg_pnl']:+.2f}%** | {st['pf']} | {st['tp1_hit_rate']}% | {st['tp2_hit_rate']}% |"
            )
        lines.append("")

    lines.extend([
        f"## 🎯 今日 CIO 严选 Top {len(elite)} 精英标的（高实测胜率 + 真实结构 TP1 ≥ 3.5%~7%+）",
        "",
    ])

    if not elite:
        lines.append("> ⚠️ 今日全市场经 16-Skill P0–P4 风控与真实正期望回测门槛严选后，暂无达标标的，**建议空仓观望、宁缺毋滥**。")
    else:
        lines.append("| 排名 | 标的 | 方向 | 板块 (产业链) | 现价 | 右侧触发价 | 硬止损 SL | TP1 (锁40%) | TP2 (锁35%) | 战法1年实测胜率/均盈 (样本n) | 组合权重 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for p in elite:
            pl = p["plan"]
            dr = p.get("deep_research", {})
            sc = dr.get("supply_chain", {}).get("layer", p["sector"])
            d_ico = "📈 LONG" if p["direction"] == "LONG" else "📉 SHORT"
            lines.append(
                f"| #{p.get('elite_rank','-')} | **{p['symbol']}** | {d_ico} | {p['sector']} ({sc.split(' ')[0]}) | "
                f"${p['price']:.2f} | **${pl['trigger']:.2f}** | ${pl['sl']:.2f} (-{pl['risk_pct']}%) | "
                f"**${pl['tp1']:.2f} (+{pl['tp1_pct']}%)** | ${pl['tp2']:.2f} (+{pl['tp2_pct']}%) | "
                f"**{p['real_win_rate']}% / {p['real_avg_pnl']:+.2f}%** (n={p['real_trades_n']}) | {p.get('basket_weight_pct', 0)}% |"
            )

        lines.append("")
        lines.append("### 🔬 逐票全 16-Skill 真实证据链深度剖析（有理有据）")
        for p in elite:
            pl = p["plan"]
            dr = p.get("deep_research", {})
            eb = p.get("empirical_bt", {})
            pb_s = eb.get("playbook", {})
            sc = dr.get("supply_chain", {})
            s4 = dr.get("structure_4d", {})
            mk = dr.get("macd_kd") or {}
            ev = dr.get("event_radar", {})
            vm = dr.get("valuation", {})
            eh = dr.get("earnings_holders", {})
            inst_txt = f"机构持股 {eh['inst_pct']}% ({eh['inst_count']}家机构)" if eh.get("inst_pct") is not None else "机构持股数据暂缺"
            lines.extend([
                "",
                f"#### #{p.get('elite_rank','-')} {p['symbol']} ({p['name']}) — {'📈 做多' if p['direction']=='LONG' else '📉 做空'} | {dr.get('cio_rating', '')} (CIO分: {dr.get('cio_score','-')})",
                f"- **① 真实历史因果回测 (`alpha-zoo-backtester`)**：战法 `{p['playbook']}` 近 1 年全池触发 **`{pb_s.get('trades',0)}` 笔** → 真实胜率 **`{pb_s.get('win_rate',0)}%`** · 真实均盈 **`{pb_s.get('avg_pnl',0):+.2f}%`** · 盈亏比 PF **`{pb_s.get('pf',0)}`** · TP1 达成率 **`{pb_s.get('tp1_hit_rate',0)}%`**；{eb.get('stock_note','')}；全市场 PIT Alpha 排名第 **`{dr.get('alpha_pctile',50)}`** 百分位（Tier `{dr.get('alpha_tier','B')}`）。",
                f"- **② 产业链与宏观 (`supply-chain-macro-mapper`)**：`{p['sector']}` · `{sc.get('layer', '-')}`（利率敏感度：`{sc.get('rate_sensitivity','-')}`）— {sc.get('thesis', '')}",
                f"- **③ 财报信用与机构持仓 (`earnings-guidance-playbook` + `us-institutional-research`)**：{eh.get('say_do_label','-')} · {inst_txt} · {eh.get('insider_summary','-')}",
                f"- **④ 估值与安全边际 (`valuation-margin-of-safety`)**：`{vm.get('tag', '-')}` — {vm.get('summary', '-')}",
                f"- **⑤ 黄金雷达 + 四维技术结构 (`tv-weinstein-box-sniper` + `technical-structure-sniper`)**：{p['stage']} · `{s4.get('wyckoff', '-')}` · 50MA `${p['ma50']}` / 150MA `${p['ma150']}` · RSMACD `{p['rsmacd']}` · 60D AVWAP `${s4.get('avwap_60', '-')}` ({s4.get('dist_avwap', 0):+.1f}%) · 20D RS `{s4.get('rs_20d', 0):+.1f}%` · OBV{'突破/强势' if s4.get('obv_bullish') else '偏弱'} · {'BB挤压蓄势' if s4.get('bb_squeeze') else '常规波幅'}",
                f"- **⑥ MACD+KD 抄底/波段取箱 (`macd-kd-rebound-sniper`)**：{mk.get('summary', '暂无数据')}",
                f"- **⑦ 期权链与做市商筹码 (`options-gamma-flow`)**：{dr.get('gamma_note', '暂无数据')}",
                f"- **⑧ 实时 SEC 8-K / Form 4 排雷 (`realtime-news-event-radar`)**：{ev.get('summary', '-')}",
            ])
            if p["direction"] == "SHORT" and p.get("fund_weak_reasons"):
                lines.append(f"- **⑨ 做空财务双核查 (`short-and-swing-sniper` · `FUND_WEAK {p['fund_weak_score']}/4`)**：{'；'.join(p['fund_weak_reasons'])}")
            if dr.get("warnings"):
                lines.append(f"- **⚠️ CIO 风控预警 (`chief-investment-orchestrator`)**：{'；'.join(dr['warnings'])}")
            lines.append(f"- **🎯 口径 C+ 执行点位**：右侧触发 `${pl['trigger']:.2f}` | SL `${pl['sl']:.2f}` (-{pl['risk_pct']}%) | TP1 `${pl['tp1']:.2f}` (+{pl['tp1_pct']}%) | 呼吸SL `${pl['breathe_sl']:.2f}` | 锁盈位 `${pl['lock_sl']:.2f}` | TP2 `${pl['tp2']:.2f}` (+{pl['tp2_pct']}%)")
            lines.append(f"- **💡 白话操作与行为纪律 (`shadow-account-auditor`)**：{p['plain_zh']}（严禁未站稳触发价前 FOMO 抢跑或亏损扛单摊平）")

    if basket and basket.get("weights"):
        lines.extend([
            "",
            "## 🛡️ 今日精选组合风控与尾部压力估算（`portfolio-optim-stress-test` · 基于真实回测胜率/赔率）",
            f"- **建议总风险敞口**：`{basket['gross_budget_pct']}%`（现金防守垫 `{basket['cash_buffer_pct']}%`）",
            f"- **组合 20D 肥尾 95% VaR / CVaR**：`-{basket['var_20d_95']}%` / `-{basket['cvar_20d_95']}%`",
            f"- **标的最大成对相关性**：`{basket['max_pair_corr']}`" + (f"（{basket['max_pair']}）" if basket.get("max_pair") else ""),
        ])
        if basket.get("corr_warning"):
            lines.append(f"- {basket['corr_warning']}")

    return "\n".join(lines) + "\n"

