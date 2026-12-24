#!/usr/bin/env bash
# 一键启动：网页看板 (http://127.0.0.1:8787) + 全时段 24h Telegram 监控雷达
# 用法：
#   1. cp .env.example .env && 填入 TG_BOT_TOKEN 与 TG_CHAT_ID
#   2. ./run_24h_radar.sh          # 前台启动 Web + Telegram 双引擎
#   3. ./run_24h_radar.sh --bot    # 仅启动 24/7 Telegram 监控机器人（适合轻量 VPS / tmux 挂机）

set -euo pipefail
cd "$(dirname "$0")"

if [ -f ".env" ]; then
  set -a
  source ".env"
  set +a
fi

if [ "${1:-}" = "--bot" ]; then
  echo "🚀 启动 24/7 全时段 Telegram 监控雷达 (orb_radar.py --bot)..."
  exec python3 orb_radar.py --bot
else
  echo "🚀 启动黄金雷达 × 7周期趋势 × ORB 全时段双引擎 (server.py)..."
  exec python3 server.py
fi
