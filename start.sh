#!/bin/bash
# 企业价值投资分析台 · 一键启动
# 启动后端 API + 看板（本地，端口 8000）
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  echo "缺少虚拟环境，请先：python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  企业价值投资分析台 启动中…"
echo "  看板地址：http://127.0.0.1:8000/"
echo "  按 Ctrl+C 停止"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
cd backend
exec ../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
