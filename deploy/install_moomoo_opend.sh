#!/usr/bin/env bash
# Moomoo Official CLI (OAuth 2.1, No-OpenD, LV3 Quotes/Klines/OrderBook + 24h Overnight)
# One-Click Installer for Golden Radar GCP VPS (Ubuntu 22.04 / 24.04)
#
# Advantages over legacy OpenD:
#   - Zero Moomoo password stored on VPS (OAuth 2.1 with quote:read scope ONLY, AES-GCM encrypted token)
#   - ~10 MB RAM instead of ~400 MB (perfect for GCP Always Free e2-micro)
#   - Zero manual tarball download or upload
#
# Usage:
#   sudo bash /opt/golden-radar-us-sniper/deploy/install_moomoo_opend.sh
set -euo pipefail

APP_DIR="/opt/golden-radar-us-sniper"
APP_USER="goldenradar"
MOOMOO_HOME="${APP_DIR}/.moomoo"
TOKEN_FILE="${MOOMOO_HOME}/token.json"

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "请使用 sudo 运行：sudo bash ${APP_DIR}/deploy/install_moomoo_opend.sh"
  exit 1
fi

echo "================================================================="
echo "  Moomoo 官方 CLI (OAuth 2.1 免OpenD · LV3 实时/夜盘) 一键安装"
echo "================================================================="

# 1. Permanently fix Git dubious ownership for root + goldenradar
git config --system --add safe.directory "${APP_DIR}" || true

# 2. Ensure 1GB swap on e2-micro (1GB RAM) for stability
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "${MEM_MB}" -lt 1800 ] && [ ! -f /swapfile ]; then
  echo "[1/5] 检测到内存 ${MEM_MB}MB (e2-micro)，自动创建 1GB Swap 提升稳定性..."
  fallocate -l 1G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
else
  echo "[1/5] 内存/Swap 检查通过 (${MEM_MB}MB RAM)"
fi

# 3. Install official Moomoo CLI binary (requires openssl + curl)
echo "[2/5] 下载并验证官方 Moomoo CLI 二进制文件 (github.com/MoomooOpen/moomoo-cli)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl openssl ca-certificates

TMP_HOME="$(mktemp -d)"
HOME="${TMP_HOME}" curl -fsSL https://raw.githubusercontent.com/MoomooOpen/moomoo-cli/main/scripts/install.sh | HOME="${TMP_HOME}" sh
if [ -x "${TMP_HOME}/.moomoo/bin/moomoo" ]; then
  install -m 0755 "${TMP_HOME}/.moomoo/bin/moomoo" /usr/local/bin/moomoo
elif [ -x "/root/.moomoo/bin/moomoo" ]; then
  install -m 0755 "/root/.moomoo/bin/moomoo" /usr/local/bin/moomoo
else
  echo "ERROR: moomoo CLI binary not found after install" >&2
  rm -rf "${TMP_HOME}"
  exit 1
fi
rm -rf "${TMP_HOME}"
/usr/local/bin/moomoo version || true

# 4. Prepare isolated token directory owned by goldenradar (chmod 700)
echo "[3/5] 配置加密令牌目录 (${MOOMOO_HOME}) 与 .env 参数（保留现有 Telegram 密钥不动）..."
mkdir -p "${MOOMOO_HOME}"
chown -R "${APP_USER}:${APP_USER}" "${MOOMOO_HOME}"
chmod 700 "${MOOMOO_HOME}"

