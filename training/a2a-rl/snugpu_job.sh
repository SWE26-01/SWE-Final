#!/usr/bin/env bash
# Runs INSIDE the vllm/vllm-openai container (see RUN below). /work = host /dev/shm/a2arl.
#   GPU 0: trl vllm-serve (generation) | GPU 1-3: GRPO trainer (accelerate, 3 processes)
#   then: vLLM OpenAI servers for base (GPU 0) and base+LoRA (GPU 1), eval_quick.py on both, touch /work/DONE.
# RUN (host, rootless docker):
#   docker run -d --name a2arl --gpus all --ipc=host -v /dev/shm/a2arl:/work -e HF_HOME=/work/hf \
#     --entrypoint bash vllm/vllm-openai:latest /work/code/snugpu_job.sh
set -uo pipefail
cd /work/code
L=/work/logs; mkdir -p $L /work/out /work/results
export HF_HOME=/work/hf HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false PYTHONUNBUFFERED=1
MODEL=Qwen/Qwen3.5-9B
TRAIN_MIN=${TRAIN_MIN:-14}
stage() { echo "$(date +%H:%M:%S) STAGE $*" | tee -a $L/stages.log; }

stage install
pip install --retries 20 --timeout 60 --cache-dir /work/pipcache -q trl peft datasets accelerate > $L/pip.log 2>&1 || { stage FAILED pip; exit 1; }
python -c "import torch,vllm,trl,transformers,peft;print('VERSIONS torch',torch.__version__,'vllm',vllm.__version__,'trl',trl.__version__,'transformers',transformers.__version__,'peft',peft.__version__)" | tee -a $L/stages.log

wait_http() { for i in $(seq 1 180); do curl -sf "$1" >/dev/null && return 0; sleep 5; done; return 1; }

stage vllm-serve
CUDA_VISIBLE_DEVICES=0 trl vllm-serve --model $MODEL --gpu-memory-utilization 0.85 --max-model-len 8192 \
  --enable-prefix-caching true --port 8000 > $L/vllm_serve.log 2>&1 &
VS=$!
wait_http http://127.0.0.1:8000/health/ || { stage FAILED vllm-serve; tail -40 $L/vllm_serve.log; exit 1; }

stage train
CUDA_VISIBLE_DEVICES=1,2,3 accelerate launch --num_processes 3 --mixed_precision bf16 grpo_run.py \
  --steps-file /work/code/steps_small.jsonl --model $MODEL --out /work/out/grpo --time-limit-min $TRAIN_MIN \
  --max-steps 60 --stop-file /work/STOP > $L/train.log 2>&1
TRC=$?
kill $VS 2>/dev/null; sleep 5; pkill -f "vllm-serve" 2>/dev/null; sleep 5
stage "train exit $TRC"
[ -f /work/STOP ] && { stage "stopped by watchdog"; exit 0; }
ADAPTER=/work/out/grpo/final_adapter
[ -d $ADAPTER ] || ADAPTER=$(ls -d /work/out/grpo/checkpoint-* 2>/dev/null | sort -V | tail -1)
[ -n "$ADAPTER" ] || { stage FAILED no-adapter; exit 1; }
stage "eval with adapter $ADAPTER"

CUDA_VISIBLE_DEVICES=0 vllm serve $MODEL --port 8100 --served-model-name base --max-model-len 8192 \
  --enable-prefix-caching --gpu-memory-utilization 0.9 --limit-mm-per-prompt '{"image":0,"video":0}' > $L/serve_base.log 2>&1 &
CUDA_VISIBLE_DEVICES=1 vllm serve $MODEL --port 8101 --served-model-name base --max-model-len 8192 \
  --enable-prefix-caching --gpu-memory-utilization 0.9 --limit-mm-per-prompt '{"image":0,"video":0}' \
  --enable-lora --max-lora-rank 32 --lora-modules a2a=$ADAPTER > $L/serve_rl.log 2>&1 &
RL=$!
wait_http http://127.0.0.1:8100/health || { stage FAILED serve-base; tail -40 $L/serve_base.log; exit 1; }
if ! wait_http http://127.0.0.1:8101/health; then
  # vLLM could not serve the LoRA for this architecture: merge it into the base weights and serve that
  stage "lora serving failed, merging adapter"; kill $RL 2>/dev/null; sleep 5
  CUDA_VISIBLE_DEVICES=1 python - <<PY > $L/merge.log 2>&1 || { stage FAILED merge; exit 1; }
import torch
from peft import PeftModel
from transformers import AutoModelForImageTextToText, AutoProcessor
m = AutoModelForImageTextToText.from_pretrained("$MODEL", dtype=torch.bfloat16)
m = PeftModel.from_pretrained(m, "$ADAPTER").merge_and_unload()
m.save_pretrained("/work/out/merged"); AutoProcessor.from_pretrained("$MODEL").save_pretrained("/work/out/merged")
PY
  CUDA_VISIBLE_DEVICES=1 vllm serve /work/out/merged --port 8101 --served-model-name a2a --max-model-len 8192 \
    --enable-prefix-caching --gpu-memory-utilization 0.9 --limit-mm-per-prompt '{"image":0,"video":0}' > $L/serve_rl.log 2>&1 &
  wait_http http://127.0.0.1:8101/health || { stage FAILED serve-rl; tail -40 $L/serve_rl.log; exit 1; }
fi

stage eval
python eval_quick.py --backend vllm --base-url http://127.0.0.1:8100 --model base --episodes /work/code/eval_small.jsonl \
  --k 3 --concurrency 48 --out /work/results/small-qwen3.5-9b-base.jsonl > $L/eval_base.log 2>&1 &
E1=$!
python eval_quick.py --backend vllm --base-url http://127.0.0.1:8101 --model a2a --episodes /work/code/eval_small.jsonl \
  --k 3 --concurrency 48 --out /work/results/small-qwen3.5-9b-grpo.jsonl > $L/eval_rl.log 2>&1 &
E2=$!
wait $E1 $E2
stage "eval done"
pkill -f "vllm serve" 2>/dev/null
touch /work/DONE
stage DONE
