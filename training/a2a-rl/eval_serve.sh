#!/usr/bin/env bash
# Serve Qwen3.5-9B with vLLM (OpenAI API, qwen3_coder tool parser, text only, non-thinking), run evaluate.py on
# the eval episodes, stop the server; then the same for the RL model (merged weights, or base + LoRA adapter).
#
#   training/a2a-rl/eval_serve.sh --merged OUT/merged            # base, then the merged RL model
#   training/a2a-rl/eval_serve.sh --adapter OUT/adapter          # base, then base + --enable-lora
#   training/a2a-rl/eval_serve.sh --skip-base --merged OUT/merged # RL model only
#   training/a2a-rl/eval_serve.sh --base-only                    # base only
#
# Options (defaults in brackets):
#   --base MODEL [Qwen/Qwen3.5-9B]      --episodes FILE [<this dir>/data/eval.jsonl]
#   --out-dir DIR [~/.ambient-a2a/a2a-rl/results]   --tag-base NAME [qwen3.5-9b-vllm]   --tag-rl NAME [qwen3.5-9b-grpo]
#   --k N [3]   --temperature T [0.7]   --concurrency N [64]   --limit N (first N episodes, stratified)
#   --port P [8100]   --gpu IDS [all visible]   --tp N [1]   --max-model-len N [16384]   --gpu-util F [0.90]
#   --gen-config auto|vllm [vllm: only the request's temperature, no model-file top_p/top_k defaults]
#   --python PY [python3]   --log-dir DIR [<out-dir>/logs]
#
# The API key sent to the local server is "EMPTY" (evaluate.py --api-key-env points at an unset variable), so no
# real key reaches the server or its logs.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE="Qwen/Qwen3.5-9B"
MERGED=""
ADAPTER=""
EPISODES="$HERE/data/eval.jsonl"
OUT_DIR="${HOME}/.ambient-a2a/a2a-rl/results"
TAG_BASE="qwen3.5-9b-vllm"
TAG_RL="qwen3.5-9b-grpo"
K=3
TEMP=0.7
CONC=64
LIMIT=""
PORT=8100
GPU=""
TP=1
MAX_LEN=16384
GPU_UTIL=0.90
GEN_CONFIG="vllm"
PY="${PYTHON:-python3}"
LOG_DIR=""
SKIP_BASE=0
BASE_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    --merged) MERGED="$2"; shift 2 ;;
    --adapter) ADAPTER="$2"; shift 2 ;;
    --episodes) EPISODES="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --tag-base) TAG_BASE="$2"; shift 2 ;;
    --tag-rl) TAG_RL="$2"; shift 2 ;;
    --k) K="$2"; shift 2 ;;
    --temperature) TEMP="$2"; shift 2 ;;
    --concurrency) CONC="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --gpu) GPU="$2"; shift 2 ;;
    --tp) TP="$2"; shift 2 ;;
    --max-model-len) MAX_LEN="$2"; shift 2 ;;
    --gpu-util) GPU_UTIL="$2"; shift 2 ;;
    --gen-config) GEN_CONFIG="$2"; shift 2 ;;
    --python) PY="$2"; shift 2 ;;
    --log-dir) LOG_DIR="$2"; shift 2 ;;
    --skip-base) SKIP_BASE=1; shift ;;
    --base-only) BASE_ONLY=1; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

LOG_DIR="${LOG_DIR:-$OUT_DIR/logs}"
mkdir -p "$OUT_DIR" "$LOG_DIR"
[ -f "$EPISODES" ] || { echo "episodes file not found: $EPISODES" >&2; exit 2; }
if [ "$BASE_ONLY" = 0 ] && [ -z "$MERGED" ] && [ -z "$ADAPTER" ]; then
  echo "give --merged DIR or --adapter DIR (or --base-only)" >&2; exit 2
fi
[ -n "$GPU" ] && export CUDA_VISIBLE_DEVICES="$GPU"
export VLLM_LOGGING_LEVEL="${VLLM_LOGGING_LEVEL:-INFO}" TOKENIZERS_PARALLELISM=false PYTHONUNBUFFERED=1
unset A2A_LOCAL_VLLM_KEY

stamp() { echo "$(date '+%H:%M:%S') $*"; }
SERVER_PID=""

stop_server() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    stamp "stopping vLLM (pid $SERVER_PID)"
    kill "$SERVER_PID" 2>/dev/null
    for _ in $(seq 1 60); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 1; done
    kill -9 "$SERVER_PID" 2>/dev/null
  fi
  SERVER_PID=""
  sleep 3
}
trap stop_server EXIT INT TERM

