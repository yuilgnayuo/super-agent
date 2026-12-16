#!/bin/bash

# 安装和设置虚拟环境脚本

echo "📦 设置通用 Agent 开发环境..."

# 检查 Python
if ! command -v python3 &> /dev/null; then
    echo "❌ 错误: 未找到 Python3，请先安装 Python 3.11+"
    exit 1
fi

echo "✓ Python 版本:"
python3 --version

# 创建虚拟环境
if [ ! -d "venv" ]; then
    echo ""
    echo "🔧 创建虚拟环境..."
    python3 -m venv venv
    echo "✓ 虚拟环境创建成功"
fi

# 激活虚拟环境并安装依赖
echo ""
echo "📥 安装依赖包..."
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python3 -m agent.office.sandbox install || exit 1

echo ""
echo "✅ 环境设置完成！"
echo ""
echo "下一步:"
echo "  1. 激活虚拟环境: source venv/bin/activate"
echo "  2. 运行测试: python test_quick.py"
echo "  3. 启动服务: ./start.sh"
echo ""