if [ -f "${APP_DIR}/.env" ]; then
  grep -q '^MOOMOO_ENABLED=' "${APP_DIR}/.env" && sed -i 's|^MOOMOO_ENABLED=.*|MOOMOO_ENABLED=1|' "${APP_DIR}/.env" || echo 'MOOMOO_ENABLED=1' >> "${APP_DIR}/.env"
  grep -q '^MOOMOO_LV3=' "${APP_DIR}/.env" && sed -i 's|^MOOMOO_LV3=.*|MOOMOO_LV3=1|' "${APP_DIR}/.env" || echo 'MOOMOO_LV3=1' >> "${APP_DIR}/.env"
  grep -q '^MOOMOO_EXTENDED=' "${APP_DIR}/.env" && sed -i 's|^MOOMOO_EXTENDED=.*|MOOMOO_EXTENDED=1|' "${APP_DIR}/.env" || echo 'MOOMOO_EXTENDED=1' >> "${APP_DIR}/.env"
  grep -q '^MOOMOO_CLI_BIN=' "${APP_DIR}/.env" && sed -i 's|^MOOMOO_CLI_BIN=.*|MOOMOO_CLI_BIN=/usr/local/bin/moomoo|' "${APP_DIR}/.env" || echo 'MOOMOO_CLI_BIN=/usr/local/bin/moomoo' >> "${APP_DIR}/.env"
  grep -q '^MOOMOO_TOKEN_FILE=' "${APP_DIR}/.env" && sed -i "s|^MOOMOO_TOKEN_FILE=.*|MOOMOO_TOKEN_FILE=${TOKEN_FILE}|" "${APP_DIR}/.env" || echo "MOOMOO_TOKEN_FILE=${TOKEN_FILE}" >> "${APP_DIR}/.env"
  chown "${APP_USER}:${APP_USER}" "${APP_DIR}/.env"
  chmod 600 "${APP_DIR}/.env"
fi

# 5. Create ultra-simple 1-word login helper: `sudo moomoo-login`
echo "[4/5] 创建一键授权助手命令 /usr/local/bin/moomoo-login ..."
cat > /usr/local/bin/moomoo-login <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
APP_DIR="/opt/golden-radar-us-sniper"
APP_USER="goldenradar"
TOKEN_FILE="${APP_DIR}/.moomoo/token.json"

echo "================================================================="
echo "  🔐 Moomoo OAuth 2.1 安全授权（无需在 VPS 存密码！）"
echo "-----------------------------------------------------------------"
echo "  1) 稍后终端会打印一个 https://... 授权链接"
echo "  2) 复制链接到手机或电脑浏览器打开，登录你的 Moomoo 账号"
echo "  3) 权限只勾选【quote:read（仅行情读取，绝对不勾选交易权限）】"
echo "  4) 点确认后浏览器会跳转到一个打不开的 http://127.0.0.1:... 回调网址"
echo "  5) 把浏览器地址栏里【完整的回调网址】复制粘贴回这个黑框，按回车即可！"
echo "================================================================="
echo ""

sudo -u "${APP_USER}" HOME="${APP_DIR}" /usr/local/bin/moomoo auth login \
  --no-browser \
  --client-name "GoldenRadar-24h" \
  --token-file "${TOKEN_FILE}"

if [ -f "${TOKEN_FILE}" ]; then
  chown "${APP_USER}:${APP_USER}" "${TOKEN_FILE}"
  chmod 600 "${TOKEN_FILE}"
fi

echo ""
echo "✅ 授权完成！正在重启 golden-radar 服务并验证 Moomoo LV3 实时行情..."
systemctl restart golden-radar
sleep 2
sudo -u "${APP_USER}" HOME="${APP_DIR}" /usr/bin/python3 "${APP_DIR}/market_data_provider.py"
echo ""
echo "🎉 全部完成！现在去手机 Telegram 发 /check NVDA 试试看！"
EOF
chmod 0755 /usr/local/bin/moomoo-login

echo "[5/5] 重启 golden-radar 守护服务..."
systemctl daemon-reload
systemctl restart golden-radar
sleep 2
systemctl --no-pager is-active golden-radar

echo ""
echo "✅ Moomoo CLI 已安装完毕！(在完成 OAuth 授权前会自动无缝走 Yahoo，推送绝不中断)"
echo "下一步只需在 SSH 运行这 1 个词完成授权：  sudo moomoo-login"
