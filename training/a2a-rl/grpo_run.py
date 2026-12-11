#!/usr/bin/env python3
"""GRPO (TRL + vLLM server mode) for Qwen3.5-9B on A2A-TaskBench step states (SPEC 5).

Layout used on a 4x48GB box (snugpu, RTX A6000):
  GPU 0      trl vllm-serve (generation; weights synced from the trainer every step)
  GPU 1..3   accelerate launch --num_processes 3 grpo_run.py ...

Prompts are rendered as text with the model's own chat template (non-thinking), so the completion is the raw
Qwen3.5 XML tool-call text that a2a_env.step_reward parses. LoRA goes on q/k/v/o and gate/up/down only (module
names vLLM can serve as a LoRA adapter). Stops cleanly after --time-limit-min and saves the adapter.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import random
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import a2a_env as E  # noqa: E402


def load_states(path: str, done_frac: float, seed: int) -> list[dict]:
    rows = [json.loads(l) for l in open(path)]
    rng = random.Random(seed)
    asks = [r for r in rows if not r["state"].get("done")]
    dones = [r for r in rows if r["state"].get("done")]
    rng.shuffle(dones)
    keep = asks + dones[: int(len(asks) * done_frac)]
    rng.shuffle(keep)
    return keep


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps-file", required=True)
    ap.add_argument("--model", default="Qwen/Qwen3.5-9B")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-steps", type=int, default=60)
    ap.add_argument("--time-limit-min", type=float, default=14.0)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--num-generations", type=int, default=8)
    ap.add_argument("--per-device-batch", type=int, default=4)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--max-completion", type=int, default=256)
    ap.add_argument("--max-prompt-tokens", type=int, default=6000)
    ap.add_argument("--done-frac", type=float, default=0.1)
    ap.add_argument("--lora-r", type=int, default=32)
    ap.add_argument("--save-steps", type=int, default=5)
    ap.add_argument("--vllm-port", type=int, default=8000)
    ap.add_argument("--no-vllm", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--stop-file", default="/work/STOP")
    args = ap.parse_args()

    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoTokenizer, TrainerCallback
    from trl import GRPOConfig, GRPOTrainer

    tok = AutoTokenizer.from_pretrained(args.model)
    rows = load_states(args.steps_file, args.done_frac, args.seed)
    data, dropped = [], 0
    for r in rows:
        text = tok.apply_chat_template(E.to_template_messages(r["messages"]),
                                       tools=r.get("tools") or E.TOOLS, add_generation_prompt=True,
                                       enable_thinking=False, tokenize=False)
        if len(tok(text, add_special_tokens=False).input_ids) > args.max_prompt_tokens:
            dropped += 1
            continue
        data.append({"prompt": text, "state": json.dumps(r["state"]), "episode": json.dumps(r["episode"]),
                     "sid": r["id"]})
    print(f"[data] states {len(rows)} -> {len(data)} (dropped {dropped} over {args.max_prompt_tokens} tokens)", flush=True)
    ds = Dataset.from_list(data)

    stats = {"n": 0}

    def a2a_reward(completions, state, episode, **kw):
        out = []
        for c, s, e in zip(completions, state, episode):
            text = c if isinstance(c, str) else (c[0]["content"] if c else "")
            r, d = E.step_reward(text, json.loads(s), json.loads(e))
            out.append(float(r))
        stats["n"] += len(out)
        return out

    fields = {f.name for f in dataclasses.fields(GRPOConfig)}
    want = dict(
        output_dir=args.out, per_device_train_batch_size=args.per_device_batch,
        gradient_accumulation_steps=args.grad_accum, num_generations=args.num_generations,
        max_completion_length=args.max_completion, temperature=1.0, learning_rate=args.lr,
        lr_scheduler_type="constant_with_warmup", warmup_steps=2, beta=0.0, loss_type="dapo",
        max_steps=args.max_steps, logging_steps=1, save_steps=args.save_steps, save_only_model=True,
        bf16=True, gradient_checkpointing=True, report_to="none", seed=args.seed,
        use_vllm=not args.no_vllm, vllm_mode="server", vllm_server_host="127.0.0.1",
        vllm_server_port=args.vllm_port, remove_unused_columns=False, log_completions=False,
        ddp_find_unused_parameters=False, dataloader_num_workers=0, shuffle_dataset=True,
        mask_truncated_completions=True, max_prompt_length=None,
    )
    cfg = GRPOConfig(**{k: v for k, v in want.items() if k in fields})
    print("[cfg] ignored keys:", sorted(k for k in want if k not in fields), flush=True)

    from transformers import AutoModelForImageTextToText
    model = AutoModelForImageTextToText.from_pretrained(args.model, dtype=torch.bfloat16)
    lora = LoraConfig(r=args.lora_r, lora_alpha=2 * args.lora_r, lora_dropout=0.0, task_type="CAUSAL_LM",
                      target_modules=r".*language_model.*\.(q_proj|k_proj|v_proj|o_proj|gate_proj|up_proj|down_proj)")

    t0 = time.time()

    class TimeLimit(TrainerCallback):
        def on_step_end(self, a, st, control, **kw):
            el = (time.time() - t0) / 60
            if el > args.time_limit_min:
                print(f"[time] {el:.1f} min > {args.time_limit_min}: stopping after step {st.global_step}", flush=True)
                control.should_save = True
                control.should_training_stop = True
            if os.path.exists(args.stop_file):
                print("[watchdog] STOP file: saving and stopping", flush=True)
                control.should_save = True
                control.should_training_stop = True
            return control

    trainer = GRPOTrainer(model=model, reward_funcs=[a2a_reward], args=cfg, train_dataset=ds,
                          processing_class=tok, peft_config=lora, callbacks=[TimeLimit()])
    if trainer.accelerator.is_main_process:
        names = [n for n, _ in trainer.model.named_modules() if n.endswith("lora_A")]
        print(f"[lora] {len(names)} adapted modules, e.g. {names[:2]} ... {names[-1:]}", flush=True)
    trainer.train()
    if trainer.accelerator.is_main_process:
        final = os.path.join(args.out, "final_adapter")
        trainer.model.save_pretrained(final)
        tok.save_pretrained(final)
        json.dump(trainer.state.log_history, open(os.path.join(args.out, "log_history.json"), "w"), indent=1)
        print(f"[done] {(time.time() - t0) / 60:.1f} min, steps {trainer.state.global_step}, adapter {final}", flush=True)


if __name__ == "__main__":
    main()
