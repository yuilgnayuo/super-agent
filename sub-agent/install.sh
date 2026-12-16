#!/bin/bash

# 安装依赖脚本

echo "📦 安装通用 Agent 依赖..."

# 检查 Python
if ! command -v python3 &> /dev/null; then
    echo "❌ 错误: 未找到 Python3，请先安装 Python 3.11+"
    exit 1
fi

echo "✓ Python 版本:"
python3 --version

# 安装依赖
echo ""
echo "📥 安装 Python 依赖包..."
python3 -m pip install -r requirements.txt
python3 -m agent.office.sandbox install || exit 1

echo ""
echo "✅ 依赖安装完成！"
echo ""
echo "下一步:"
echo "  1. 运行测试: python3 test_quick.py"
echo "  2. 启动服务: ./start.sh"
echo "  3. 或者使用: python3 -m uvicorn agent.api.main:app --reload"
