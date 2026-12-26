# ⚡ 在 Google Cloud VPS (`golden-radar-24h`) 接入 Moomoo LV3 实时行情（官方 CLI · 免 OpenD 免存密码）

Moomoo 2026 官方已推出新一代 **`moomoo CLI` + OAuth 2.1 REST API**，相比传统 OpenD 体验与安全性提升 10 倍：
- **零密码驻留 VPS**：走浏览器 OAuth 2.1 授权，**只勾选 `quote:read`（仅读取行情，零下单权限）**，本地以 AES-GCM 加密自动续期令牌。
- **零 OpenD 内存负担**：仅占 ~10 MB 内存（旧版 OpenD 需 ~400 MB），在 GCP 永久免费 `e2-micro` 上丝滑飞快。
- **全功能支持**：实时美股报价（盘前/盘中/盘后/**24h 夜盘**）、5m/1h/1D/1W K 线、**LV3 买卖盘口大单墙**（Telegram `/check TSLA` 直接显示买墙/卖墙与买卖盘口比）。
- **自动兜底**：授权到期或网络抖动时自动无缝降级回 Yahoo Finance，24h Telegram 推送绝不中断。

---

## 只需 1 行命令完成 Moomoo 账号授权

VPS 环境与官方 `moomoo` CLI 已自动安装就绪，只需打开 GCP 网页 **SSH** 窗口，输入这 **1 行命令**：

```bash
sudo moomoo-login
```

按屏幕提示 4 步完成（全程 1 分钟）：
1. 终端会打印一个 `https://...` 的 Moomoo 官方授权网址。
2. 复制该网址在你电脑或手机浏览器打开，正常登录你的 Moomoo 账号。
3. 授权页面**只勾选 `quote:read`（只读行情权限）**，点击确认授权。
4. 确认后浏览器会跳转到一个显示「无法访问此网站」的 `http://127.0.0.1:xxxx/callback?code=...` 页面——**这是正常现象！** 把浏览器地址栏里的**完整网址**复制粘贴回黑色 SSH 窗口按回车，脚本会自动保存加密令牌、重启黄金雷达并打印实时测试结果！

完成后，去手机 Telegram 发一句 `/check NVDA`，看到 **`(⚡Moomoo LV3)`** 与 **`📘 Moomoo LV3 盘口: 买墙 / 卖墙`** 即大功告成！
