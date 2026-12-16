#!/bin/bash

# 启动脚本

echo "🚀 启动通用 Agent 服务..."

# 检查 Python
if ! command -v python3 &> /dev/null; then
    echo "❌ 错误: 未找到 Python3，请先安装 Python 3.8+"
    exit 1
fi

# 检查依赖
echo "📦 检查依赖..."
python3 -m pip install -q -r requirements.txt

# 启动服务
echo "✨ 启动 FastAPI 服务..."
python3 -m uvicorn agent.api.main:app --host 0.0.0.0 --port 8000 --reload
