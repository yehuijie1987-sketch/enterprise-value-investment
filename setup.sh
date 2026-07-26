#!/bin/bash
# ═══════════════════════════════════════════════════════════
# 企业价值投资分析台 · 一键安装
# 在新机器上：git clone 后运行 ./setup.sh 即可装好运行环境
# ═══════════════════════════════════════════════════════════
set -e
cd "$(dirname "$0")"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  企业价值投资分析台 · 安装中…"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# 1. 检查 Python
if ! command -v python3 >/dev/null 2>&1; then
  echo "✗ 未找到 python3，请先安装 Python 3.10+"; exit 1
fi
echo "✓ Python: $(python3 --version)"

# 2. 创建虚拟环境
if [ ! -d ".venv" ]; then
  echo "→ 创建虚拟环境 .venv …"
  python3 -m venv .venv
fi
echo "✓ 虚拟环境就绪"

# 3. 安装依赖
echo "→ 安装依赖（首次约 1-2 分钟）…"
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r backend/requirements.txt
echo "✓ 依赖安装完成"

# 4. 初始化数据库 + 导入核心公司
echo "→ 初始化数据库 + 导入核心跟踪公司…"
.venv/bin/python scripts/init_companies.py
echo "✓ 数据库就绪"

# 5. 导入研究数据种子（产业地图/报告中心/退出纪律/催化剂等）
if [ -f "data/seed.json" ]; then
  echo "→ 导入研究数据种子（产业追踪/报告中心/退出纪律…）…"
  .venv/bin/python scripts/seed_data.py import
  echo "✓ 研究数据就绪"
else
  echo "⚠ 未找到 data/seed.json，跳过研究数据导入"
fi

# 5. 检查 .env
echo ""
if [ ! -f ".env" ]; then
  echo "⚠ 尚未配置 .env（AI 分析功能需要大模型 API key）"
  echo "  请执行：cp .env.example .env  然后填入你的 DASHSCOPE_API_KEY"
else
  echo "✓ 已检测到 .env"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  ✅ 安装完成！下一步："
echo ""
echo "  1) 配置密钥（若还没）：cp .env.example .env 并填 key"
echo "  2) 拉取实时数据（可选，需联网）："
echo "     .venv/bin/python scripts/fetch_facts.py"
echo "     .venv/bin/python scripts/backfill_financials.py"
echo "  3) 启动系统：./start.sh"
echo "     浏览器打开 http://127.0.0.1:8000/"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
