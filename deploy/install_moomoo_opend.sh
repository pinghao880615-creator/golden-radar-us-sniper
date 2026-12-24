#!/usr/bin/env bash
# Moomoo OpenD LV3 + Python SDK Hardened Setup Script for Golden Radar VPS (Ubuntu 22.04/24.04)
# Usage:
#   sudo bash /opt/golden-radar-us-sniper/deploy/install_moomoo_opend.sh
#   sudo bash /opt/golden-radar-us-sniper/deploy/install_moomoo_opend.sh --tar /tmp/Moomoo_OpenD_*.tar.gz
set -euo pipefail

APP_DIR="/opt/golden-radar-us-sniper"
OPEND_DIR="/opt/moomoo-opend"
APP_USER="goldenradar"
TAR_FILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tar)
      TAR_FILE="${2:-}"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "请使用 sudo 运行：sudo bash ${APP_DIR}/deploy/install_moomoo_opend.sh"
  exit 1
fi

echo "================================================================="
echo "  Moomoo OpenD LV3 实时行情 + 24h美股夜盘 安全接入安装脚本"
echo "================================================================="

# 1. Ensure 1GB swap on e2-micro (1GB RAM) so pip install & OpenD never OOM
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "${MEM_MB}" -lt 1800 ] && [ ! -f /swapfile ]; then
  echo "[1/5] 检测到内存 ${MEM_MB}MB (e2-micro)，自动创建 1GB Swap 防止 OOM..."
  fallocate -l 1G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
else
  echo "[1/5] 内存/Swap 检查通过 (${MEM_MB}MB RAM)"
fi

# 2. Install moomoo-api into isolated venv under APP_DIR
echo "[2/5] 安装官方 moomoo-api Python SDK 到 ${APP_DIR}/.venv ..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-pip python3-venv

if [ ! -d "${APP_DIR}/.venv" ]; then
  python3 -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/pip" install --upgrade pip -q
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements-vps.txt" -q
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}/.venv"

# 3. Prepare OpenD directory & hardened 127.0.0.1-only FutuOpenD.xml template
echo "[3/5] 初始化安全隔离的 ${OPEND_DIR} (强制仅监听 127.0.0.1:11111)..."
mkdir -p "${OPEND_DIR}"
if [ -n "${TAR_FILE}" ] && [ -f "${TAR_FILE}" ]; then
  echo "  -> 正在解压 ${TAR_FILE} 到 ${OPEND_DIR}..."
  tar -xzf "${TAR_FILE}" -C "${OPEND_DIR}" --strip-components=1 || tar -xzf "${TAR_FILE}" -C "${OPEND_DIR}"
fi

if [ ! -f "${OPEND_DIR}/FutuOpenD.xml" ]; then
  cat > "${OPEND_DIR}/FutuOpenD.xml" <<'EOF'
<futu_opend>
  <login_account>填入你的_MOOMOO_ID_或邮箱手机号</login_account>
  <!-- 强烈建议填 login_pwd_md5 (32位小写MD5) 而非明文 login_pwd -->
  <login_pwd_md5>填入你登录密码的32位小写MD5</login_pwd_md5>
  <lang>en</lang>
  <log_level>info</log_level>
  <!-- 资安铁律：只监听 127.0.0.1，严禁对外暴露 11111 端口 -->
  <ip>127.0.0.1</ip>
  <api_port>11111</api_port>
  <!-- 自动抢占并维持美股 LV3 行情权限 -->
  <auto_hold_quote_right>1</auto_hold_quote_right>
  <future_trade_api_time_zone>UTC+8</future_trade_api_time_zone>
</futu_opend>
EOF
  chmod 600 "${OPEND_DIR}/FutuOpenD.xml"
fi
chown -R "${APP_USER}:${APP_USER}" "${OPEND_DIR}"

# 4. Update golden-radar.service to use .venv Python & enable MOOMOO_LV3 in .env
echo "[4/5] 切换 golden-radar.service 至 .venv 并更新 .env..."
sed -i "s|^ExecStart=.*|ExecStart=${APP_DIR}/.venv/bin/python3 ${APP_DIR}/server.py|" /etc/systemd/system/golden-radar.service
sed -i "s|^MemoryMax=.*|MemoryMax=768M|" /etc/systemd/system/golden-radar.service

if [ -f "${APP_DIR}/.env" ]; then
  grep -q '^MOOMOO_LV3=' "${APP_DIR}/.env" || echo 'MOOMOO_LV3=1' >> "${APP_DIR}/.env"
  sed -i 's|^MOOMOO_ENABLED=.*|MOOMOO_ENABLED=1|' "${APP_DIR}/.env"
  chown "${APP_USER}:${APP_USER}" "${APP_DIR}/.env"
  chmod 600 "${APP_DIR}/.env"
fi

# Install optional systemd unit for moomoo-opend (activated once user finishes 1-time 2FA login)
cp "${APP_DIR}/deploy/moomoo-opend.service" /etc/systemd/system/moomoo-opend.service
systemctl daemon-reload
systemctl restart golden-radar

echo "[5/5] 安装完成！"
echo "-----------------------------------------------------------------"
echo "接下来只需完成 OpenD 首次登录（详见 deploy/MOOMOO_OPEND_GUIDE.md）："
echo "  1) 从 Moomoo OpenAPI 官网下载 Linux Ubuntu 版 OpenD 解压到 ${OPEND_DIR}"
echo "  2) 编辑 ${OPEND_DIR}/FutuOpenD.xml 填入你的 Moomoo 账号与密码 MD5"
echo "  3) 首次前台运行完成一次性短信/App 2FA 验证："
echo "       sudo -u ${APP_USER} ${OPEND_DIR}/Moomoo_OpenD -cfg_file=${OPEND_DIR}/FutuOpenD.xml"
echo "  4) 验证登录成功后按 Ctrl+C 退出，开启 24/7 后台常驻："
echo "       sudo systemctl enable --now moomoo-opend"
echo "  5) 测试 LV3 实时连通："
echo "       sudo -u ${APP_USER} ${APP_DIR}/.venv/bin/python3 ${APP_DIR}/market_data_provider.py"
echo "-----------------------------------------------------------------"
