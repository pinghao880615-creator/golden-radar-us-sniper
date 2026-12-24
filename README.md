# 黄金雷达 · 15-Skill CIO × 7周期趋势预测 × 全时段 ORB × 5大冠军策略

覆盖 **Nasdaq 100、AI / 算力、科技综合、半导体、硬体 / 光模块、软体 / 云、通信 / 传媒、核电 / 电力、医疗 / 生物科技、虚拟货币相关、网络安全** 共 **11 大美股主题（~300 只核心美股）**，默认**零第三方依赖（纯 Python 3 标准库）**，100% 实时真实数据（Yahoo Finance / 可选 **Moomoo OpenD 毫秒实时 + 24h夜盘** + **TradingView 0延迟 Webhook** + SEC EDGAR 官方财报）：

1. **🎯 每日精选推荐（15-Skill CIO × 口径 C+ 波段引擎）**：自动筛选 11 大板块高胜率做多/做空标的、1年真实因果回测与历史闭环账本。
2. **🔮 7周期趋势预测 & 防反走止损诊断（`5m / 15m / 30m / 1h / 4h / 1D / 1W`）**：
   - 在全部 7 个周期同步运行主图黄金雷达脚本（`TD九转 + SKSD + GVR + RSMACD + 50/150MA + 动态锁线`）与日内 `ORB / VWAP`。
   - 专门解决「**看着在跌买跌却暴涨、找不到止损点、分不清反弹还是持续反走**」：给出 **反弹/反转风险温度计 (0–100)** 与 **SL1 紧止损 / SL2 标准防洗盘止损 / SL3 趋势彻底证伪底线** 三级精准止损价。
3. **⚡ 全时段 ORB 双向雷达（04:00–20:00 ET）+ TradingView 0延迟 Webhook**：
   - 覆盖盘前 ETH、09:30–09:45 ORB 构建、09:45–16:00 全天主盘与 16:00–20:00 盘后异动；内置冠军版 TradingView Pine Script v5（[`pine/orb_dual_radar_v5.pine`](pine/orb_dual_radar_v5.pine)）。
   - VPS 开放 `POST /api/tv-webhook` 接口：收到 TradingView 0 延迟警报后自动跑 **7周期防反走体检 + 三级止损** 并秒推 Telegram。
4. **🏆 5 大冠军交易策略融合引擎（2020–2025 USIC 冠军战法）**：
   - **Brian Shannon / Lance Breitstein 锚定 VWAP（AVWAP）三锚点防轧空**；
   - **Qullamaggie 20日 `ADR%` 波动弹性 & `≤1×ADR` 止损质检 + `EP` 事件跳空放量狙击**；
   - **Oliver Kell `SPY/QQQ 20 EMA` 大盘周期门控 & 8阶段价格周期状态机**；
   - **Goverdhan Gajjala 量价需求比（`vol_demand_15m/1d`）**；
   - **Martin Luk（2025 USIC +969.8%）0.5% 冠军风控、周线 `EMA9/21` + 15m AVWAP 回踩/空头狙击与快止盈铁律**。
5. **🔌 多源实时行情架构（Moomoo OpenD 优先 + Yahoo 自动无感降级）**：
   - [`market_data_provider.py`](market_data_provider.py) 支持在 VPS 开启 `MOOMOO_ENABLED=1` 接入 Moomoo OpenD 毫秒级实时 LV1/LV2 与 **24h 美股夜盘**；未开启或断线时自动切回 Yahoo Finance，保证 24/7 永不中断。
6. **☁️ 24/7 VPS 云端托管 & Telegram 持仓防轧空盯盘**：彻底解放本地电脑，完整教程见 [`deploy/VPS_GUIDE.md`](deploy/VPS_GUIDE.md)。

---

## 一、在线访问（手机 / 电脑打开即用）
- 网页地址：`https://pinghao880615-creator.github.io/golden-radar-us-sniper/`
- **云端全自动更新时间**：每个美股交易日 **05:30 MYT（美股收盘后）** 与 **21:30 MYT（美股盘前）** 自动运行 GitHub Actions 更新 11 大板块精选股、5m ORB 快照与 7 周期预测矩阵。

## 二、VPS 24/7 云端部署（电脑关机也能 24 小时推送）

完整步骤（含 VPS 选型、Caddy 自动 HTTPS 接 TradingView Webhook、Moomoo OpenD 接入）请看 👉 **[`deploy/VPS_GUIDE.md`](deploy/VPS_GUIDE.md)**。

Ubuntu 22.04 / 24.04 VPS 最简 3 行命令一键托管（开机自启 + 崩溃自动重启）：
```bash
git clone https://github.com/pinghao880615-creator/golden-radar-us-sniper.git
cd golden-radar-us-sniper
sudo bash deploy/install_vps.sh
# 如需同时安装 Moomoo SDK：sudo bash deploy/install_vps.sh --with-moomoo
```
或使用 Docker Compose：
```bash
cp .env.example .env && nano .env
docker compose up -d --build
```

## 三、Telegram 手机端 24 小时常用指令

| 指令 | 作用 |
| :--- | :--- |
| `/check TSLA` | **24h 随时秒查任意美股**：输出 `5m/15m/30m/1h/4h/1D/1W` 预测方向、5大冠军指标、反弹迹象风险度与 **SL1/SL2/SL3 三级止损价** |
| `/pos SHORT TSLA 395` | **开启做空持仓防暴涨盯盘**：出现反弹预警（TD买7–9/SKSD金叉/站回AVWAP/VWAP）或逼近止损立即推 Telegram |
| `/pos LONG NVDA 140` | **开启做多持仓防破位盯盘** |
| `/pos` / `/close TSLA` | 查看当前所有盯盘持仓 / 平仓移出盯盘 |
| `/sync` | 一键导入今日黄金雷达多空精选股到全时段监控池 |
| `/list` | 查看当前监控列表、持仓与美股交易阶段 |
| `/add LLY HIMS` / `/del AAPL` | 增删监控标的（与网页端共享 `watchlist_config.json`） |
| `/mode full` / `/mode rth` | 切换推送窗口：`full`（盘前 04:00–盘后 20:00 ET，默认）或 `rth`（仅盘中 09:30–16:00 ET） |
| `/equity 50000` / `/risk 0.5` | 动态调整资金规模与单笔风险比例（推荐冠军档 0.5%） |
