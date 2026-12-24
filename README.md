# 黄金雷达 · TD九转 × 口径C+ × 7周期趋势预测 × 全时段 ORB 雷达

覆盖 **Nasdaq 100、AI / 算力、科技综合、半导体、硬体 / 光模块、软体 / 云、通信 / 传媒、核电 / 电力、虚拟货币相关、网络安全** 共 10 大美股主题，**零第三方依赖（纯 Python 3 标准库）**，100% 实时真实数据（Yahoo Finance RTH+ETH K线 + SEC EDGAR 官方 10-K/10-Q 财报）：

1. **🎯 每日精选推荐（口径 C+ 波段引擎）**：自动筛选 10 大板块高胜率做多/做空标的 + 历史推荐闭环账本。
2. **🔮 7周期趋势预测 & 防反走止损诊断（`5m / 15m / 30m / 1h / 4h / 1D / 1W`）**：
   - 在全部 7 个周期同步运行主图黄金雷达脚本（`TD九转 + SKSD + GVR + RSMACD + 50/150MA + 动态锁线`）与日内 `ORB / VWAP`。
   - 专门解决「**看着在跌买跌却暴涨、找不到止损点、分不清反弹还是持续反走**」：给出 **反弹/反转风险温度计 (0–100)** 与 **SL1 紧止损 / SL2 标准防洗盘止损 / SL3 趋势彻底证伪底线** 三级精准止损价。
3. **⚡ 全时段 ORB 双向雷达（04:00–20:00 ET）**：覆盖盘前 ETH、09:30–09:45 ORB 构建、09:45–16:00 全天主盘与 16:00–20:00 盘后异动；内置冠军版 TradingView Pine Script v5（[`pine/orb_dual_radar_v5.pine`](pine/orb_dual_radar_v5.pine)）。
4. **🏆 5 大冠军交易策略融合引擎（2020–2025 USIC 冠军战法）**：
   - **Brian Shannon / Lance Breitstein 锚定 VWAP（AVWAP）三锚点防轧空**（近5日波段高点/低点/昨收 AVWAP，自动识别空头被套与筹码翻转）；
   - **Qullamaggie 20日 `ADR%` 波动弹性 & `≤1×ADR` 止损质检** + **Episodic Pivot（EP）事件跳空放量狙击**；
   - **Oliver Kell `SPY/QQQ 20 EMA` 大盘周期门控 & 8阶段价格周期状态机**（Wedge Pop / EMA Crossback / Exhaustion / Reversal）；
   - **Goverdhan Gajjala 量价需求比（`vol_demand_15m/1d`）** 识别缩量诱空/放量承接；
   - **Martin Luk（2025 USIC +969.8%）0.5% 冠军风控、周线 `EMA9/21` + 15m AVWAP 回踩/空头狙击与快止盈铁律**。
5. **🤖 24/7 Telegram 提醒推送 & 持仓防轧空盯盘**：全时段自动推送 ORB 突破、EP 催化剂、Martin Luk 狙击点、7周期强共振、持仓反弹预警与止损警报，休市期间 **24 小时秒回 `/check 代码` 诊股**。

---

## 一、在线访问（手机 / 电脑打开即用）
- 网页地址：`https://pinghao880615-creator.github.io/golden-radar-us-sniper/`
- **云端全自动更新时间**：每个美股交易日 **05:30 MYT（美股收盘后）** 与 **21:30 MYT（美股盘前）** 自动运行 GitHub Actions 更新精选股、5m ORB 快照与 7 周期预测矩阵。

## 二、开启全时段 24h Telegram 推送 + 本地实时看板（3 步零依赖）

```bash
# 第 1 步：复制环境变量模板并填入你的 TG_BOT_TOKEN 与 TG_CHAT_ID
cp .env.example .env
# (用任意编辑器把 @BotFather 的 Token 和 @userinfobot 的 Chat ID 填进 .env)

# 第 2 步：发送一条测试消息确认 Telegram 已连通
python3 orb_radar.py --test-tg

# 第 3 步：一键启动网页 (http://127.0.0.1:8787) + 全时段 Telegram 机器人双引擎
chmod +x run_24h_radar.sh
./run_24h_radar.sh
```

> **24 小时不关机挂机建议（VPS / 云服务器 / 常开电脑）**：
> ```bash
> tmux new -s radar './run_24h_radar.sh'        # 同时运行网页 + 24h Telegram 机器人
> # 或仅挂机 Telegram 机器人（极低内存占用）：
> tmux new -s radar './run_24h_radar.sh --bot'
> ```

## 三、Telegram 手机端 24 小时常用指令

| 指令 | 作用 |
| :--- | :--- |
| `/check TSLA` | **24h 随时秒查任意美股**：输出 `5m/15m/30m/1h/4h/1D/1W` 预测方向、反弹迹象风险度与 **SL1/SL2/SL3 三级止损价** |
| `/pos SHORT TSLA 395` | **开启做空持仓防暴涨盯盘**：出现反弹预警（TD买7–9/SKSD金叉/站回VWAP）或逼近止损立即推 Telegram |
| `/pos LONG NVDA 140` | **开启做多持仓防破位盯盘** |
| `/pos` / `/close TSLA` | 查看当前所有盯盘持仓 / 平仓移出盯盘 |
| `/sync` | 一键导入今日黄金雷达多空精选股到全时段监控池 |
| `/list` | 查看当前监控列表、持仓与美股交易阶段 |
| `/add AMD META` / `/del AAPL` | 增删监控标的（与网页端共享 `watchlist_config.json`） |
| `/mode full` / `/mode rth` | 切换推送窗口：`full`（盘前 04:00–盘后 20:00 ET，默认）或 `rth`（仅盘中 09:30–16:00 ET） |
| `/equity 50000` / `/risk 1.0` | 动态调整资金规模与单笔风险比例 |
