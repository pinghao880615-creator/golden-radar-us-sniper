#!/usr/bin/env bash
# Golden Radar 24/7 VPS One-Click Installer (Ubuntu 22.04 / 24.04)
# Usage:
#   sudo bash deploy/install_vps.sh [--with-moomoo]
set -euo pipefail

APP_DIR="/opt/golden-radar-us-sniper"
SERVICE_NAME="golden-radar"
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

echo "============================================================"
echo "  黄金雷达 24/7 VPS 一键托管部署 (Ubuntu systemd 常驻守护)"
echo "============================================================"

apt-get update -qq
apt-get install -y -qq python3 git curl ca-certificates tzdata

if [ "$WITH_MOOMOO" -eq 1 ]; then
  echo "[1/5] 安装 optional Moomoo OpenD Python SDK..."
  apt-get install -y -qq python3-pip python3-venv
else
  echo "[1/5] 零第三方依赖模式（纯 Python 3 标准库，极低内存占用 ~50MB）"
fi

SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
echo "[2/5] 同步代码到 ${APP_DIR}..."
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

echo "[3/5] 检查 .env 环境变量配置..."
if [ ! -f "${APP_DIR}/.env" ]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
  chmod 600 "${APP_DIR}/.env"
  echo "  -> 已创建 ${APP_DIR}/.env，请立即填入 TG_BOT_TOKEN、TG_CHAT_ID 与 TV_WEBHOOK_SECRET！"
fi

echo "[4/5] 注册 systemd 24小时后台守护服务 (${SERVICE_NAME})..."
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=Golden Radar 24h US Stock Sniper (Web + 7-TF + ORB + Telegram Bot + TV Webhook)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${APP_DIR}/.env
ExecStart=${PY_BIN} ${APP_DIR}/server.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

echo "[5/5] 验证服务状态..."
sleep 2
systemctl --no-pager --full status "${SERVICE_NAME}" | head -n 18 || true

echo ""
echo "✅ 部署完成！电脑现在可以彻底关机，VPS 将 24/7 全自动运行。"
echo "------------------------------------------------------------"
echo "接下来只需 2 步："
echo "  1) 编辑配置：sudo nano ${APP_DIR}/.env"
echo "     填入 TG_BOT_TOKEN、TG_CHAT_ID（可选填 TV_WEBHOOK_SECRET / MOOMOO_ENABLED=1）"
echo "  2) 重启生效：sudo systemctl restart ${SERVICE_NAME}"
echo "  3) 测试推送：cd ${APP_DIR} && ${PY_BIN} orb_radar.py --test-tg"
echo "  4) 查看实时日志：sudo journalctl -u ${SERVICE_NAME} -f"
echo "------------------------------------------------------------"
