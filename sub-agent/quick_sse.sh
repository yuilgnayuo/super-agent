#!/bin/bash

# 简单的一行命令版本 - SSE 流式测试

echo "创建会话并获取 SSE 流..."
echo ""

# 一行命令完成：创建会话 -> 提取 session_id -> 连接 SSE 流
curl -s -X POST http://localhost:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d '{"user_input": "读取当前目录的文件", "mode": "auto"}' | \
  python3 -c "import sys, json; print(json.load(sys.stdin)['session_id'])" | \
  xargs -I {} curl -N http://localhost:8000/api/v1/sessions/{}/stream
