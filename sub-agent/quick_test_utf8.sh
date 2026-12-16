#!/bin/bash
# 设置UTF-8编码环境
export LANG=zh_CN.UTF-8
export LC_ALL=zh_CN.UTF-8

# 对于Windows Git Bash，设置正确的编码
if [[ "$OSTYPE" == "msys" || "$OSTYPE" == "cygwin" ]]; then
    chcp.com 65001 > /dev/null 2>&1 || true
fi

set -o pipefail

printf '%s\n' '════════════════════════════════════════════════════' '  通用 Agent - 一键测试' '════════════════════════════════════════════════════' ''
USER_INPUT="${1:-你能做什么}"
BASE_URL="${AGENT_BASE_URL:-http://localhost:8000}"
printf '📝 用户输入: %s\n\n' "$USER_INPUT"

printf '%s\n' '⏳ 创建会话中...'
REQUEST_FILE=$(mktemp)
python3 -c 'import json,sys; open(sys.argv[2], "wb").write(json.dumps({"user_input": sys.argv[1], "mode": "auto"}, ensure_ascii=False).encode("utf-8"))' "$USER_INPUT" "$REQUEST_FILE"
SESSION_ID=$(curl -fsS -X POST "$BASE_URL/api/v1/sessions" \
  -H 'Content-Type: application/json; charset=utf-8' --data-binary @"$REQUEST_FILE" | \
  python3 -c 'import json,sys; print(json.load(sys.stdin)["session_id"])') || {
    printf '%s\n' '❌ 创建会话失败'
    rm -f "$REQUEST_FILE"
    exit 1
}
rm -f "$REQUEST_FILE"

printf '✓ 会话已创建: %s\n\n' "$SESSION_ID"
printf '%s\n' '📡 连接 SSE 流...' '────────────────────────────────────────────────────'

# 使用python处理输出，确保UTF-8编码
curl -fsSN "$BASE_URL/api/v1/sessions/$SESSION_ID/stream" | python3 -u << 'PYTHON_SCRIPT'
import json
import sys
import codecs

# 确保stdout使用UTF-8编码
if sys.platform == 'win32':
    sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')

status = None
for line in sys.stdin:
    print(line, end="", flush=True)
    if line.startswith("data: "):
        try:
            data = json.loads(line[6:])
            if data.get("method") == "message_chunk" and data.get("is_final"):
                status = data.get("data", {}).get("status", "completed")
        except:
            pass

if status == "completed":
    sys.exit(0)
else:
    sys.exit(1)
PYTHON_SCRIPT

EXIT_CODE=$?
printf '\n%s\n' '════════════════════════════════════════════════════'
if [ $EXIT_CODE -eq 0 ]; then
    printf '%s\n' '✅ 测试完成'
else
    printf '%s\n' '❌ 测试失败'
fi
exit $EXIT_CODE
