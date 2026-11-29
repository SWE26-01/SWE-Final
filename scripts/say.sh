#!/usr/bin/env bash
# Send one message to the LG Home Agent over its OpenAI-compatible chat endpoint (the runner, or OpenClaw).
#   scripts/say.sh root "거실 조명을 간접 조명으로 바꿔 줘"
# SAY_SESSION picks the conversation (default demo); SAY_RAW=1 prints the whole JSON answer.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
set -a; . "$ROOT/.env"; set +a
case ${1:?agent} in root) p=19040;; *) echo "unknown agent: $1 (the home has one agent: root, the LG Home Agent)" >&2; exit 1;; esac
body=$(jq -n --arg m "${2:?message}" --arg u "conv:${SAY_SESSION:-demo}" '{model:"openclaw", user:$u, messages:[{role:"user", content:$m}]}')
res=$(curl -fsS --max-time 300 "http://127.0.0.1:$p/v1/chat/completions" \
  -H "Authorization: Bearer $OPENCLAW_GATEWAY_TOKEN" -H 'content-type: application/json' -d "$body")
if [ -n "${SAY_RAW:-}" ]; then echo "$res"; else echo "$res" | jq -r '.choices[0].message.content'; fi
