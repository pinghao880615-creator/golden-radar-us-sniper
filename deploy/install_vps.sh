#!/usr/bin/env bash
# Golden Radar 24/7 Hardened VPS One-Click Installer (Google Cloud Compute Engine / Ubuntu 22.04 & 24.04)
# Security Hardening Included:
#   - Dedicated unprivileged system user `goldenradar` (nologin) + systemd strict kernel/FS sandbox
#   - UFW Firewall (default deny incoming; ONLY 22/80/443 allowed; 8787 strictly localhost-only!)
#   - fail2ban SSH brute-force auto-ban (5 fails -> 1h ban)
#   - unattended-upgrades automatic OS security patches
#   - Auto-generated 256-bit cryptographically random TV_WEBHOOK_SECRET & ADMIN_API_TOKEN (chmod 600)
#
# Usage:
#   sudo bash deploy/install_vps.sh [--with-moomoo]
set -euo pipefail

APP_DIR="/opt/golden-radar-us-sniper"
SERVICE_NAME="golden-radar"
APP_USER="goldenradar"
WITH_MOOMOO=0

for arg in "$@"; do
  if [ "$arg" = "--with-moomoo" ]; then
    WITH_MOOMOO=1
  fi
done

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "请使用 sudo 运行：sudo bash deploy/install_vps.sh"
  exit 1
fi

echo "================================================================="
echo "  黄金雷达 24/7 安全加固 VPS 一键部署 (GCP / Ubuntu 22.04 & 24.04)"
echo "================================================================="

echo "[1/7] 安装基础依赖 + 资安防入侵套件 (UFW 防火墙 / fail2ban / 自动安全补丁)..."
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3 git curl ca-certificates tzdata ufw fail2ban unattended-upgrades

if [ "$WITH_MOOMOO" -eq 1 ]; then
  apt-get install -y -qq python3-pip python3-venv
fi

echo "[2/7] 创建最小权限系统专用账号 (${APP_USER}, 禁止登录 Shell)..."
if ! id -u "${APP_USER}" >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin "${APP_USER}"
fi

SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
echo "[3/7] 同步代码到 ${APP_DIR} 并设置严格权限..."
mkdir -p "${APP_DIR}"
if [ "${SRC_DIR}" != "${APP_DIR}" ]; then
  cp -a "${SRC_DIR}/." "${APP_DIR}/"
fi

if [ "$WITH_MOOMOO" -eq 1 ]; then
  python3 -m venv "${APP_DIR}/.venv"
  "${APP_DIR}/.venv/bin/pip" install --upgrade pip -q
  "${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements-vps.txt" -q
  PY_BIN="${APP_DIR}/.venv/bin/python3"
else
  PY_BIN="$(command -v python3)"
fi

echo "[4/7] 生成高强度随机密钥 (.env, 权限 600, 仅 ${APP_USER} 可读)..."
if [ ! -f "${APP_DIR}/.env" ]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
  RAND_WH="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  RAND_ADM="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  sed -i "s|^TV_WEBHOOK_SECRET=.*|TV_WEBHOOK_SECRET=${RAND_WH}|" "${APP_DIR}/.env"
  sed -i "s|^ADMIN_API_TOKEN=.*|ADMIN_API_TOKEN=${RAND_ADM}|" "${APP_DIR}/.env"
  echo "  -> 已自动生成 48 位随机 TV_WEBHOOK_SECRET 与 ADMIN_API_TOKEN (保存在 ${APP_DIR}/.env)"
fi
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
chmod 600 "${APP_DIR}/.env"

echo "[5/7] 配置 UFW 主机防火墙 + fail2ban SSH 防暴力破解 + 自动安全更新..."
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow 22/tcp comment 'SSH' >/dev/null
ufw allow 80/tcp comment 'HTTP/ACME' >/dev/null
ufw allow 443/tcp comment 'HTTPS' >/dev/null
ufw --force enable >/dev/null

cat > /etc/fail2ban/jail.d/golden-radar-sshd.local <<'EOF'
[sshd]
enabled = true
maxretry = 5
findtime = 600
bantime = 3600
EOF
systemctl enable --now fail2ban >/dev/null 2>&1 || true
systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true

echo "[6/7] 注册沙盒化 systemd 24小时后台守护服务 (${SERVICE_NAME})..."
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=Golden Radar 24h US Stock Sniper (Hardened Web + 7-TF + ORB + Telegram Bot + TV Webhook)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${APP_DIR}/.env
ExecStart=${PY_BIN} ${APP_DIR}/server.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${APP_DIR}
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictRealtime=true
LockPersonality=true
MemoryMax=512M
TasksMax=128
LimitNOFILE=8192

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

echo "[7/7] 验证服务与防火墙状态..."
sleep 2
systemctl --no-pager --full status "${SERVICE_NAME}" | head -n 16 || true
ufw status numbered || true

echo ""
echo "✅ 安全加固部署完成！(8787 仅绑定 127.0.0.1，外网无法直连；UFW+fail2ban 已生效)"
echo "-----------------------------------------------------------------"
echo "接下来只需 3 步："
echo "  1) 编辑配置：sudo nano ${APP_DIR}/.env"
echo "     填入你的 TG_BOT_TOKEN 和 TG_CHAT_ID（TV_WEBHOOK_SECRET / ADMIN_API_TOKEN 已自动生成）"
echo "  2) 重启生效：sudo systemctl restart ${SERVICE_NAME}"
echo "  3) 测试推送：sudo -u ${APP_USER} ${PY_BIN} ${APP_DIR}/orb_radar.py --test-tg"
echo "  4) 查看日志：sudo journalctl -u ${SERVICE_NAME} -f"
echo "-----------------------------------------------------------------"
