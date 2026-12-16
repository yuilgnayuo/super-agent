#!/bin/bash

# LLM 集成测试脚本

echo "════════════════════════════════════════════════════"
echo "  通用 Agent - LLM 功能测试"
echo "════════════════════════════════════════════════════"
echo ""

test_request() {
    local input="$1"
    local test_name="$2"
    
    echo "【${test_name}】"
    echo "输入: ${input}"
    echo "────────────────────────────────────────────────────"
    
    curl -s -X POST http://localhost:8000/api/v1/sessions \
      -H "Content-Type: application/json" \
      -d "{\"user_input\": \"${input}\", \"mode\": \"auto\"}" | \
      python3 -c "import sys, json; print(json.load(sys.stdin)['session_id'])" | \
      xargs -I {} curl -N http://localhost:8000/api/v1/sessions/{}/stream 2>/dev/null
    
    echo ""
    echo ""
}

# 测试 1: 自我介绍
test_request "你好，你是谁？你能做什么？" "测试 1: 自我介绍"

# 测试 2: 复杂任务理解
test_request "帮我分析一下当前目录下有哪些文件，并统计数量" "测试 2: 复杂任务"

# 测试 3: 文件操作
test_request "读取 README.md 文件的前 10 行" "测试 3: 文件操作"

echo "════════════════════════════════════════════════════"
echo "✅ LLM 功能测试完成"
echo "════════════════════════════════════════════════════"
