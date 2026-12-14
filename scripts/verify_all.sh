#!/usr/bin/env bash
# 六项功能冒烟验证：健康检查、普通对话、SSE 流式、结构化输出（response_format）、提示词模板、审计聚合
#
# 用法：
#   1. 先启动服务：uvicorn app.main:app --host 0.0.0.0 --port 8000
#   2. 执行：./scripts/verify_all.sh
#
# 可选环境变量：
#   BASE_URL        服务地址，默认 http://127.0.0.1:8000
#   MODEL          目标模型组，默认 prod-chat
#   PROMPT_NAME     提示词模板名；留空时只校验模板列表接口
#   PROMPT_VERSION  提示词模板版本，默认 v1

set -u

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
MODEL="${MODEL:-prod-chat}"
PROMPT_NAME="${PROMPT_NAME:-}"
PROMPT_VERSION="${PROMPT_VERSION:-v1}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

PASS=0
FAIL=0

run_check() {
  local name="$1"
  shift
  if "$@"; then
    echo "PASS  $name"
    PASS=$((PASS + 1))
  else
    echo "FAIL  $name"
    FAIL=$((FAIL + 1))
  fi
}

# 1. 健康检查
check_health() {
  local code
  code=$(curl -sS -o "$TMP_DIR/health.json" -w '%{http_code}' "$BASE_URL/health" || echo 000)
  [[ "$code" == "200" ]]
}

# 2. 非流式对话，并用响应中的 request_id 交叉核对审计账本与统计查询
check_chat() {
  local code
  code=$(curl -sS -o "$TMP_DIR/chat.json" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"用一句话介绍你自己\"}]}" \
    "$BASE_URL/chat/v1/llm" || echo 000)
  [[ "$code" == "200" ]] || return 1

  local request_id
  request_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("request_id") or "")' "$TMP_DIR/chat.json")
  [[ -n "$request_id" ]] || return 1

  local stats_code
  stats_code=$(curl -sS -o "$TMP_DIR/chat_stats.json" -w '%{http_code}' \
    "$BASE_URL/stats/traces?hours=1&request_id=$request_id" || echo 000)
  [[ "$stats_code" == "200" ]] || return 1

  python3 - "$TMP_DIR/chat.json" "$TMP_DIR/chat_stats.json" <<'PY'
import json
import sys

response = json.load(open(sys.argv[1]))
stats = json.load(open(sys.argv[2]))
assert stats.get("request_id") == response.get("request_id")
assert stats["total"]["calls"] >= 1

usage = response.get("usage") or {}
total = stats["total"]
# 响应与账本/查询结果的用量口径应一致；未知（null）同样保持一致
assert total["input_tokens"] == usage.get("input_tokens")
assert total["output_tokens"] == usage.get("output_tokens")
PY
}

# 3. SSE 流式对话（专用接口 /chat/v1/llm/stream）
check_stream() {
  curl -sSN -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"数到三\"}]}" \
    "$BASE_URL/chat/v1/llm/stream" > "$TMP_DIR/stream.txt" || return 1
  grep -q '^data: {"token":' "$TMP_DIR/stream.txt" && grep -q '^data: \[DONE\]$' "$TMP_DIR/stream.txt"
}

# 4. 结构化输出（response_format）
check_structured() {
  local code
  code=$(curl -sS -o "$TMP_DIR/structured.json" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"返回 JSON：{\\\"answer\\\": \\\"ok\\\"}\"}],\"response_format\":{\"type\":\"json_schema\",\"json_schema\":{\"name\":\"agent_response\",\"strict\":true,\"schema\":{\"type\":\"object\",\"properties\":{\"answer\":{\"type\":\"string\"}},\"required\":[\"answer\"],\"additionalProperties\":false}}}}" \
    "$BASE_URL/chat/v1/llm" || echo 000)
  [[ "$code" == "200" ]] || return 1
  python3 - "$TMP_DIR/structured.json" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1]))
content = body.get("content") or ""
parsed = body.get("parsed") or json.loads(content)
assert isinstance(parsed, dict) and "answer" in parsed
PY
}

# 5. 提示词模板：列表接口必检；配置模板名后额外校验模板注入对话
check_prompts() {
  local code
  code=$(curl -sS -o "$TMP_DIR/prompts.json" -w '%{http_code}' "$BASE_URL/api/prompts" || echo 000)
  [[ "$code" == "200" ]] || return 1
  if [[ -z "$PROMPT_NAME" ]]; then
    return 0
  fi
  code=$(curl -sS -o "$TMP_DIR/prompt_chat.json" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}],\"prompt\":{\"name\":\"$PROMPT_NAME\",\"version\":\"$PROMPT_VERSION\",\"variables\":{}}}" \
    "$BASE_URL/chat/v1/llm" || echo 000)
  [[ "$code" == "200" ]]
}

# 6. 审计聚合
check_stats() {
  local code
  code=$(curl -sS -o "$TMP_DIR/stats.json" -w '%{http_code}' "$BASE_URL/stats/traces?hours=24" || echo 000)
  [[ "$code" == "200" ]] || return 1
  python3 - "$TMP_DIR/stats.json" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1]))
assert "total" in body and "by_model" in body and "by_prompt" in body
assert "unknown_usage_calls" in body["total"]
assert "unknown_cost_calls" in body["total"]
PY
}

run_check "健康检查 GET /health" check_health
run_check "非流式对话 POST /chat/v1/llm" check_chat
run_check "SSE 流式对话 POST /chat/v1/llm/stream" check_stream
run_check "结构化输出 response_format" check_structured
run_check "提示词模板 API" check_prompts
run_check "审计聚合 GET /stats/traces" check_stats

echo
echo "结果：$PASS 项通过，$FAIL 项失败"
[[ "$FAIL" -eq 0 ]]
