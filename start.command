#!/usr/bin/env bash
set -euo pipefail

# Always run from the project root where this script lives
cd "$(dirname "$0")"

echo "=================================================="
echo "  CloudPulse · 网易云音乐 → Apple Music 每日同步"
echo "=================================================="

# 1. Check Python 3
if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未检测到 python3，请先安装 Python 3.9+ 后重试。"
  read -r -p "按回车键退出..."
  exit 1
fi

# 2. Ensure virtual environment & dependencies
if [ ! -d ".venv" ]; then
  echo "[1/3] 首次启动：正在创建 Python 虚拟环境 (.venv)..."
  python3 -m venv .venv
fi

if [ ! -x ".venv/bin/uvicorn" ] || [ "requirements.txt" -nt ".venv/.deps_installed" ]; then
  echo "[2/3] 正在安装 / 更新项目依赖 (requirements.txt)..."
  .venv/bin/pip install --upgrade pip >/dev/null 2>&1 || true
  .venv/bin/pip install -r requirements.txt
  touch .venv/.deps_installed
fi

# 3. Ensure .env exists
if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "[提示] 已根据 .env.example 自动生成默认 .env 配置。"
fi

# Read HOST / PORT from .env if configured
HOST="127.0.0.1"
PORT="8787"
if [ -f ".env" ]; then
  env_host=$(grep -E '^[[:space:]]*HOST=' .env | tail -n 1 | cut -d '=' -f2- | tr -d '[:space:]"' || true)
  env_port=$(grep -E '^[[:space:]]*PORT=' .env | tail -n 1 | cut -d '=' -f2- | tr -d '[:space:]"' || true)
  [ -n "${env_host}" ] && HOST="${env_host}"
  [ -n "${env_port}" ] && PORT="${env_port}"
fi

OPEN_HOST="${HOST}"
if [ "${OPEN_HOST}" = "0.0.0.0" ]; then
  OPEN_HOST="127.0.0.1"
fi
URL="http://${OPEN_HOST}:${PORT}"

# If already running, just open the browser
if curl -fsS --max-time 1 "${URL}/health" >/dev/null 2>&1; then
  echo "[提示] CloudPulse 已在运行：${URL}"
  open "${URL}"
  exit 0
fi

echo "[3/3] 正在启动 CloudPulse 服务：${URL}"
echo "      启动完成后将自动打开浏览器，按 Ctrl+C 可停止服务。"
echo ""

# Open browser once health endpoint is ready
(
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 1 "${URL}/health" >/dev/null 2>&1; then
      open "${URL}"
      break
    fi
    sleep 0.5
  done
) &

exec .venv/bin/uvicorn app.main:app --host "${HOST}" --port "${PORT}"
