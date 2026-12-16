#!/bin/bash

# 完整的 SSE 测试脚本 - 展示所有功能

echo "════════════════════════════════════════════════════"
echo "  通用 Agent SSE 流式接口 - 完整测试"
echo "════════════════════════════════════════════════════"
echo ""

# 函数：发送请求并获取 SSE 流
test_sse() {
    local user_input="$1"
    local test_name="$2"
    
    echo "【${test_name}】"
    echo "输入: ${user_input}"
    echo "────────────────────────────────────────────────────"
    
    curl -s -X POST http://localhost:8000/api/v1/sessions \
      -H "Content-Type: application/json" \
      -d "{\"user_input\": \"${user_input}\", \"mode\": \"auto\"}" | \
      python3 -c "import sys, json; print(json.load(sys.stdin)['session_id'])" | \
      xargs -I {} curl -N http://localhost:8000/api/v1/sessions/{}/stream 2>/dev/null
    
    echo ""
    echo ""
}

# 准备测试数据
echo "准备测试数据..."
echo '{"users": [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]}' > /tmp/test_data.json
echo "✓ 已创建 /tmp/test_data.json"
echo ""

# 测试 1: 查询能力
test_sse "你能做什么" "测试 1: 查询 Agent 能力"

# 测试 2: 读取文件
test_sse "读取 /tmp/test_data.json 文件" "测试 2: 文件读取"

# 测试 3: 网络搜索
test_sse "搜索 Python 教程" "测试 3: 网络搜索"

echo "════════════════════════════════════════════════════"
echo "✅ 所有测试完成"
echo ""
echo "💡 你可以使用以下命令测试："
echo ""
echo "   # 快速测试"
echo "   ./quick_sse.sh"
echo ""
echo "   # 自定义输入"
echo "   ./test_sse.sh \"你的问题\""
echo ""
echo "   # 完整测试"
echo "   ./sse_demo.sh"
echo ""
echo "════════════════════════════════════════════════════"
