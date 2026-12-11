#!/usr/bin/env bash
# Set up a Linux NVIDIA box (Colab VM, HF Jobs container, rented server) for train_grpo.py and eval_serve.sh.
#
#   bash gpu_setup.sh                    # pip install requirements-gpu.txt into the current python, then check
#   bash gpu_setup.sh --venv ~/a2arl     # same, in a new virtualenv (prints how to activate it)
#   bash gpu_setup.sh --have-vllm        # image already has torch + vllm (vllm/vllm-openai:v0.35.0): install the rest
#   bash gpu_setup.sh --download         # also download Qwen/Qwen3.5-9B into the HF cache (about 19 GB)
#   bash gpu_setup.sh --check            # only print versions and checks
#
# Ends with a JSON line "SETUP_OK {...versions...}" or "SETUP_FAILED <reason>".
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REQ="$HERE/requirements-gpu.txt"
PY="${PYTHON:-python3}"
VENV=""
HAVE_VLLM=0
DOWNLOAD=0
CHECK_ONLY=0
MODEL="${MODEL:-Qwen/Qwen3.5-9B}"

while [ $# -gt 0 ]; do
  case "$1" in
    --venv) VENV="$2"; shift 2 ;;
    --have-vllm) HAVE_VLLM=1; shift ;;
    --download) DOWNLOAD=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    --model) MODEL="$2"; shift 2 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
fail() { echo "SETUP_FAILED $*"; exit 1; }
stamp() { echo "$(date '+%H:%M:%S') $*"; }

command -v nvidia-smi >/dev/null || fail "nvidia-smi not found (no NVIDIA GPU?)"
nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader
DRIVER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1 | cut -d. -f1)
if [ "${DRIVER:-0}" -lt 580 ]; then
  echo "WARNING: NVIDIA driver $DRIVER < 580: the CUDA 13 wheels of torch 2.14 / vLLM 0.35 may not load." \
       "Use a newer image, or see TRAINING_NOTES.md (older pins)."
fi

if [ -n "$VENV" ]; then
  if command -v uv >/dev/null; then uv venv --python 3.12 "$VENV" || fail "uv venv"; else "$PY" -m venv "$VENV" || fail "venv"; fi
  PY="$VENV/bin/python"
fi
"$PY" -c 'import sys; assert sys.version_info[:2] >= (3, 11), sys.version' || fail "python >= 3.11 needed ($("$PY" -V 2>&1))"

if [ "$CHECK_ONLY" = 0 ]; then
  REQ_USE="$REQ"
  if [ "$HAVE_VLLM" = 1 ]; then
    REQ_USE="$(mktemp)"
    grep -vE '^(torch|vllm)==' "$REQ" > "$REQ_USE"
  fi
  stamp "installing $(grep -cvE '^\s*(#|$)' "$REQ_USE") pinned packages into $("$PY" -c 'import sys; print(sys.prefix)')"
  if command -v uv >/dev/null; then
    if [ -n "$VENV" ] || [ -n "${VIRTUAL_ENV:-}" ]; then
      uv pip install --python "$PY" -r "$REQ_USE" || fail "uv pip install"
    else
      uv pip install --system --python "$PY" -r "$REQ_USE" || "$PY" -m pip install -r "$REQ_USE" || fail "pip install"
    fi
  else
    "$PY" -m pip install -q -r "$REQ_USE" || fail "pip install"
  fi
  # Colab ships torchao builds that clash with new PEFT (training/README.md); we do not use it
  "$PY" -m pip uninstall -y -q torchao >/dev/null 2>&1 || true
fi

stamp "checking the environment"
"$PY" - <<'PY' || fail "import check"
import importlib, importlib.metadata as md, importlib.util, json
mods = ["torch", "transformers", "trl", "peft", "accelerate", "datasets", "vllm", "fla", "openai"]
out = {}
for m in mods:
    importlib.import_module(m)
for p in ["torch", "vllm", "transformers", "trl", "peft", "accelerate", "datasets", "flash-linear-attention",
          "fla-core", "kernels", "triton", "openai"]:
    try:
        out[p] = md.version(p)
    except md.PackageNotFoundError:
        out[p] = None
import torch
assert torch.cuda.is_available(), "torch sees no CUDA device"
out["cuda"] = torch.version.cuda
out["gpus"] = [f"{torch.cuda.get_device_name(i)} {torch.cuda.get_device_properties(i).total_memory / 2**30:.0f}GiB"
               for i in range(torch.cuda.device_count())]
from transformers.models.qwen3_5 import modeling_qwen3_5  # noqa: F401  qwen3_5 support
import fla.ops.gated_delta_rule  # noqa: F401  Triton kernels for the Gated DeltaNet layers
out["causal_conv1d"] = importlib.util.find_spec("causal_conv1d") is not None
print("VERSIONS " + json.dumps(out))
bad = []
pins = {"torch": "2.14.0", "vllm": "0.35.0", "transformers": "5.25.1", "trl": "1.20.0", "peft": "0.22.0"}
for k, v in pins.items():
    if out.get(k) != v:
        bad.append(f"{k} {out.get(k)} (pinned {v})")
if bad:
    print("WARNING: versions differ from requirements-gpu.txt: " + "; ".join(bad))
PY

if [ "$DOWNLOAD" = 1 ]; then
  stamp "downloading $MODEL (weights + tokenizer)"
  "$PY" -c "from huggingface_hub import snapshot_download; print(snapshot_download('$MODEL'))" || fail "download $MODEL"
fi
[ -n "$VENV" ] && echo "activate with: source $VENV/bin/activate"
echo "SETUP_OK"
