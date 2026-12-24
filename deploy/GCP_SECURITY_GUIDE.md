# 🛡️ Google Cloud (GCP) 24/7 VPS 架设 + 企业级防 DDoS / 防入侵安全指南

本指南专为把 **黄金雷达 24h Telegram 推送 + TradingView Webhook + 可选 Moomoo OpenD** 架设在 **Google Cloud Compute Engine** 上设计，采取 **5 层纵深防御（Defense-in-Depth）**，彻底杜绝端口裸奔、SSH 爆破、慢速 Slowloris DDoS、Webhook 伪造与资源耗尽攻击。

---

## 一、五层防 DDoS / 防黑客架构总览

| 防御层级 | 防护措施 | 防御目标 |
| :--- | :--- | :--- |
| **第 1 层：边缘抗 DDoS（Cloudflare 免费版）** | 域名开启 Cloudflare 橙云代理（Proxy）+ Under Attack / WAF 规则，**彻底隐藏 GCP VPS 真实公网 IP** | 拦截 L3/L4 SYN Flood、UDP 放大与 L7 CC 流量洪水 |
| **第 2 层：GCP VPC 云防火墙（零信任）** | **不放行 `8787` 端口**；**不向 `0.0.0.0/0` 放行 SSH `22` 端口**（改用 Google **IAP 隧道 `35.235.240.0/20`** 登录）；仅放行 `443`（最佳做法：仅允许 Cloudflare IP 段 + TradingView 官方 4 IP） | 杜绝全网扫描器与 SSH 爆破机器人接触服务器 |
| **第 3 层：反向代理层（Caddy HTTPS）** | 自动 Let's Encrypt TLS 1.3 + HSTS + **64KB 请求体上限** + **TradingView 官方 4 IP 白名单** + 网页看板 **Basic Auth 密码锁** | 阻断大包攻击、未授权访问网页与伪造 Webhook |
| **第 4 层：应用层自防（`server.py`）** | 默认仅监听 `127.0.0.1:8787`；**10s Socket 超时抗 Slowloris**；**最多 32 并发连接信号量**；**单 IP 滑动窗口限流 (60/min, 重接口 15/min)**；**10 次鉴权失败自动封 IP 15 分钟**；**`ADMIN_API_TOKEN` + `TV_WEBHOOK_SECRET` 常量时间校验**；Telegram HTML 严格转义防注入 | 防止 OOM 崩溃、慢速连接拖死、暴力破解与注入攻击 |
| **第 5 层：OS / 进程沙盒（Ubuntu + systemd）** | 专用无登录权限账号 `goldenradar` + `systemd` 严格沙盒（`ProtectSystem=strict` / `NoNewPrivileges` / `MemoryMax=512M` / `TasksMax=128`）+ **UFW** + **fail2ban** + **自动安全补丁** | 即使极端情况下进程异常，攻击者也无法提权或污染系统 |

---

## 二、Google Cloud 机型选择（最省钱 & 极稳）

1. **免费 / 极低成本方案（纯 Yahoo + TradingView + Telegram 24h）**：
   - 区域：**`us-east1`（南卡罗来纳）** 或 **`us-central1`（爱荷华）** 或 **`us-west1`（俄勒冈）**
   - 机型：**`e2-micro`**（2 vCPU 共享 / 1 GB RAM，**包含在 GCP 永久免费层 Always Free 内**）
   - 硬盘：30 GB 标准永久性磁盘（Ubuntu 24.04 LTS）
2. **叠加 Moomoo OpenD 毫秒实时 + 24h 美股夜盘方案**：
   - 区域：**`asia-southeast1`（新加坡）**（马来西亚直连 & Moomoo MY 延迟最低）
   - 机型：**`e2-small`**（2 GB RAM，约 \$12–\$14/月，建议同时在 GCP Billing 设置 **\$15 预算警报**）

---

## 三、GCP 控制台 5 分钟零漏洞开服步骤

