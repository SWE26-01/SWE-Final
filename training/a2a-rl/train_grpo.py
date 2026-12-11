#!/usr/bin/env python3
"""Step-level GRPO for Qwen3.5-9B on A2A-TaskBench states (SPEC 5, 6), with TRL's GRPOTrainer and LoRA.

    # one GPU (80-141 GB): vLLM colocated in the trainer process
    python train_grpo.py --steps data/train_steps.jsonl --output-dir ~/out/grpo --merge
    # several GPUs: the same, one process per GPU
    accelerate launch --num_processes 4 --mixed_precision bf16 train_grpo.py --steps ... --output-dir ...
    # separate vLLM server (GPU 0) + trainer (other GPUs): --vllm-mode server (the server command is printed)
    # CPU / Apple dry run (transformers generation instead of vLLM)
    python train_grpo.py --steps small_steps.jsonl --model Qwen/Qwen3.5-0.8B --no-vllm --max-steps 2 \
        --num-generations 2 --max-completion-length 64 --limit 8 --output-dir /tmp/dry

Each row of the steps file (build_rl_steps.py) is one state of a gold trajectory. Its prompt is rendered once, as
text, with the model's own chat template (tools=a2a_env.TOOLS, add_generation_prompt, enable_thinking=False), so
the completion is the raw Qwen3.5 XML that a2a_env.step_reward parses and that vLLM's qwen3_coder parser reads at
evaluation. Reward = a2a_env.step_reward(completion text, state, episode).

LoRA (r 32, alpha 64, dropout 0) goes on the language model's linear layers only: full attention q/k/v/o,
Gated DeltaNet in_proj_qkv/in_proj_z/in_proj_b/in_proj_a/out_proj and MLP gate/up/down. The vision tower, the
embeddings and lm_head stay frozen. The model is loaded in its own Qwen3_5ForConditionalGeneration wrapper so
that adapter and merged weights keep the checkpoint's names (model.language_model.*), which vLLM loads as is.

Speed: every optimizer step generates num_generations completions for --prompts-per-step prompts. Groups whose 8
rewards are all equal have zero advantage and give no gradient, so their rows are dropped before the
forward/backward (--keep-zero-adv to turn this off); the loss is normalized over the tokens that remain (DAPO).
Prompts are ordered in length buckets so a step's prompts have similar lengths (less padding).

Outputs in --output-dir: checkpoint-N/ (adapter + optimizer, every --save-steps), adapter/ (final), merged/
(--merge, bf16), metrics.jsonl (one line per logged step), samples.jsonl, lora_modules.txt, data_report.json,
run_info.json.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import glob
import json
import math
import os
import random
import re
import shutil
import statistics
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import a2a_env as E  # noqa: E402

# LoRA targets: language-model linear layers of Qwen3.5 (VL wrapper names), never model.visual.*
LORA_TARGET_REGEX = (
    r"model\.language_model\.layers\.\d+\."
    r"(?:self_attn\.(?:q_proj|k_proj|v_proj|o_proj)"
    r"|linear_attn\.(?:in_proj_qkv|in_proj_z|in_proj_b|in_proj_a|out_proj)"
    r"|mlp\.(?:gate_proj|up_proj|down_proj))"
)
FULL_ATTN_TARGETS = ("self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj", "self_attn.o_proj")
LINEAR_ATTN_TARGETS = ("linear_attn.in_proj_qkv", "linear_attn.in_proj_z", "linear_attn.in_proj_b",
                       "linear_attn.in_proj_a", "linear_attn.out_proj")
MLP_TARGETS = ("mlp.gate_proj", "mlp.up_proj", "mlp.down_proj")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def is_main() -> bool:
    return int(os.environ.get("RANK", "0")) == 0


# ---------------------------------------------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_argument_group("data")
    g.add_argument("--steps", required=False, help="steps JSONL from build_rl_steps.py")
    g.add_argument("--limit", type=int, default=None, help="use only N prompts (after filtering), e.g. 8 for a dry run")
    g.add_argument("--done-frac", type=float, default=0.15,
                   help="keep done states (reply without a call) up to this fraction of the ask states (default 0.15)")
    g.add_argument("--domains", default=None, help="comma-separated domains to keep (default: all)")
    g.add_argument("--max-prompt-tokens", type=int, default=6144, help="drop prompts longer than this (tokens)")
    g.add_argument("--no-length-buckets", action="store_true",
                   help="plain shuffle instead of grouping each step's prompts by length")
    g.add_argument("--data-seed", type=int, default=7)
    g.add_argument("--chat-template", default=None, help="override the tokenizer's chat template (jinja file)")
    g.add_argument("--check-template", default=None,
                   help="also render the first prompts with this jinja file and report whether they are identical")
    g.add_argument("--reward-selftest", type=int, default=32,
                   help="score the gold completion (expect 1.0) and junk (expect 0.0) on N states before training")
    g.add_argument("--prepare-only", action="store_true", help="render and report the data, then exit (no model)")

    g = ap.add_argument_group("model / LoRA")
    g.add_argument("--model", default="Qwen/Qwen3.5-9B")
    g.add_argument("--lora-r", type=int, default=32)
    g.add_argument("--lora-alpha", type=int, default=64)
    g.add_argument("--lora-dropout", type=float, default=0.0)
    g.add_argument("--attn-implementation", default="sdpa", help="sdpa | eager | flash_attention_2 | kernels repo")
    g.add_argument("--use-kernels", action="store_true", help="transformers use_kernels=True (Hub kernels)")
    g.add_argument("--dtype", choices=["auto", "bfloat16", "float32"], default="auto",
                   help="auto: bfloat16 on CUDA, float32 elsewhere")
    g.add_argument("--cpu", action="store_true", help="force CPU (dry runs)")

    g = ap.add_argument_group("GRPO")
    g.add_argument("--max-steps", type=int, default=200)
    g.add_argument("--prompts-per-step", type=int, default=4,
                   help="distinct prompts per optimizer step (all processes); rows per step = this x num_generations")
    g.add_argument("--num-generations", type=int, default=8)
    g.add_argument("--per-device-batch", type=int, default=4, help="rows per forward/backward micro-batch")
    g.add_argument("--learning-rate", type=float, default=1e-5)
    g.add_argument("--warmup-steps", type=int, default=5)
    g.add_argument("--lr-scheduler", default="constant_with_warmup")
    g.add_argument("--max-grad-norm", type=float, default=1.0)
    g.add_argument("--temperature", type=float, default=1.0)
    g.add_argument("--max-completion-length", type=int, default=384)
    g.add_argument("--beta", type=float, default=0.0, help="KL coefficient (0: no reference model)")
    g.add_argument("--loss-type", choices=["dapo", "dr_grpo"], default="dapo")
    g.add_argument("--epsilon-high", type=float, default=0.28, help="DAPO clip-higher upper bound")
    g.add_argument("--keep-zero-adv", action="store_true",
                   help="train on rows of zero-advantage groups too (they add no gradient, only time)")
    g.add_argument("--mask-truncated", action="store_true",
                   help="leave completions cut at max length out of the loss (default: keep them, they score 0)")
    g.add_argument("--seed", type=int, default=7)

    g = ap.add_argument_group("generation backend")
    g.add_argument("--no-vllm", action="store_true", help="generate with transformers (CPU tests)")
    g.add_argument("--vllm-mode", choices=["colocate", "server"], default="colocate")
    g.add_argument("--vllm-gpu-memory-utilization", type=float, default=None,
                   help="colocate: share of the GPU for vLLM (default: from the GPU size and the model size)")
    g.add_argument("--vllm-sleep", choices=["auto", "on", "off"], default="auto",
                   help="colocate: offload vLLM weights/KV during the optimizer step (auto: on below 70 GB)")
    g.add_argument("--vllm-max-model-len", type=int, default=None,
                   help="default: max prompt tokens + max completion length, rounded up to 256")
    g.add_argument("--vllm-keep-vision", action="store_true",
                   help="colocate: build vLLM's vision tower too (default: language_model_only)")
    g.add_argument("--vllm-server-host", default="127.0.0.1")
    g.add_argument("--vllm-server-port", type=int, default=8000)
    g.add_argument("--vllm-server-timeout", type=float, default=900.0)
    g.add_argument("--no-is-correction", action="store_true", help="vllm_importance_sampling_correction=False")

    g = ap.add_argument_group("run")
    g.add_argument("--output-dir", required=False)
    g.add_argument("--save-steps", type=int, default=50)
    g.add_argument("--logging-steps", type=int, default=1)
    g.add_argument("--sample-every", type=int, default=10, help="write 2 sample completions every N steps")
    g.add_argument("--time-limit-min", type=float, default=None,
                   help="stop cleanly (save + merge) once this many minutes have passed")
    g.add_argument("--stop-file", default=None, help="stop cleanly when this file appears (default <out>/STOP)")
    g.add_argument("--resume", action="store_true", help="resume from the last checkpoint-N in --output-dir")
    g.add_argument("--merge", action="store_true", help="write merged bf16 weights to <out>/merged at the end")
    g.add_argument("--merge-only", default=None, metavar="ADAPTER_DIR",
                   help="only merge ADAPTER_DIR into --model and write <out>/merged (no training)")
    return ap


# ---------------------------------------------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------------------------------------------
def read_jsonl(path: str) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def step_index(row: dict) -> int:
    m = re.search(r"#t(\d+)$", row.get("id", ""))
    return int(m.group(1)) if m else 0


def gold_completion(row: dict) -> str:
    """The completion that should score 1.0 at this state, in Qwen3.5 XML (what the model is asked to write)."""
    st, ep = row["state"], row["episode"]
    if st.get("done"):
        return E.GOLD_REPLY
    refs = {int(k): v["ref"] for k, v in (st.get("completed") or {}).items()}
    blocks = []
    for i in st["frontier"]:
        node = ep["nodes"][int(i)]
        inp = {}
        for k, v in (node.get("input") or {}).items():
            inp[k] = re.sub(r"<node-(\d+)>", lambda m: refs.get(int(m.group(1)), m.group(0)), v) \
                if isinstance(v, str) else v
        blocks.append("<tool_call>\n<function=ask_agent>\n"
                      f"<parameter=agent>\n{node['agent']}\n</parameter>\n"
                      f"<parameter=skill>\n{node['skill']}\n</parameter>\n"
                      f"<parameter=input>\n{json.dumps(inp, ensure_ascii=False)}\n</parameter>\n"
                      "</function>\n</tool_call>")
    return "\n".join(blocks)


def render_prompt(tok, row: dict, chat_template: str | None = None) -> str:
    kw = {"chat_template": chat_template} if chat_template else {}
    return tok.apply_chat_template(E.to_template_messages(row["messages"]), tools=row.get("tools") or E.TOOLS,
                                   add_generation_prompt=True, enable_thinking=False, tokenize=False, **kw)


def prepare_data(args, tok) -> tuple[list[dict], dict]:
    t0 = time.time()
    rows = read_jsonl(args.steps)
    report: dict = {"steps_file": os.path.abspath(args.steps), "rows_in_file": len(rows)}
    if args.domains:
        keep = set(args.domains.split(","))
        rows = [r for r in rows if r["episode"]["domain"] in keep]
    asks = [r for r in rows if not r["state"].get("done")]
    dones = [r for r in rows if r["state"].get("done")]
    rng = random.Random(args.data_seed)
    rng.shuffle(asks)
    rng.shuffle(dones)
    n_done = min(len(dones), int(round(args.done_frac * len(asks))))
    pool = asks + dones[:n_done]
    report.update(ask_states=len(asks), done_states_in_file=len(dones), done_states_kept=n_done)
    rng.shuffle(pool)
    # Only what the run can use is rendered: max_steps x prompts_per_step (+10% for the prompts dropped as too long)
    need = args.limit if args.limit else int(math.ceil(args.max_steps * args.prompts_per_step * 1.1)) + 16
    if args.limit:  # dry runs: a balanced handful (both domains, ask and done states)
        by_kind = collections.defaultdict(list)
        for r in pool:
            by_kind[(r["episode"]["domain"], bool(r["state"].get("done")))].append(r)
        kinds = sorted(by_kind, key=lambda k: (k[1], k[0]))
        picked, i = [], 0
        while len(picked) < len(pool) and len(picked) < need * 4:
            k = kinds[i % len(kinds)]
            if by_kind[k]:
                picked.append(by_kind[k].pop())
            i += 1
            if not any(by_kind.values()):
                break
        pool = picked
    else:
        pool = pool[:need]

    tmpl = open(args.chat_template, encoding="utf-8").read() if args.chat_template else None
    check_tmpl = open(args.check_template, encoding="utf-8").read() if args.check_template else None
    data, dropped, lengths = [], collections.Counter(), collections.defaultdict(list)
    template_checked = template_same = 0
    for r in pool:
        text = render_prompt(tok, r, tmpl)
        if check_tmpl is not None and template_checked < 32:
            template_checked += 1
            template_same += int(render_prompt(tok, r, check_tmpl) == text)
        n = len(tok(text, add_special_tokens=False)["input_ids"])
        dom = r["episode"]["domain"]
        if n > args.max_prompt_tokens:
            dropped[dom] += 1
            continue
        lengths[dom].append(n)
        data.append({"prompt": text, "state": json.dumps(r["state"], ensure_ascii=False),
                     "episode": json.dumps(r["episode"], ensure_ascii=False), "step_id": r["id"], "domain": dom,
                     "done": bool(r["state"].get("done")), "n_tokens": n, "gold": gold_completion(r)})
        if args.limit and len(data) >= args.limit:
            break

    if not args.no_length_buckets and not args.limit:
        # Length buckets: sort by (length // 256, random), cut into steps of prompts_per_step, shuffle the steps
        for d in data:
            d["_key"] = (d["n_tokens"] // 256, rng.random())
        data.sort(key=lambda d: d["_key"])
        p = args.prompts_per_step
        chunks = [data[i:i + p] for i in range(0, len(data), p)]
        rng.shuffle(chunks)
        data = [d for c in chunks for d in c]
        for d in data:
            d.pop("_key", None)

    all_len = [n for xs in lengths.values() for n in xs]
    report.update(
        rendered=len(data) + sum(dropped.values()), used=len(data), dropped_over_max_tokens=dict(dropped),
        dropped_total=sum(dropped.values()), max_prompt_tokens=args.max_prompt_tokens,
        prompt_tokens={k: {"n": len(v), "mean": round(statistics.mean(v)), "max": max(v)}
                       for k, v in sorted(lengths.items()) if v},
        prompt_tokens_mean=round(statistics.mean(all_len)) if all_len else 0,
        by_domain=dict(collections.Counter(d["domain"] for d in data)),
        done_rows=sum(d["done"] for d in data),
        render_seconds=round(time.time() - t0, 1),
    )
    if check_tmpl is not None:
        report["template_check"] = {"file": args.check_template, "checked": template_checked,
                                    "identical": template_same}
    return data, report


def reward_selftest(data: list[dict], n: int) -> dict:
    """Gold completion -> expect 1.0; junk text -> 0.0 (ask states) / tool call -> 0.0 (done states)."""
    out = {"n": 0, "gold_mean": None, "gold_min": None, "junk_max": None, "failures": []}
    gold, junk = [], []
    for d in data[:n]:
        st, ep = json.loads(d["state"]), json.loads(d["episode"])
        rg, det = E.step_reward(d["gold"], st, ep)
        if st.get("done"):
            rj, _ = E.step_reward(data[0]["gold"] if not json.loads(data[0]["state"]).get("done") else
                                  "<tool_call>\n<function=list_agent_cards>\n</function>\n</tool_call>", st, ep)
        else:
            rj, _ = E.step_reward("I will take care of it.", st, ep)
        gold.append(rg)
        junk.append(rj)
        if rg < 0.999:
            out["failures"].append({"step_id": d["step_id"], "gold_reward": rg, "reason": det.get("reason")})
    if gold:
        out.update(n=len(gold), gold_mean=round(statistics.mean(gold), 4), gold_min=round(min(gold), 4),
                   junk_max=round(max(junk), 4))
    out["failures"] = out["failures"][:10]
    return out


# ---------------------------------------------------------------------------------------------------------------
# Reward
# ---------------------------------------------------------------------------------------------------------------
class A2AReward:
    """TRL reward function: a2a_env.step_reward on the completion text. Also logs why completions score low."""

    __name__ = "a2a_step_reward"

    def __init__(self, sample_path: str | None, sample_every: int):
        self.sample_path = sample_path
        self.sample_every = max(1, sample_every)
        self._cache: dict[str, tuple[dict, dict]] = {}
        self._last_sampled = -1

    def _parse(self, step_id: str, state: str, episode: str) -> tuple[dict, dict]:
        hit = self._cache.get(step_id)
        if hit is None:
            hit = (json.loads(state), json.loads(episode))
            if len(self._cache) < 20000:
                self._cache[step_id] = hit
        return hit

    def __call__(self, prompts=None, completions=None, state=None, episode=None, step_id=None, **kw):
        rewards, reasons, n_calls, cover = [], collections.Counter(), [], []
        for c, s, e, sid in zip(completions, state, episode, step_id):
            text = c if isinstance(c, str) else (c[-1].get("content", "") if c else "")
            st, ep = self._parse(sid, s, e)
            r, det = E.step_reward(text, st, ep)
            rewards.append(float(r))
            reasons[det.get("reason") or "?"] += 1
            n_calls.append(det.get("n_calls", 0))
            if det.get("frontier"):
                cover.append(det.get("covered", 0) / det["frontier"])
        n = max(1, len(rewards))
        log_metric = kw.get("log_metric")
        if log_metric is not None:
            for key in ("scored", "malformed", "no_call", "reply", "empty_reply", "called_tool_when_done"):
                log_metric(f"a2a/{key}_frac", reasons.get(key, 0) / n)
            log_metric("a2a/calls_per_completion", sum(n_calls) / n)
            if cover:
                log_metric("a2a/frontier_coverage", sum(cover) / len(cover))
        ts = kw.get("trainer_state")
        step = getattr(ts, "global_step", 0) if ts is not None else 0
        if self.sample_path and is_main() and step % self.sample_every == 0 and step != self._last_sampled:
            self._last_sampled = step
            with open(self.sample_path, "a", encoding="utf-8") as fh:
                for i in range(min(2, len(rewards))):
                    c = completions[i]
                    fh.write(json.dumps({"step": step, "step_id": step_id[i], "reward": rewards[i],
                                         "completion": c if isinstance(c, str) else c}, ensure_ascii=False) + "\n")
        return rewards


# ---------------------------------------------------------------------------------------------------------------
# Trainer subclass: drop zero-advantage rows before the forward/backward
# ---------------------------------------------------------------------------------------------------------------
def make_trainer_class(drop_zero_adv: bool):
    import torch
    from trl import GRPOTrainer

    class A2AGRPOTrainer(GRPOTrainer):
        def _generate_and_score_completions(self, inputs):
            out = super()._generate_and_score_completions(inputs)
            if not drop_zero_adv or not self.model.training:
                return out
            return self._drop_zero_advantage_rows(out)

        def _drop_zero_advantage_rows(self, out: dict) -> dict:
            adv = out["advantages"]
            n = adv.shape[0]
            k = self.args.steps_per_generation
            informative = (adv.abs() > 1e-6).nonzero().flatten().tolist()
            seen = set(informative)
            rest = [i for i in range(n) if i not in seen]
            want = max(k, int(math.ceil(len(informative) / k)) * k)  # TRL splits the batch into k equal micro-batches
            keep = sorted(informative + rest[: max(0, want - len(informative))])[:n]
            self._metrics["train"]["a2a/rows_trained_frac"].append(len(informative) / max(1, n))
            if len(keep) == n:
                return out
            idx = torch.tensor(keep, device=adv.device)
            new = {}
            for key, v in out.items():
                if isinstance(v, torch.Tensor) and v.ndim > 0 and v.shape[0] == n:
                    new[key] = v.index_select(0, idx.to(v.device))
                elif isinstance(v, list) and len(v) == n:
                    new[key] = [v[i] for i in keep]
                else:
                    new[key] = v
            # DAPO normalizer: completion tokens that remain, over all processes
            mask = new["completion_mask"]
            if new.get("tool_mask") is not None:
                mask = mask * new["tool_mask"]
            new["num_items_in_batch"] = self.accelerator.gather(mask.sum()).sum()
            # Drop prompt columns that are left padding in every remaining row (text-only batches)
            if not any(key in new for key in ("token_type_ids", "mm_token_type_ids", "pixel_values")):
                used = new["prompt_mask"].any(dim=0).nonzero()
                first = int(used[0]) if len(used) else 0
                if first > 0:
                    new["prompt_ids"] = new["prompt_ids"][:, first:]
                    new["prompt_mask"] = new["prompt_mask"][:, first:]
            return new

    return A2AGRPOTrainer


# ---------------------------------------------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------------------------------------------
def make_callbacks(args, out_dir: str, t_start: float):
    from transformers import TrainerCallback

    stop_file = args.stop_file or os.path.join(out_dir, "STOP")

    class RunControl(TrainerCallback):
        def __init__(self):
            self.t_step = time.time()
            self.step_times: list[float] = []

        def on_step_end(self, a, state, control, **kw):
            now = time.time()
            self.step_times.append(now - self.t_step)
            self.t_step = now
            el = (now - t_start) / 60
            if args.time_limit_min is not None and el > args.time_limit_min:
                log(f"time limit: {el:.1f} min > {args.time_limit_min}, saving and stopping after step "
                    f"{state.global_step}")
                control.should_save = True
                control.should_training_stop = True
            if os.path.exists(stop_file):
                log(f"stop file {stop_file}: saving and stopping after step {state.global_step}")
                control.should_save = True
                control.should_training_stop = True
            return control

        def on_log(self, a, state, control, logs=None, **kw):
            if not state.is_world_process_zero or not logs:
                return
            rec = {"step": state.global_step, "elapsed_min": round((time.time() - t_start) / 60, 2), **logs}
            with open(os.path.join(out_dir, "metrics.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
            keys = [("reward", "reward"), ("reward_std", "std"), ("frac_reward_zero_std", "zero_std"),
                    ("a2a/rows_trained_frac", "trained"), ("completions/mean_length", "len"),
                    ("completions/clipped_ratio", "clipped"), ("a2a/malformed_frac", "malformed"),
                    ("entropy", "ent"), ("grad_norm", "gnorm"), ("step_time", "step_s")]
            parts = [f"{short}={logs[k]:.3g}" for k, short in keys if isinstance(logs.get(k), (int, float))]
            log(f"step {state.global_step}/{state.max_steps} " + " ".join(parts))

    return RunControl()


# ---------------------------------------------------------------------------------------------------------------
# Model helpers
# ---------------------------------------------------------------------------------------------------------------
def kernel_report() -> dict:
    import importlib.util

    return {m: importlib.util.find_spec(m) is not None for m in ("fla", "causal_conv1d", "flash_attn", "kernels")}


def gpu_total_gb() -> float | None:
    import torch

    if not torch.cuda.is_available():
        return None
    return torch.cuda.get_device_properties(torch.cuda.current_device()).total_memory / 2**30


def describe_lora(model, out_dir: str | None) -> dict:
    """Names of the LoRA-adapted modules, grouped per layer; checks nothing outside the language model is adapted."""
    names = [n.removeprefix("base_model.model.") for n, m in model.named_modules()
             if hasattr(m, "lora_A") and len(getattr(m, "lora_A", {})) > 0]
    per_layer: dict[int, list[str]] = collections.defaultdict(list)
    other = []
    for n in names:
        m = re.match(r"model\.language_model\.layers\.(\d+)\.(.+)$", n)
        if m:
            per_layer[int(m.group(1))].append(m.group(2))
        else:
            other.append(n)
    cfg = model.config.get_text_config() if hasattr(model.config, "get_text_config") else model.config
    layer_types = list(getattr(cfg, "layer_types", []) or [])
    bad = []
    for i, lt in enumerate(layer_types):
        want = set((FULL_ATTN_TARGETS if lt == "full_attention" else LINEAR_ATTN_TARGETS) + MLP_TARGETS)
        if set(per_layer.get(i, [])) != want:
            bad.append({"layer": i, "type": lt, "have": sorted(per_layer.get(i, [])), "want": sorted(want)})
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    visual_trainable = sum(p.numel() for n, p in model.named_parameters() if p.requires_grad and ".visual." in n)
    info = {"adapted_modules": len(names), "layers": len(per_layer), "outside_language_model": other,
            "layer_mismatches": bad, "trainable_params": trainable, "total_params": total,
            "visual_trainable_params": visual_trainable,
            "by_kind": dict(collections.Counter(s for v in per_layer.values() for s in v))}
    if out_dir:
        with open(os.path.join(out_dir, "lora_modules.txt"), "w") as fh:
            fh.write("\n".join(names) + "\n")
    print(f"LoRA: {len(names)} adapted modules in {len(per_layer)} layers; trainable {trainable:,} of {total:,} "
          f"params ({100 * trainable / max(1, total):.2f}%); visual trainable {visual_trainable}", flush=True)
    for i in sorted(per_layer):
        lt = layer_types[i] if i < len(layer_types) else "?"
        print(f"  model.language_model.layers.{i} ({lt}): {', '.join(sorted(per_layer[i]))}", flush=True)
    if other:
        print(f"  NOT in the language model (unexpected): {other}", flush=True)
    if bad:
        print(f"  layers whose targets differ from the plan: {bad[:3]}", flush=True)
    return info


def copy_processor_files(model_id: str, dst: str) -> list[str]:
    """Tokenizer, chat template and (video) preprocessor configs of the base model, so vLLM can load `dst`."""
    from huggingface_hub import snapshot_download

    src = model_id if os.path.isdir(model_id) else snapshot_download(
        model_id, allow_patterns=["*.json", "*.jinja", "*.txt", "*.model", "*.tiktoken"])
    copied = []
    for p in glob.glob(os.path.join(src, "*")):
        b = os.path.basename(p)
        if b in ("config.json", "model.safetensors.index.json", "generation_config.json") or not os.path.isfile(p):
            continue
        if b.endswith((".json", ".jinja", ".txt", ".model", ".tiktoken")):
            shutil.copy(p, os.path.join(dst, b))
            copied.append(b)
    return copied


def merge_to_disk(model_id: str, adapter_dir: str | None, out_dir: str, peft_model=None) -> str:
    import torch

    dst = os.path.join(out_dir, "merged")
    os.makedirs(dst, exist_ok=True)
    t0 = time.time()
    if peft_model is None:
        from peft import PeftModel
        from transformers import AutoModelForImageTextToText

        base = AutoModelForImageTextToText.from_pretrained(
            model_id, dtype=torch.bfloat16, device_map="cuda" if torch.cuda.is_available() else "cpu")
        peft_model = PeftModel.from_pretrained(base, adapter_dir)
    merged = peft_model.merge_and_unload()
    merged = merged.to(torch.bfloat16)
    merged.save_pretrained(dst, safe_serialization=True, max_shard_size="5GB")
    copied = copy_processor_files(model_id, dst)
    log(f"merged bf16 weights -> {dst} ({time.time() - t0:.0f} s; copied {len(copied)} tokenizer/processor files)")
    return dst


def versions() -> dict:
    import importlib.metadata as md
    import platform

    out = {"python": platform.python_version(), "platform": platform.platform()}
    for p in ("torch", "transformers", "trl", "peft", "accelerate", "datasets", "vllm", "flash-linear-attention",
              "fla-core", "causal-conv1d", "kernels", "triton"):
        try:
            out[p] = md.version(p)
        except md.PackageNotFoundError:
            pass
    try:
        import torch

        if torch.cuda.is_available():
            out["gpu"] = f"{torch.cuda.device_count()} x {torch.cuda.get_device_name(0)}"
            out["cuda"] = torch.version.cuda
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------------------------------------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    t_start = time.time()
    if not args.output_dir:
        print("--output-dir is required", file=sys.stderr)
        return 2
    out_dir = os.path.abspath(os.path.expanduser(args.output_dir))
    os.makedirs(out_dir, exist_ok=True)

    if args.merge_only:
        merge_to_disk(args.model, args.merge_only, out_dir)
        return 0
    if not args.steps:
        print("--steps is required", file=sys.stderr)
        return 2

    import torch
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(args.model)
    data, report = prepare_data(args, tok)
    report["reward_selftest"] = reward_selftest(data, args.reward_selftest)
    if is_main():
        with open(os.path.join(out_dir, "data_report.json"), "w") as fh:
            json.dump(report, fh, indent=1)
    log(f"data: {report['used']} prompts used ({report['by_domain']}, {report['done_rows']} done states), "
        f"{report['dropped_total']} dropped over {args.max_prompt_tokens} tokens {report['dropped_over_max_tokens']}; "
        f"prompt tokens {report['prompt_tokens']}; rendered in {report['render_seconds']} s")
    if "template_check" in report:
        tc = report["template_check"]
        log(f"template check vs {tc['file']}: {tc['identical']}/{tc['checked']} prompts identical")
    rs = report["reward_selftest"]
    log(f"reward self-test on {rs['n']} states: gold mean {rs['gold_mean']} (min {rs['gold_min']}), junk max "
        f"{rs['junk_max']}" + (f"; gold below 1.0: {rs['failures'][:3]}" if rs["failures"] else ""))
    if is_main() and data:
        print("----- first rendered prompt (last 600 chars) -----\n" + data[0]["prompt"][-600:] +
              "\n----- its gold completion -----\n" + data[0]["gold"][:600] + "\n-----", flush=True)
    if args.prepare_only:
        return 0
    if not data:
        print("no prompts left", file=sys.stderr)
        return 1

    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForImageTextToText
    from trl import GRPOConfig

    cuda = torch.cuda.is_available() and not args.cpu
    use_vllm = not args.no_vllm
    if use_vllm and not cuda:
        print("vLLM needs CUDA; use --no-vllm on this machine", file=sys.stderr)
        return 2
    dtype = {"auto": torch.bfloat16 if cuda else torch.float32, "bfloat16": torch.bfloat16,
             "float32": torch.float32}[args.dtype]
    world = int(os.environ.get("WORLD_SIZE", "1"))
    rows_per_step = args.prompts_per_step * args.num_generations
    if rows_per_step % (args.per_device_batch * world):
        print(f"prompts_per_step x num_generations ({rows_per_step}) must be divisible by per_device_batch x "
              f"processes ({args.per_device_batch} x {world})", file=sys.stderr)
        return 2
    grad_accum = rows_per_step // (args.per_device_batch * world)
    kernels = kernel_report()
    if cuda and not kernels["fla"]:
        log("WARNING: flash-linear-attention (fla) is not installed: Gated DeltaNet layers use the slow torch path")

    log(f"loading {args.model} ({dtype}, attn {args.attn_implementation}, kernels {kernels})")
    load_kw = {"dtype": dtype, "attn_implementation": args.attn_implementation}
    if args.use_kernels:
        load_kw["use_kernels"] = True
    if cuda:
        load_kw["device_map"] = {"": int(os.environ.get("LOCAL_RANK", "0"))}
    model = AutoModelForImageTextToText.from_pretrained(args.model, **load_kw)
    model.config.use_cache = False
    model_gb = sum(p.numel() * p.element_size() for p in model.parameters()) / 2**30

    vllm_kw: dict = {}
    if use_vllm:
        max_len = args.vllm_max_model_len or int(math.ceil((args.max_prompt_tokens + args.max_completion_length)
                                                           / 256) * 256)
        vllm_kw = dict(use_vllm=True, vllm_mode=args.vllm_mode, vllm_max_model_length=max_len,
                       vllm_importance_sampling_correction=not args.no_is_correction)
        if args.vllm_mode == "colocate":
            total = gpu_total_gb() or 80.0
            util = args.vllm_gpu_memory_utilization
            if util is None:  # weights + room for prompts_per_step x G sequences of max_len + CUDA graphs
                util = min(0.6, (model_gb + 12.0) / total)
            sleep = {"on": True, "off": False}.get(args.vllm_sleep, total < 70)
            vllm_kw.update(vllm_gpu_memory_utilization=round(util, 3), vllm_enable_sleep_mode=sleep)
            if not args.vllm_keep_vision:
                import trl.generation.vllm_generation as vg

                if hasattr(vg, "LLM"):
                    _orig_llm = vg.LLM

                    def _text_only_llm(*a, **k):
                        k.setdefault("language_model_only", True)
                        return _orig_llm(*a, **k)

                    vg.LLM = _text_only_llm
            log(f"vLLM colocate: GPU {total:.0f} GiB, model {model_gb:.1f} GiB, gpu_memory_utilization "
                f"{util:.2f}, sleep {sleep}, max_model_len {max_len}, text only {not args.vllm_keep_vision}")
        else:
            vllm_kw.update(vllm_server_host=args.vllm_server_host, vllm_server_port=args.vllm_server_port,
                           vllm_server_timeout=args.vllm_server_timeout)
            log("vLLM server mode: start the server first on GPU(s) not used by the trainer, e.g.\n"
                f"  CUDA_VISIBLE_DEVICES=0 VLLM_SERVER_DEV_MODE=1 vllm serve {args.model} --port "
                f"{args.vllm_server_port} --max-model-len {max_len} --gpu-memory-utilization 0.9 "
                "--weight-transfer-config '{\"backend\": \"nccl\"}' --logprobs-mode processed_logprobs")

    want = dict(
        output_dir=out_dir, max_steps=args.max_steps, per_device_train_batch_size=args.per_device_batch,
        gradient_accumulation_steps=grad_accum, num_generations=args.num_generations,
        max_completion_length=args.max_completion_length, temperature=args.temperature, top_p=1.0, top_k=0,
        learning_rate=args.learning_rate, lr_scheduler_type=args.lr_scheduler, warmup_steps=args.warmup_steps,
        weight_decay=0.0, max_grad_norm=args.max_grad_norm, beta=args.beta, loss_type=args.loss_type,
        epsilon=0.2, epsilon_high=args.epsilon_high, num_iterations=1,
        scale_rewards="none" if args.loss_type == "dr_grpo" else "group",
        mask_truncated_completions=args.mask_truncated,
        bf16=dtype == torch.bfloat16, gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        logging_steps=args.logging_steps, save_strategy="steps", save_steps=args.save_steps, save_only_model=False,
        report_to="none", seed=args.seed, data_seed=args.data_seed, remove_unused_columns=False,
        shuffle_dataset=args.no_length_buckets, dataloader_num_workers=0, log_completions=False,
        use_cpu=not cuda and (args.cpu or not torch.backends.mps.is_available()), disable_tqdm=True, **vllm_kw,
    )
    fields = {f.name for f in dataclasses.fields(GRPOConfig)}
    ignored = sorted(k for k in want if k not in fields)
    cfg = GRPOConfig(**{k: v for k, v in want.items() if k in fields})
    if ignored:
        log(f"GRPOConfig ignored keys (not in this TRL): {ignored}")
    log(f"GRPO: {args.prompts_per_step} prompts x {args.num_generations} generations = {rows_per_step} rows/step, "
        f"micro-batch {args.per_device_batch} x {world} processes, grad accum {grad_accum}, lr {args.learning_rate}, "
        f"loss {args.loss_type}, beta {args.beta}, max completion {args.max_completion_length}, "
        f"drop zero-adv rows {not args.keep_zero_adv}")

    lora = LoraConfig(r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=args.lora_dropout, bias="none",
                      target_modules=LORA_TARGET_REGEX, task_type="CAUSAL_LM")
    cols = ["prompt", "state", "episode", "step_id", "domain"]
    ds = Dataset.from_dict({c: [d[c] for d in data] for c in cols})
    reward = A2AReward(os.path.join(out_dir, "samples.jsonl"), args.sample_every)
    Trainer = make_trainer_class(drop_zero_adv=not args.keep_zero_adv)
    trainer = Trainer(model=model, reward_funcs=[reward], args=cfg, train_dataset=ds, processing_class=tok,
                      peft_config=lora, callbacks=[make_callbacks(args, out_dir, t_start)])
    lora_info = describe_lora(trainer.model, out_dir if is_main() else None)
    if lora_info["outside_language_model"] or lora_info["visual_trainable_params"] or not lora_info["adapted_modules"]:
        print("LoRA targeting is wrong (see above); stopping", file=sys.stderr)
        return 3

    t_train = time.time()
    resume = None
    if args.resume:
        ckpts = sorted(glob.glob(os.path.join(out_dir, "checkpoint-*")), key=lambda p: int(p.rsplit("-", 1)[-1]))
        resume = ckpts[-1] if ckpts else None
        log(f"resume from {resume}")
    trainer.train(resume_from_checkpoint=resume)
    train_s = time.time() - t_train

    info = {"args": vars(args), "versions": versions(), "data": report, "lora": lora_info,
            "kernels": kernels, "grad_accum": grad_accum, "world_size": world, "vllm": vllm_kw,
            "steps_done": trainer.state.global_step, "train_minutes": round(train_s / 60, 2),
            "seconds_per_step": round(train_s / max(1, trainer.state.global_step), 2)}
    trainer.accelerator.wait_for_everyone()
    if trainer.accelerator.is_main_process:
        adapter_dir = os.path.join(out_dir, "adapter")
        trainer.model.save_pretrained(adapter_dir)
        tok.save_pretrained(adapter_dir)
        info["adapter"] = adapter_dir
        with open(os.path.join(out_dir, "log_history.json"), "w") as fh:
            json.dump(trainer.state.log_history, fh, indent=1)
        log(f"trained {trainer.state.global_step} steps in {train_s / 60:.1f} min "
            f"({info['seconds_per_step']} s/step); adapter -> {adapter_dir}")
        if args.merge:
            info["merged"] = merge_to_disk(args.model, None, out_dir,
                                           peft_model=trainer.accelerator.unwrap_model(trainer.model))
        info["total_minutes"] = round((time.time() - t_start) / 60, 2)
        with open(os.path.join(out_dir, "run_info.json"), "w") as fh:
            json.dump(info, fh, indent=1, default=str)
    trainer.accelerator.wait_for_everyone()
    return 0


if __name__ == "__main__":
    sys.exit(main())
