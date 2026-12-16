#!/bin/bash

# SSE 流式接口完整测试脚本

echo "════════════════════════════════════════════════════"
echo "  通用 Agent - SSE 流式接口测试"
echo "════════════════════════════════════════════════════"
echo ""

# 读取用户输入
if [ -z "$1" ]; then
    USER_INPUT="读取当前目录的文件列表"
    echo "💡 使用默认输入: $USER_INPUT"
else
    USER_INPUT="$1"
    echo "💡 用户输入: $USER_INPUT"
fi
echo ""

# 1. 创建会话
echo "步骤 1: 创建会话..."
echo "────────────────────────────────────────────────────"
RESPONSE=$(curl -s -X POST http://localhost:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d "{\"user_input\": \"$USER_INPUT\", \"mode\": \"auto\"}")

echo "$RESPONSE" | python3 -m json.tool
SESSION_ID=$(echo "$RESPONSE" | python3 -c "import sys, json; print(json.load(sys.stdin)['session_id'])" 2>/dev/null)

if [ -z "$SESSION_ID" ]; then
    echo "❌ 创建会话失败"
    exit 1
fi

echo ""
echo "✓ 会话已创建: $SESSION_ID"
echo ""

# 2. 连接 SSE 流
echo "步骤 2: 连接 SSE 流（实时输出）..."
echo "────────────────────────────────────────────────────"
echo "URL: http://localhost:8000/api/v1/sessions/$SESSION_ID/stream"
echo ""
echo "🔄 事件流："
echo ""

# 使用 curl -N 保持连接，实时显示 SSE 事件
curl -N http://localhost:8000/api/v1/sessions/$SESSION_ID/stream 2>/dev/null

echo ""
echo "════════════════════════════════════════════════════"
echo "✅ SSE 流测试完成"
echo "════════════════════════════════════════════════════"
