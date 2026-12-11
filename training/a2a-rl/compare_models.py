#!/usr/bin/env python3
"""Compare eval_quick.py result files: greedy run (seed 0) and sampled runs (seeds >= 1) reported separately.

  python compare_models.py <results.jsonl> [...] [--md out.md]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics

PRICE = {  # USD per 1M tokens (OpenRouter list prices on 2026-12-11): prompt, completion
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "google/gemini-3.8-flash": (0.825, 4.125),
    "qwen/qwen3.5-9b": (0.085, 0.125),
}


def load(path):
    runs = [json.loads(l) for l in open(path)]
    good = [r for r in runs if "infra_error" not in r]
    summ = path.replace(".jsonl", ".summary.json")
    s = json.load(open(summ)) if os.path.exists(summ) else {}
    return good, len(runs) - len(good), s


def block(runs):
    by_ep = collections.defaultdict(dict)
    for r in runs:
        by_ep[r["episode_id"]][r["run_seed"]] = r
    greedy = [eps[0]["metrics"]["success"] for eps in by_ep.values() if 0 in eps]
    sampled = [[eps[s]["metrics"]["success"] for s in sorted(eps) if s != 0] for eps in by_ep.values()]
    sampled = [x for x in sampled if x]
    flat = [v for x in sampled for v in x]
    allr = list(runs)
    m = lambda k: statistics.mean(r["metrics"][k] for r in allr) if allr else 0.0
    fails = collections.Counter(f for r in allr for f in set(r.get("failures") or []))
    return {
        "episodes": len(by_ep),
        "greedy_success": statistics.mean(greedy) if greedy else None,
        "sampled_success": statistics.mean(flat) if flat else None,
        "pass^3": statistics.mean(all(x) for x in sampled) if sampled else None,
        "pass@3": statistics.mean(any(x) for x in sampled) if sampled else None,
        "inconsistent_eps": statistics.mean((0 < sum(x) < len(x)) for x in sampled) if sampled else None,
        "node_f1": m("node_f1"), "edge_acc": m("edge_acc"), "arg_score": m("arg_score"),
        "format_error_runs": statistics.mean(r["end_reason"] == "format_error" or bool(r.get("format_error_turns")) for r in allr) if allr else 0,
        "failures": {k: round(v / len(allr), 3) for k, v in fails.most_common()},
    }


def pct(x):
    return "-" if x is None else f"{100 * x:.1f}%"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--md")
    a = ap.parse_args()
    rows, detail = [], {}
    for f in a.files:
        runs, infra, s = load(f)
        model = s.get("model") or os.path.basename(f)
        b = block(runs)
        u = s.get("usage") or {}
        pin, pout = PRICE.get(model, (0, 0))
        cost = (u.get("prompt", 0) * pin + u.get("completion", 0) * pout) / 1e6
        lat = s.get("latency_per_call_s") or {}
        b.update(model=model, infra=infra, cost=cost, lat=lat, runs=len(runs),
                 reasoning_tok=u.get("reasoning", 0), completion_tok=u.get("completion", 0))
        rows.append(b)
        detail[model] = {}
        for key in ("domain", "type"):
            groups = collections.defaultdict(list)
            for r in runs:
                groups[r.get(key)].append(r)
            for g, rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
                detail[model][f"{key}={g}"] = block(rs)
    out = []
    out.append("| model | greedy success | sampled success (T=0.7) | pass^3 | pass@3 | inconsistent episodes | node F1 | edge acc | arg score | format-error runs | latency/call p50 (p95) | cost | infra errors |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for b in rows:
        out.append(f"| {b['model']} | {pct(b['greedy_success'])} | {pct(b['sampled_success'])} | {pct(b['pass^3'])} | {pct(b['pass@3'])} | "
                   f"{pct(b['inconsistent_eps'])} | {b['node_f1']:.3f} | {b['edge_acc']:.3f} | {b['arg_score']:.3f} | {pct(b['format_error_runs'])} | "
                   f"{b['lat'].get('p50', '-')}s ({b['lat'].get('p95', '-')}s) | ${b['cost']:.2f} | {b['infra']} |")
    out.append("")
    keys = sorted({k for d in detail.values() for k in d})
    out.append("| slice | " + " | ".join(f"{b['model']} sampled / pass^3" for b in rows) + " |")
    out.append("|---|" + "---|" * len(rows))
    for k in keys:
        cells = []
        for b in rows:
            d = detail[b["model"]].get(k)
            cells.append(f"{pct(d['sampled_success'])} / {pct(d['pass^3'])} (n={d['episodes']})" if d else "-")
        out.append(f"| {k} | " + " | ".join(cells) + " |")
    out.append("")
    out.append("| failure (share of runs) | " + " | ".join(b["model"] for b in rows) + " |")
    out.append("|---|" + "---|" * len(rows))
    for f in sorted({f for b in rows for f in b["failures"]}):
        out.append(f"| {f} | " + " | ".join(pct(b["failures"].get(f, 0)) for b in rows) + " |")
    text = "\n".join(out)
    print(text)
    if a.md:
        open(a.md, "w").write(text + "\n")
        json.dump({"overall": rows, "slices": detail}, open(a.md.replace(".md", ".json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