### 第 1 步：创建安全加固的 Compute Engine VM
在 Google Cloud Console → **Compute Engine → VM instances → Create instance**：
1. **Machine type**：选 `e2-micro`（美东 `us-east1` 免费层）或 `e2-small`（新加坡 `asia-southeast1`）。
2. **Boot disk**：选 **Ubuntu 24.04 LTS**（Standard persistent disk 30GB）。
3. **Firewall**：仅勾选 **Allow HTTPS traffic**（若要 Caddy 申请 Let's Encrypt 证书可顺带勾 Allow HTTP traffic；**绝对不要在 GCP 防火墙放行 8787**）。
4. **Security → Shielded VM**：保持 **Secure Boot + vTPM + Integrity Monitoring** 全部开启。
5. **推荐（最高安全）**：在 VM 的 Metadata 添加 `enable-oslogin=TRUE`，并在 **VPC network → Firewall** 删除默认的 `default-allow-ssh`（来源 `0.0.0.0/0`），改为仅允许 Google IAP IP 段 `35.235.240.0/20` 访问 `tcp:22`——之后直接点 GCP 控制台的 **SSH 按钮** 即可加密登录，黑客连你的 22 端口都扫不到！

### 第 2 步：SSH 登录后一键执行安全加固部署
```bash
git clone https://github.com/pinghao880615-creator/golden-radar-us-sniper.git
cd golden-radar-us-sniper
sudo bash deploy/install_vps.sh
# 若要同时启用 Moomoo OpenD 实时源，改用：
# sudo bash deploy/install_vps.sh --with-moomoo
```
脚本会自动完成：
- 创建无 Shell 专用账号 `goldenradar`
- 自动生成 48 位高强度随机 `TV_WEBHOOK_SECRET` 与 `ADMIN_API_TOKEN`（`chmod 600`）
- 启动 `UFW` 防火墙（仅放行 22/80/443，屏蔽 8787）+ `fail2ban` + `unattended-upgrades`
- 注册沙盒化 `systemd` 24/7 开机自启守护服务

### 第 3 步：填入 Telegram 密钥并测试推送
```bash
sudo nano /opt/golden-radar-us-sniper/.env
# 仅需填入 TG_BOT_TOKEN 和 TG_CHAT_ID，保存退出后重启：
sudo systemctl restart golden-radar

# 测试推送（立刻在手机 Telegram 收到验证消息）：
sudo -u goldenradar python3 /opt/golden-radar-us-sniper/orb_radar.py --test-tg
```

### 第 4 步：配置 Caddy 自动 HTTPS + Cloudflare 免费防 DDoS（如需接 TradingView Webhook）
1. 将你的域名 DNS `A 记录` 指向 GCP VM 的静态外部 IP，并在 **Cloudflare** 开启橙色云朵（免费防 DDoS + 隐藏真实 VPS IP）。
2. 在 VPS 安装 Caddy 并套用加固模板：
   ```bash
   sudo apt-get install -y caddy
   caddy hash-password --plaintext '这里填你的强密码'
   sudo cp /opt/golden-radar-us-sniper/deploy/Caddyfile.example /etc/caddy/Caddyfile
   sudo nano /etc/caddy/Caddyfile   # 填入域名与上面生成的密码哈希
   sudo systemctl reload caddy
   ```
3. 在 TradingView 创建警报：
   - 贴入 `pine/orb_dual_radar_v5.pine`，把 `.env` 里自动生成的 `TV_WEBHOOK_SECRET` 填入指标参数。
   - Webhook URL 填写：`https://你的域名/api/tv-webhook`。

---

## 四、日常运维与安全自检命令
```bash
sudo systemctl status golden-radar                 # 查看 24h 服务状态
sudo journalctl -u golden-radar -n 50 --no-pager   # 查看推送与安全拦截日志
sudo fail2ban-client status sshd                   # 查看被拦截的 SSH 暴力破解 IP
sudo ufw status verbose                            # 确认 8787 未对外暴露
curl -s http://127.0.0.1:8787/api/status | python3 -m json.tool
```
