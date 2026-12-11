#!/usr/bin/env python3
"""Train episodes -> step-level GRPO states (SPEC 5).

    python build_rl_steps.py --in <episodes.jsonl> --out <steps.jsonl> [--seed 0]
                             [--render N] [--render-out PATH] [--template PATH] [--tokenizer NAME_OR_PATH]

Each episode is replayed along a2a_env.gold_trajectory (every turn asks the whole frontier). One state per gold
turn (the model should now ask that turn's frontier) plus one final state with done: true (the model should now
reply without a tool call). Messages are in template form (tool_call arguments as dicts).

Prompt lengths are measured on the Qwen3.5 chat template when transformers is importable (chars of the rendered
prompt; tokens with --tokenizer, else estimated as chars / 4.1, measured on these prompts with a Qwen tokenizer),
otherwise estimated from the JSON size. --render N also writes N rendered prompts (spread over the file) to
--render-out (default: <out>.rendered.txt).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import a2a_env as E  # noqa: E402

DEFAULT_TEMPLATE = os.path.expanduser("~/.ambient-a2a/models/qwen3.5-9b-meta/chat_template.jinja")
CHARS_PER_TOKEN = 4.1


def build_steps(episode: dict, run_seed=0, cards: list[dict] | None = None) -> list[dict]:
    """The states of one episode: #t0 .. #t{T-1} (frontier to ask) and #tT (done)."""
    turns = E.gold_trajectory(episode, run_seed, cards)
    msgs = E.build_messages(episode, cards)
    steps = []
    completed: dict[str, dict] = {}
    for t, turn in enumerate(turns):
        steps.append({"id": f"{episode['id']}#t{t}", "episode_id": episode["id"],
                      "messages": E.to_template_messages(msgs), "tools": E.TOOLS,
                      "state": {"done": False, "frontier": list(turn["frontier"]), "completed": dict(completed)},
                      "episode": episode})
        msgs = msgs + turn["messages"]
        completed.update(turn["added"])
    steps.append({"id": f"{episode['id']}#t{len(turns)}", "episode_id": episode["id"],
                  "messages": E.to_template_messages(msgs), "tools": E.TOOLS,
                  "state": {"done": True, "frontier": [], "completed": dict(completed)}, "episode": episode})
    return steps


class Renderer:
    """Qwen3.5 chat-template rendering (non-thinking generation prompt) through transformers."""

    def __init__(self, template_path: str, tokenizer: str | None = None):
        self.tok = None
        if tokenizer:
            from transformers import AutoTokenizer

            self.tok = AutoTokenizer.from_pretrained(tokenizer)
        with open(template_path, encoding="utf-8") as fh:
            self.template = fh.read()
        from transformers.utils.chat_template_utils import render_jinja_template

        self._render = render_jinja_template

    def render(self, messages: list[dict], tools: list[dict]) -> str:
        out = self._render(conversations=[messages], tools=tools, chat_template=self.template,
                           add_generation_prompt=True, enable_thinking=False)
        return out[0][0] if isinstance(out, tuple) else out

    def tokens(self, text: str) -> int:
        if self.tok is not None:
            return len(self.tok(text, add_special_tokens=False)["input_ids"])
        return round(len(text) / CHARS_PER_TOKEN)


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))] if xs else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", default="0", help="run_seed for the refs of the gold trajectories (default 0)")
    ap.add_argument("--render", type=int, default=0, help="write N rendered prompts")
    ap.add_argument("--render-out", default=None)
    ap.add_argument("--template", default=DEFAULT_TEMPLATE)
    ap.add_argument("--tokenizer", default=None, help="HF tokenizer (name or path) for exact token counts")
    args = ap.parse_args()

    episodes = []
    with open(args.inp, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                episodes.append(json.loads(line))

    steps: list[dict] = []
    skipped: list[tuple[str, str]] = []
    per_episode = collections.Counter()
    for ep in episodes:
        try:
            st = build_steps(ep, args.seed)
        except Exception as ex:  # noqa: BLE001 - report and go on
            skipped.append((ep.get("id", "?"), f"{type(ex).__name__}: {ex}"))
            continue
        per_episode[len(st)] += 1
        steps.extend(st)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for s in steps:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")

    renderer = None
    if os.path.exists(args.template):
        try:
            renderer = Renderer(args.template, args.tokenizer)
        except ImportError:
            renderer = None
        except Exception as ex:  # noqa: BLE001
            print(f"renderer unavailable: {type(ex).__name__}: {ex}", file=sys.stderr)

    by_domain = collections.Counter(s["episode"]["domain"] for s in steps)
    by_type = collections.Counter((s["episode"].get("source") or {}).get("type") for s in steps)
    done = sum(1 for s in steps if s["state"]["done"])
    frontier_sizes = collections.Counter(len(s["state"]["frontier"]) for s in steps if not s["state"]["done"])
    print(f"episodes: {len(episodes)} read, {len(episodes) - len(skipped)} used, {len(skipped)} skipped")
    for eid, why in skipped[:20]:
        print(f"  skipped {eid}: {why}")
    print(f"states: {len(steps)} ({len(steps) - done} ask, {done} done) -> {args.out}")
    print(f"  by domain: {dict(by_domain)}")
    print(f"  by graph type: {dict(by_type)}")
    print(f"  states per episode: {dict(sorted(per_episode.items()))}")
    print(f"  frontier size (ask states): {dict(sorted(frontier_sizes.items()))}")

    if renderer is not None:
        lengths = collections.defaultdict(list)
        rendered = {}
        idx = set()
        if args.render > 0 and steps:
            stride = max(1, len(steps) // args.render)
            idx = set(list(range(0, len(steps), stride))[:args.render])
        for i, s in enumerate(steps):
            text = renderer.render(s["messages"], s["tools"])
            n = renderer.tokens(text)
            lengths[s["episode"]["domain"]].append(n)
            lengths["all"].append(n)
            if i in idx:
                rendered[s["id"]] = text
        unit = "tokens" if renderer.tok is not None else f"tokens (est. chars/{CHARS_PER_TOKEN})"
        print(f"prompt length, Qwen3.5 template, {unit}:")
        for k, xs in lengths.items():
            print(f"  {k}: mean {statistics.mean(xs):.0f}, p50 {_pct(xs, .5):.0f}, p95 {_pct(xs, .95):.0f}, "
                  f"max {max(xs):.0f}")
        if rendered:
            path = args.render_out or (os.path.splitext(args.out)[0] + ".rendered.txt")
            with open(path, "w", encoding="utf-8") as fh:
                for sid, text in rendered.items():
                    fh.write(f"===== {sid} =====\n{text}\n")
            print(f"rendered {len(rendered)} prompts -> {path}")
    else:
        xs = [len(json.dumps(s["messages"], ensure_ascii=False)) + len(json.dumps(s["tools"])) for s in steps]
        if xs:
            print(f"prompt length (transformers not importable; JSON chars / {CHARS_PER_TOKEN}): mean "
                  f"{statistics.mean(xs) / CHARS_PER_TOKEN:.0f}, max {max(xs) / CHARS_PER_TOKEN:.0f} tokens")
        if args.render:
            print("--render needs transformers; nothing rendered", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
