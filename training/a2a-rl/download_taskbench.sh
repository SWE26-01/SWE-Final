#!/usr/bin/env bash
# Download the TaskBench revision this experiment was built from (Microsoft, MIT; see data/NOTICE.md).
# The raw copy stays outside the repo; convert.py reads it from here.
set -euo pipefail
REV=d12764a8fa650f49f50507a02c3e707c71c67621
DEST="${1:-$HOME/.ambient-a2a/datasets/taskbench}"
mkdir -p "$DEST"
hf download microsoft/Taskbench --repo-type dataset --revision "$REV" --local-dir "$DEST" \
  --include "data_dailylifeapis/*" "data_huggingface/*" "README.md"
cd "$DEST"
shasum -a 256 -c <<'EOF'
06522d03928e4f05d47622adcc84d6e9567fbc86f66d2a73bef786ced11c49c5  data_dailylifeapis/improved.parquet
64b3ed4f0f3ad199d817695bc3bb7e2f7d9bc2cae2f310821744a62ae41aee13  data_dailylifeapis/tool_desc.json
9ed98648428f53856eb63466b043994ce01f328df77ff7337ce5bca46d90cf0d  data_huggingface/improved.parquet
0eb0654faea9a5f07c0102ca57bfc6de3f9e03d8a00c2776b82e22b1b7c31fbd  data_huggingface/tool_desc.json
EOF
