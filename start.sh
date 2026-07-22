#!/bin/bash
# 企业价值投资分析台 · 一键启动（支持本机 + 局域网访问）
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  echo "缺少虚拟环境，请先：python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi
PORT=8000
# 获取局域网 IP（en0 有线/Wi-Fi，en1 备用）
LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  企业价值投资分析台 启动中…"
echo ""
echo "  本机访问：       http://127.0.0.1:$PORT/"
[ -n "$LAN_IP" ] && echo "  局域网访问：     http://$LAN_IP:$PORT/  （手机/iPad 同网可开）"
echo ""
echo "  提示：本机 localhost 可安装为 PWA 应用（浏览器→添加到程序坞）"
echo "        局域网为 http，手机可访问查看；如需手机安装 PWA 需 HTTPS"
echo "  按 Ctrl+C 停止"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
cd backend
exec ../.venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port $PORT
