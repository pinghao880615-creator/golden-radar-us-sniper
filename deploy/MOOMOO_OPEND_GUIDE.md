# ⚡ 在 Google Cloud VPS (`golden-radar-24h`) 上接入 Moomoo OpenD LV3 完整指南

接入 **Moomoo OpenD + LV3** 后，你的黄金雷达机器人将自动解锁：
- **毫秒级美股实时行情**（彻底摆脱 Yahoo 限流与延迟）
- **盘前 + 盘中 + 盘后 + 美股 24h 夜盘**全时段连续报价
- **LV3 实时买卖盘口深度与大单支撑/阻力墙**（Telegram 发 `/check TSLA` 直接显示 **买墙 / 卖墙 / 买卖盘口比**！）
- **45 秒自动熔断兜底**：如果 OpenD 重启或需要重新验证，系统会自动无缝降级回 Yahoo Finance，24h 推送永不中断。

---

## 第 1 步：在 VPS 更新代码并运行一键安装脚本

在 GCP 控制台点开 `golden-radar-24h` 的 **SSH** 按钮，执行：

```bash
cd /opt/golden-radar-us-sniper
sudo git pull origin main
sudo bash deploy/install_moomoo_opend.sh
```
*(脚本会自动为 `e2-micro` 创建 1GB 防 OOM 虚拟内存、安装官方 `moomoo-api` SDK、生成仅监听 `127.0.0.1:11111` 的安全 `FutuOpenD.xml` 模板，并把 `.env` 设为 `MOOMOO_ENABLED=1`、`MOOMOO_LV3=1`。)*

---

## 第 2 步：上传官方 Linux Ubuntu 版 Moomoo OpenD 到 VPS

1. 在你电脑浏览器打开 Moomoo OpenAPI 官方下载页：`https://www.moomoo.com/download/OpenAPI`
2. 下载 **Linux (Ubuntu) 命令行版**（例如 `Moomoo_OpenD-CLI_*_Ubuntu*.tar.gz`）。
3. 在 GCP 网页 SSH 窗口右上角点击 **「UPLOAD FILE」**，把刚才下载的 `.tar.gz` 文件传到 VPS（默认上传到你的家目录 `~/`）。
4. 在 SSH 窗口解压到 `/opt/moomoo-opend`：
   ```bash
   sudo tar -xzf ~/Moomoo_OpenD*.tar.gz -C /opt/moomoo-opend --strip-components=1
   # 确认可执行文件名是 Moomoo_OpenD（若原名是 FutuOpenD 或在子目录内，可建软链接）：
   ls -la /opt/moomoo-opend
   sudo chown -R goldenradar:goldenradar /opt/moomoo-opend
   ```

---

## 第 3 步：安全填入账号密码 MD5 并完成一次性 2FA 验证

1. 在本地或 VPS 上计算你 Moomoo 登录密码的 32 位小写 MD5（不在配置文件存明文密码）：
   ```bash
   python3 -c 'import getpass, hashlib; print(hashlib.md5(getpass.getpass("Moomoo Password: ").encode()).hexdigest())'
   ```
2. 编辑 `/opt/moomoo-opend/FutuOpenD.xml`（仅本机 `127.0.0.1:11111`，权限 `600`）：
   ```bash
   sudo nano /opt/moomoo-opend/FutuOpenD.xml
   ```
   把 `<login_account>` 改成你的 Moomoo ID（或邮箱/手机号），把 `<login_pwd_md5>` 改成上面算出的 32 位 MD5，保存退出（`Ctrl+O` → `Enter` → `Ctrl+X`）。
3. **前台运行一次完成短信/App 验证码登录**：
   ```bash
   sudo -u goldenradar /opt/moomoo-opend/Moomoo_OpenD -cfg_file=/opt/moomoo-opend/FutuOpenD.xml
   ```
   - 终端提示输入手机/邮箱验证码时，输入 `input_phone_verify_code -code=123456`（按屏幕提示命令操作）完成一次设备信任。
   - 看到监听 `127.0.0.1:11111` 成功后，按 `Ctrl + C` 退出前台。

---

## 第 4 步：启动 24/7 后台常驻并验证 LV3 实时行情

```bash
sudo systemctl enable --now moomoo-opend
sudo systemctl restart golden-radar

# 验证是否已切换到 ⚡ Moomoo OpenD LV3 毫秒实时：
sudo -u goldenradar /opt/golden-radar-us-sniper/.venv/bin/python3 /opt/golden-radar-us-sniper/market_data_provider.py
```

看到输出 `"active_provider": "MOOMOO_OPEND"` 且手机 Telegram 发 `/check NVDA` 出现 **`(⚡Moomoo LV3)`** 与 **`📘 Moomoo LV3 盘口: 买墙/卖墙`**，即彻底打通！
