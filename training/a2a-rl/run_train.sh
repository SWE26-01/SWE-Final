#!/usr/bin/env bash
# Launch train_grpo.py on every visible GPU, picking the vLLM layout from the GPUs. Detach-friendly: writes
# <out>/train.log and, at the end, <out>/DONE (exit 0) or <out>/FAILED (exit code).
#
#   bash run_train.sh STEPS_JSONL OUT_DIR [extra train_grpo.py args, e.g. --max-steps 200 --merge]
#
#   MODE=auto (default)  GPUs with >= 70 GiB: colocate on all of them (1 GPU: python, N GPUs: accelerate DDP)
#                        smaller GPUs, >= 2 of them: vLLM server on GPU 0, trainer on the others
#   MODE=colocate|server to force one; MODEL (Qwen/Qwen3.5-9B), PORT (8000), PYTHON (python3)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ $# -ge 2 ] || { sed -n '2,10p' "$0"; exit 2; }
STEPS="$1"; OUT="$2"; shift 2
MODEL="${MODEL:-Qwen/Qwen3.5-9B}"
MODE="${MODE:-auto}"
PORT="${PORT:-8000}"
PY="${PYTHON:-python3}"
mkdir -p "$OUT"
rm -f "$OUT/DONE" "$OUT/FAILED"
LOG="$OUT/train.log"
export TOKENIZERS_PARALLELISM=false PYTHONUNBUFFERED=1 PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"

NGPU=$(nvidia-smi --query-gpu=index --format=csv,noheader | wc -l | tr -d ' ')
MINMEM=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | sort -n | head -1)
if [ "$MODE" = auto ]; then
  if [ "$MINMEM" -ge 70000 ]; then MODE=colocate; elif [ "$NGPU" -ge 2 ]; then MODE=server; else MODE=colocate; fi
fi
echo "$(date '+%F %T') $NGPU GPU(s), smallest ${MINMEM} MiB -> mode $MODE" | tee "$LOG"

SERVER_PID=""
cleanup() { [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null; }
trap cleanup EXIT

if [ "$MODE" = colocate ]; then
  if [ "$NGPU" -gt 1 ]; then
    CMD=("$PY" -m accelerate.commands.launch --num_processes "$NGPU" --mixed_precision bf16 "$HERE/train_grpo.py")
  else
    CMD=("$PY" "$HERE/train_grpo.py")
  fi
  "${CMD[@]}" --steps "$STEPS" --model "$MODEL" --output-dir "$OUT" --vllm-mode colocate "$@" >> "$LOG" 2>&1
  RC=$?
else
  [ "$NGPU" -ge 2 ] || { echo "server mode needs 2+ GPUs" | tee -a "$LOG"; touch "$OUT/FAILED"; exit 2; }
  MAXLEN=$("$PY" - "$@" <<'PY'
import math, sys
a = sys.argv[1:]
def get(flag, default):
    return int(a[a.index(flag) + 1]) if flag in a else default
print(int(math.ceil((get("--max-prompt-tokens", 6144) + get("--max-completion-length", 384)) / 256) * 256))
PY
)
  echo "$(date '+%T') vLLM server on GPU 0 (max-model-len $MAXLEN, log $OUT/vllm_server.log)" | tee -a "$LOG"
  CUDA_VISIBLE_DEVICES=0 VLLM_SERVER_DEV_MODE=1 vllm serve "$MODEL" --host 127.0.0.1 --port "$PORT" \
    --max-model-len "$MAXLEN" --gpu-memory-utilization 0.9 --enable-prefix-caching \
    --weight-transfer-config '{"backend": "nccl"}' --logprobs-mode processed_logprobs > "$OUT/vllm_server.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 360); do
    curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break
    kill -0 "$SERVER_PID" 2>/dev/null || { tail -30 "$OUT/vllm_server.log" | tee -a "$LOG"; touch "$OUT/FAILED"; exit 1; }
    sleep 5
  done
  TRAIN_GPUS=$(seq -s, 1 $((NGPU - 1)))
  NTRAIN=$((NGPU - 1))
  if [ "$NTRAIN" -gt 1 ]; then
    CMD=("$PY" -m accelerate.commands.launch --num_processes "$NTRAIN" --mixed_precision bf16 "$HERE/train_grpo.py")
  else
    CMD=("$PY" "$HERE/train_grpo.py")
  fi
  CUDA_VISIBLE_DEVICES="$TRAIN_GPUS" "${CMD[@]}" --steps "$STEPS" --model "$MODEL" --output-dir "$OUT" \
    --vllm-mode server --vllm-server-port "$PORT" "$@" >> "$LOG" 2>&1
  RC=$?
fi

if [ "$RC" = 0 ]; then touch "$OUT/DONE"; else echo "$RC" > "$OUT/FAILED"; fi
echo "$(date '+%F %T') train exit $RC" | tee -a "$LOG"
exit "$RC"
