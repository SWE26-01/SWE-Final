#!/usr/bin/env python3
"""Quick evaluation through a2a_env.EpisodeRunner (same mock agents and scoring as the RL reward).

  --backend vllm    : prompt rendered with the model's chat template (non-thinking), POST /v1/completions,
                      completion text parsed as Qwen3.5 XML tool calls (exactly what GRPO trained on)
  --backend openai  : chat completions with tools=a2a_env.TOOLS (OpenRouter: Claude Haiku, Qwen)

Runs k sampled runs (temperature, run seeds 1..k) plus one greedy run (seed 0) per episode; writes per-run JSONL
and prints a2a_env.aggregate_runs as JSON.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import a2a_env as E  # noqa: E402


def read_key(env_name: str) -> str | None:
    if os.environ.get(env_name):
        return os.environ[env_name]
    p = os.path.join(_HERE, "..", "..", ".env")
    if os.path.exists(p):
        for line in open(p):
            if line.startswith(env_name + "="):
                return line.split("=", 1)[1].strip().strip('"')
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["vllm", "openai"], required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--tokenizer", default="Qwen/Qwen3.5-9B")
    ap.add_argument("--episodes", required=True)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--max-tokens", type=int, default=4096)
    ap.add_argument("--out", required=True)
    ap.add_argument("--api-key-env", default="OPENROUTER_API_KEY")
    ap.add_argument("--no-reasoning", action="store_true", help="OpenRouter: disable reasoning (Qwen)")
    a = ap.parse_args()

    import httpx
    episodes = [json.loads(l) for l in open(a.episodes)]
    runner = E.EpisodeRunner()
    client = httpx.Client(timeout=180)
    tok = None
    if a.backend == "vllm":
        from transformers import AutoTokenizer
        tok = AutoTokenizer.from_pretrained(a.tokenizer)
    key = read_key(a.api_key_env) if a.backend == "openai" else "x"
    usage = {"prompt": 0, "completion": 0, "reasoning": 0, "infra_errors": 0, "latencies": []}
    rd_cache = {}  # first tool_call id -> reasoning_details (Gemini 3 thought signatures must come back)
    debug_path = a.out.replace(".jsonl", ".malformed.jsonl")

    def post(path, body):
        for attempt in range(6):
            try:
                r = client.post(a.base_url.rstrip("/") + path, json=body,
                                headers={"Authorization": f"Bearer {key}"})
                if r.status_code in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"HTTP {r.status_code}")
                r.raise_for_status()
                return r.json()
            except Exception:
                if attempt == 5:
                    usage["infra_errors"] += 1
                    raise
                time.sleep(2 ** attempt)

    def policy_for(temp, seed):
        def policy(messages):
            if a.backend == "vllm":
                prompt = tok.apply_chat_template(E.to_template_messages(messages), tools=E.TOOLS,
                                                 add_generation_prompt=True, enable_thinking=False, tokenize=False)
                body = {"model": a.model, "prompt": prompt, "max_tokens": a.max_tokens, "temperature": temp,
                        "seed": seed, "stop": ["<|im_end|>"], "skip_special_tokens": False}
                j = post("/v1/completions", body)
                u = j.get("usage") or {}
                usage["prompt"] += u.get("prompt_tokens", 0)
                usage["completion"] += u.get("completion_tokens", 0)
                return j["choices"][0]["text"]
            sent = []
            for m in messages:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    rd = rd_cache.get(m["tool_calls"][0].get("id"))
                    if rd is not None:
                        m = dict(m, reasoning_details=rd)
                sent.append(m)
            body = {"model": a.model, "messages": sent, "tools": E.TOOLS, "tool_choice": "auto",
                    "temperature": temp, "max_tokens": a.max_tokens}
            if temp > 0:
                body["seed"] = seed
            if a.no_reasoning:
                body["reasoning"] = {"enabled": False}
            t = time.time()
            j = post("/chat/completions", body)
            usage["latencies"].append(time.time() - t)
            u = j.get("usage") or {}
            usage["prompt"] += u.get("prompt_tokens", 0)
            usage["completion"] += u.get("completion_tokens", 0)
            usage["reasoning"] += (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
            msg = j["choices"][0]["message"]
            if msg.get("tool_calls") and msg.get("reasoning_details"):
                rd_cache[msg["tool_calls"][0]["id"]] = msg["reasoning_details"]
            if E.parse_openai_message(msg)[2]:
                with open(debug_path, "a") as df:
                    df.write(json.dumps({"tool_calls": msg.get("tool_calls"), "content": msg.get("content")}, ensure_ascii=False) + "\n")
            return {k: msg.get(k) for k in ("role", "content", "tool_calls")}
        return policy

    jobs = [(ep, 0, 0.0) for ep in episodes] + [(ep, s, a.temperature) for ep in episodes for s in range(1, a.k + 1)]
    done = {}
    if os.path.exists(a.out):
        for l in open(a.out):
            r = json.loads(l)
            done[(r["episode_id"], r["run_seed"])] = r
    todo = [j for j in jobs if (j[0]["id"], j[1]) not in done]
    t0 = time.time()

    def work(job):
        ep, seed, temp = job
        try:
            res = runner.run(ep, policy_for(temp, seed), run_seed=seed)
        except Exception as e:  # infrastructure failure, not a model failure
            return {"episode_id": ep["id"], "run_seed": seed, "infra_error": repr(e)[:300]}
        res.pop("messages", None)
        res["temperature"] = temp
        return res

    with open(a.out, "a") as f, cf.ThreadPoolExecutor(a.concurrency) as ex:
        for i, res in enumerate(ex.map(work, todo), 1):
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
            f.flush()
            done[(res["episode_id"], res["run_seed"])] = res
            if i % 50 == 0:
                print(f"[{a.model}] {i}/{len(todo)} runs, {time.time() - t0:.0f}s", flush=True)
    runs = [r for r in done.values() if "infra_error" not in r]
    infra = [r for r in done.values() if "infra_error" in r]
    summary = E.aggregate_runs(runs)
    summary["infra_error_runs"] = len(infra)
    lat = sorted(usage.pop("latencies"))
    summary["usage"] = usage
    summary["latency_per_call_s"] = {"mean": round(sum(lat) / len(lat), 2), "p50": round(lat[len(lat) // 2], 2),
                                     "p95": round(lat[int(len(lat) * 0.95)], 2), "calls": len(lat)} if lat else None
    summary["model"] = a.model
    summary["seconds"] = round(time.time() - t0, 1)
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))
    json.dump(summary, open(a.out.replace(".jsonl", ".summary.json"), "w"), ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    main()
