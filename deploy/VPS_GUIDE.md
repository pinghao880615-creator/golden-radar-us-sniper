# ☁️ 黄金雷达 24/7 VPS 云端托管指南（彻底解放本地电脑）

本系统纯 Python 零重型依赖，VPS 常驻内存仅 **~50MB**（即使叠加 Moomoo OpenD 也仅需 **1GB RAM**），部署后本地电脑可随时关机，Telegram 推送、7 周期 `/check` 诊股、TradingView 0延迟 Webhook 全部 **24 小时永不掉线**。

---

## 一、VPS 选购建议（新手最优解）

| 场景 | 推荐配置 | 推荐机房 | 参考成本 |
| :--- | :--- | :--- | :--- |
| **纯 Yahoo + TradingView Webhook + Telegram 24h** | 1 vCPU / 1GB RAM / Ubuntu 24.04 | **美东（New York / Virginia）**（离美股和 Yahoo 延迟最低） | \$4–\$6/月（DigitalOcean / Vultr / Hetzner / LightNode）或 Oracle Cloud 免费层 |
| **叠加 Moomoo OpenD 毫秒实时 + 24h 美股夜盘** | 1–2 vCPU / 2GB RAM / Ubuntu 24.04 | **新加坡（Singapore）**（直连 Moomoo MY 极稳，马来西亚访问面板也快） | \$6–\$10/月 |

---

## 二、方式 A：Ubuntu 一键 systemd 托管（最简单，3 分钟上线）

SSH 登录你的 VPS 后直接粘贴以下 3 行：

```bash
git clone https://github.com/pinghao880615-creator/golden-radar-us-sniper.git
cd golden-radar-us-sniper
sudo bash deploy/install_vps.sh
# 若计划接入 Moomoo OpenD，改用：sudo bash deploy/install_vps.sh --with-moomoo
```

然后填入 Telegram 密钥并重启生效：

```bash
sudo nano /opt/golden-radar-us-sniper/.env
# 填入 TG_BOT_TOKEN、TG_CHAT_ID、TV_WEBHOOK_SECRET（自定义任意安全随机串）
sudo systemctl restart golden-radar

# 测试 Telegram 是否立刻收到消息：
cd /opt/golden-radar-us-sniper && python3 orb_radar.py --test-tg
```

常用运维命令：
```bash
sudo systemctl status golden-radar       # 查看运行状态
sudo journalctl -u golden-radar -f       # 实时查看日志与 Webhook/推送记录
sudo systemctl restart golden-radar      # 修改 .env 后重启
```

---

## 三、方式 B：Docker Compose 24/7 托管

```bash
git clone https://github.com/pinghao880615-creator/golden-radar-us-sniper.git
cd golden-radar-us-sniper
cp .env.example .env && nano .env
touch watchlist_config.json && echo '{}' > watchlist_config.json

# 纯 Yahoo + TradingView 模式启动：
docker compose up -d --build

# 如需内置 Moomoo SDK：
INSTALL_MOOMOO=1 docker compose up -d --build
```

---

## 四、接入 TradingView 0延迟 Webhook（推荐！）

> **重要提醒**：TradingView 官方规定 Webhook **只允许推送到 80 或 443 端口**（强烈建议用 443 HTTPS）。

1. **在 VPS 一键安装 Caddy 自动 HTTPS 反代**（Ubuntu）：
   ```bash
   sudo apt-get install -y caddy
   sudo cp /opt/golden-radar-us-sniper/deploy/Caddyfile.example /etc/caddy/Caddyfile
   sudo nano /etc/caddy/Caddyfile   # 把 radar.yourdomain.com 改成你的域名（或取消注释 :80 直接用 IP）
   sudo systemctl reload caddy
   ```
   *(确保 VPS 防火墙放行 80 / 443 端口：`sudo ufw allow 80,443/tcp`)*

2. **在 TradingView 创建 0 延迟警报**：
   - 将仓库中的 `pine/orb_dual_radar_v5.pine` 贴入 TradingView 5m 图表。
   - 在指标参数「VPS Webhook 密钥」中填入你 `.env` 里的 `TV_WEBHOOK_SECRET`。
   - 点击「创建警报」→ 条件选择 **「任何 alert() 函数调用」**。
   - 在「通知」页勾选 **Webhook URL**，填入：
     `https://你的域名/api/tv-webhook`（若没配密钥或想放 URL 参数，也支持 `?token=你的密钥`）。
   - 触发后：TradingView 0 延迟通知 VPS → VPS 自动并发跑 **7 周期黄金雷达 + 5 大冠军策略（AVWAP/ADR%/Kell/Gajjala）+ SL1/SL2/SL3 止损** → 3 秒内推送到你的 Telegram！

---

## 五、接入 Moomoo OpenD 毫秒实时 + 24h 美股夜盘（可选）

1. 在同一台 Ubuntu VPS 上下载官方 Linux 无界面版 **Moomoo OpenD**（官网 OpenAPI 文档页下载 `Moomoo_OpenD-CLI_*_Ubuntu`），按官方指引配置 `FutuOpenD.xml`（开启 `api_port=11111` 并完成一次手机验证登录，之后用 `systemd` 或 `tmux` 后台常驻）。
2. 在 `/opt/golden-radar-us-sniper/.env` 开启：
   ```env
   MOOMOO_ENABLED=1
   MOOMOO_HOST=127.0.0.1
   MOOMOO_PORT=11111
   MOOMOO_EXTENDED=1
   ```
   *(若用 Docker Compose 跑雷达、宿主机跑 OpenD，请将 `MOOMOO_HOST` 设为 `host.docker.internal`)*
3. 重启服务后访问 `/api/data-source` 或打开网页「⚡ 全时段 ORB 双向雷达」页签，右上角显示 **`⚡ Moomoo OpenD 毫秒实时`** 即已接管。如果 OpenD 临时断线或重启，系统自带 45 秒熔断器会**自动无感降级回 Yahoo Finance**，永不中断推送。
