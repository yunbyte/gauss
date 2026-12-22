#!/usr/bin/env bash
# gauss 开发环境一键启动：后端 :8000 + 前端 :5173，Ctrl-C 同时退出。
# 局域网访问需要 --host 0.0.0.0（默认已带）；只在本机使用可去掉。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cleanup() {
  # 后启动的前端先退，避免它吃掉中断信号
  [[ -n "${FRONT_PID:-}" ]] && kill "$FRONT_PID" 2>/dev/null || true
  [[ -n "${BACK_PID:-}" ]] && kill "$BACK_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[gauss] 启动后端 http://<机器IP>:8000"
cd "$ROOT/backend"
~/.local/bin/uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 &
BACK_PID=$!

echo "[gauss] 启动前端 http://<机器IP>:5173"
cd "$ROOT/frontend"
npm run dev -- --host 0.0.0.0 --port 5173 &
FRONT_PID=$!

echo "[gauss] 就绪后访问 http://<机器IP>:5173，Ctrl-C 停止全部"
wait