# start_server NAME LOGFILE MODEL [extra vllm args...]
start_server() {
  local name="$1" logf="$2" model="$3"; shift 3
  stamp "starting vLLM: $model as '$name' on 127.0.0.1:$PORT (log $logf)"
  vllm serve "$model" --host 127.0.0.1 --port "$PORT" --served-model-name "$name" \
    --dtype bfloat16 --max-model-len "$MAX_LEN" --gpu-memory-utilization "$GPU_UTIL" \
    --tensor-parallel-size "$TP" --enable-prefix-caching --language-model-only \
    --enable-auto-tool-choice --tool-call-parser qwen3_coder \
    --default-chat-template-kwargs '{"enable_thinking": false}' \
    --generation-config "$GEN_CONFIG" --max-num-seqs 128 --seed 0 "$@" > "$logf" 2>&1 &
  SERVER_PID=$!
  local t0; t0=$(date +%s)
  while true; do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      stamp "vLLM exited during startup; last log lines:"; tail -40 "$logf"; SERVER_PID=""; return 1
    fi
    if curl -sf "http://127.0.0.1:$PORT/v1/models" 2>/dev/null | grep -q "\"$name\""; then
      stamp "vLLM ready after $(( $(date +%s) - t0 )) s"; return 0
    fi
    if [ $(( $(date +%s) - t0 )) -gt 1800 ]; then
      stamp "vLLM not ready after 30 min"; tail -40 "$logf"; stop_server; return 1
    fi
    sleep 5
  done
}

# run_eval MODEL_NAME TAG
run_eval() {
  local name="$1" tag="$2"
  local extra=()
  [ -n "$LIMIT" ] && extra+=(--limit "$LIMIT" --stratify)
  stamp "evaluate.py: $tag ($EPISODES, k=$K at T=$TEMP + greedy, concurrency $CONC)"
  "$PY" -I "$HERE/evaluate.py" --model "$name" --base-url "http://127.0.0.1:$PORT/v1" --backend vllm \
    --api-key-env A2A_LOCAL_VLLM_KEY --episodes "$EPISODES" --k "$K" --temperature "$TEMP" --greedy-run \
    --concurrency "$CONC" --tag "$tag" --out-dir "$OUT_DIR" "${extra[@]}" 2>&1 | tee "$LOG_DIR/eval_$tag.log"
  return "${PIPESTATUS[0]}"
}

RC=0
if [ "$SKIP_BASE" = 0 ]; then
  if start_server base "$LOG_DIR/vllm_$TAG_BASE.log" "$BASE"; then
    run_eval base "$TAG_BASE" || RC=1
  else
    RC=1
  fi
  stop_server
fi

if [ "$BASE_ONLY" = 0 ]; then
  if [ -n "$MERGED" ]; then
    [ -f "$MERGED/config.json" ] || { echo "no config.json in $MERGED" >&2; exit 2; }
    start_server a2a "$LOG_DIR/vllm_$TAG_RL.log" "$MERGED" && { run_eval a2a "$TAG_RL" || RC=1; } || RC=1
  else
    [ -f "$ADAPTER/adapter_config.json" ] || { echo "no adapter_config.json in $ADAPTER" >&2; exit 2; }
    RANK=$("$PY" -I -c "import json,sys; print(json.load(open(sys.argv[1]))['r'])" "$ADAPTER/adapter_config.json")
    start_server base "$LOG_DIR/vllm_$TAG_RL.log" "$BASE" --enable-lora --max-lora-rank "$RANK" --max-loras 1 \
      --lora-modules "a2a=$ADAPTER" && { run_eval a2a "$TAG_RL" || RC=1; } || RC=1
    if grep -q "not in the model's supported LoRA target modules" "$LOG_DIR/vllm_$TAG_RL.log" 2>/dev/null; then
      stamp "WARNING: vLLM ignored some LoRA modules (see $LOG_DIR/vllm_$TAG_RL.log); evaluate the merged model instead"
      RC=1
    fi
  fi
  stop_server
fi

stamp "results in $OUT_DIR ($TAG_BASE.jsonl, $TAG_RL.jsonl); table: $PY -I $HERE/report.py $OUT_DIR/$TAG_BASE.jsonl $OUT_DIR/$TAG_RL.jsonl --episodes $EPISODES"
exit $RC
