#!/bin/bash

# 完整的 LLM 功能演示

echo "════════════════════════════════════════════════════"
echo "  通用 Agent - LLM 增强功能演示"
echo "════════════════════════════════════════════════════"
echo ""
echo "✅ LLM 已配置: Grok-4.7"
echo "✅ API 地址: https://www.sui-xiang.net"
echo ""

test_case() {
    local input="$1"
    local name="$2"
    
    echo "【${name}】"
    echo "输入: ${input}"
    echo "────────────────────────────────────────────────────"
    
    curl -s -X POST http://localhost:8000/api/v1/sessions \
      -H "Content-Type: application/json" \
      -d "{\"user_input\": \"${input}\", \"mode\": \"auto\"}" | \
      python3 -c "import sys, json; print(json.load(sys.stdin)['session_id'])" | \
      xargs -I {} curl -N http://localhost:8000/api/v1/sessions/{}/stream 2>/dev/null
    
    echo ""
    echo ""
    sleep 1
}

# 测试 1: 智能对话
test_case "你好，请简单介绍一下你自己" "测试 1: 智能对话"

# 测试 2: 能力查询
test_case "你能帮我做什么？" "测试 2: 能力查询"

# 测试 3: 复杂任务
test_case "帮我分析当前目录下的文件" "测试 3: 复杂任务理解"

echo "════════════════════════════════════════════════════"
echo "✅ 演示完成"
echo ""
echo "💡 核心功能:"
echo "  - LLM 智能意图识别"
echo "  - 自然语言理解"  
echo "  - 动态任务规划"
echo "  - 工具自动选择"
echo "  - SSE 实时流式输出"
echo ""
echo "📝 使用方式:"
echo "  curl -X POST http://localhost:8000/api/v1/sessions \\"
echo "    -H 'Content-Type: application/json' \\"
echo "    -d '{\"user_input\": \"你的问题\", \"mode\": \"auto\"}'"
echo ""
echo "════════════════════════════════════════════════════"
