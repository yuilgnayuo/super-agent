#!/bin/bash
set -o pipefail

printf '%s\n' '════════════════════════════════════════════════════' '  通用 Agent - 一键测试' '════════════════════════════════════════════════════' ''
USER_INPUT="${1:-你能做什么}"
BASE_URL="${AGENT_BASE_URL:-http://localhost:8000}"
printf '📝 用户输入: %s\n\n' "$USER_INPUT"

printf '%s\n' '⏳ 创建会话中...'
REQUEST_FILE=$(mktemp)
python3 -c 'import json,sys; open(sys.argv[2], "wb").write(json.dumps({"user_input": sys.argv[1]}, ensure_ascii=False).encode("utf-8"))' "$USER_INPUT" "$REQUEST_FILE"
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
curl -fsSN "$BASE_URL/api/v1/sessions/$SESSION_ID/stream" | python3 -u -c '
import json
import sys

status = None
for line in sys.stdin:
    print(line, end="", flush=True)
    if line.startswith("data: "):
        try:
            event = json.loads(line[6:])
        except json.JSONDecodeError:
            continue
        if event.get("is_final"):
            status = event.get("data", {}).get("status")
if status != "completed":
    print("❌ 会话未成功完成（状态：%s）" % (status or "未知"), file=sys.stderr)
    sys.exit(1)
' || exit 1

printf '\n%s\n' '════════════════════════════════════════════════════' '✅ 完成' '' '💡 使用方式:' '  ./quick_test.sh "你的问题"' ''
