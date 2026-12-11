#!/usr/bin/env python3
"""Metrics and Markdown tables from evaluate.py results (SPEC 4 stability report).

    python report.py results/haiku-5.5.jsonl results/qwen3.5-9b.jsonl [--episodes data/eval.jsonl]
                     [--out PREFIX] [--show N] [--show-id ID,ID]

Per model (results are grouped by their `tag`): success = mean over the temperature runs (run seed >= 1),
pass^k (every one of the k runs succeeds), pass@k (at least one does), greedy success (the run seed 0 at
temperature 0), mean node_f1 / edge_acc / arg_score, format-error rate (runs with a format error), std of
per-episode success across runs, infra errors (runs whose API calls kept failing: not model failures, not in
any rate), mean turns, tokens and latency; broken down by domain, graph type (single/chain/dag) and node count;
failure-reason counts. With several models: a table over the episodes every model has, and the paired
difference in success to the first model with a bootstrap 95% interval.

pass^k / pass@k use only episodes with all k temperature runs (`complete`). --episodes keeps only the runs of
episodes in that file whose content still matches (an audited file drops stale runs). Writes PREFIX.json and
PREFIX.md (default next to the first results file) and prints the Markdown.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import a2a_env as E  # noqa: E402

MEAN_KEYS = ("node_precision", "node_recall", "node_f1", "edge_acc", "arg_score")
BOOTSTRAP = 2000


# ---------------------------------------------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------------------------------------------
def _key(r: dict) -> tuple:
    return (r["episode_id"], int(r["run_seed"]), float(r["temperature"]))


def _episode_hash(ep: dict) -> str:
    import evaluate  # noqa: PLC0415

    return evaluate.episode_hash(ep)


def load_results(paths: list[str], episodes_file: str | None = None) -> dict[str, dict]:
    """{tag: {"model", "files", "runs": {key: record}, "infra": {key: record}, "stale": n, "unknown": n}}.
    The last finished record of a run wins; a run with only infra-error records counts as an infra error."""
    want: dict[str, str] | None = None
    if episodes_file:
        with open(episodes_file, encoding="utf-8") as fh:
            want = {e["id"]: _episode_hash(e) for e in (json.loads(x) for x in fh if x.strip())}
    out: dict[str, dict] = {}
    for path in paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    print(f"WARNING: {path}:{n} is not JSON (ignored)", file=sys.stderr)
                    continue
                tag = r.get("tag") or stem
                m = out.setdefault(tag, {"model": r.get("model"), "files": [], "runs": {}, "infra": {},
                                         "stale": 0, "unknown": 0, "backend": r.get("backend")})
                if path not in m["files"]:
                    m["files"].append(path)
                if m["model"] != r.get("model"):
                    raise SystemExit(f"tag {tag!r} mixes models {m['model']!r} and {r.get('model')!r}")
                if want is not None:
                    if r["episode_id"] not in want:
                        m["unknown"] += 1
                        continue
                    if r.get("episode_hash") != want[r["episode_id"]]:
                        m["stale"] += 1
                        continue
                k = _key(r)
                if r.get("infra_error"):
                    if k not in m["runs"]:
                        m["infra"][k] = r
                else:
                    m["runs"][k] = r
                    m["infra"].pop(k, None)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------------------------------------------
def _mean(xs) -> float | None:
    xs = list(xs)
    return statistics.mean(xs) if xs else None


def _fmt_err(r: dict) -> bool:
    return (r["metrics"].get("format_errors") or 0) > 0 or r.get("end_reason") == "format_error"


def bootstrap_ci(values: list[float], n: int = BOOTSTRAP, seed: int = 0) -> list[float] | None:
    """95% percentile interval of the mean, resampling the values (one per episode)."""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    m = len(values)
    means = sorted(sum(values[rng.randrange(m)] for _ in range(m)) / m for _ in range(n))
    return [means[int(0.025 * n)], means[int(0.975 * n) - 1]]


def _paraphrase_ok(r: dict) -> bool:
    """Diagnostic (not SPEC): strict success, except that a free-text field with some token overlap (value_sim > 0)
    is accepted below the 0.5 bar. Values with no overlap at all, refs and everything else stay strict."""
    if r["success"]:
        return True
    if set(r["failures"]) != {"bad_args"}:
        return False
    return all(v > 0 for n in r.get("nodes") or [] if n.get("matched") for v in (n.get("fields") or {}).values())


def _order_free_ok(r: dict) -> bool:
    """Diagnostic (not SPEC): strict success except for gold edge order (calls asked in parallel or early)."""
    return r["success"] or set(r["failures"]) == {"order_violation"}


def group_stats(sample: list[dict], greedy: list[dict], infra: list[dict], k: int) -> dict:
    """Stats of one group of runs of one model. sample = temperature runs (seed >= 1), greedy = seed-0 runs."""
    basis = sample if sample else greedy
    per_ep: dict[str, list[bool]] = defaultdict(list)
    for r in sorted(sample, key=lambda r: int(r["run_seed"])):
        per_ep[r["episode_id"]].append(bool(r["success"]))
    complete = {e: v for e, v in per_ep.items() if len(v) >= k} if k else {}
    seeds = sorted({int(r["run_seed"]) for r in sample})
    seed_rates = [_mean(bool(r["success"]) for r in sample if int(r["run_seed"]) == s) for s in seeds]
    allr = sample + greedy
    usage = [r.get("usage") or {} for r in allr]
    calls = sum(u.get("calls") or 0 for u in usage)
    costs = [u["cost"] for u in usage if isinstance(u.get("cost"), (int, float))]
    ep_means = [statistics.mean(v) for v in per_ep.values()] if per_ep else \
        [float(bool(r["success"])) for r in greedy]
    st: dict[str, Any] = {
        "episodes": len({r["episode_id"] for r in allr} | {r["episode_id"] for r in infra}),
        "runs_sample": len(sample), "runs_greedy": len(greedy), "infra_errors": len(infra),
        "basis": "sample" if sample else ("greedy" if greedy else None),
        "k": k, "complete_episodes": len(complete),
        "success": _mean(bool(r["success"]) for r in basis),
        "success_ci95": bootstrap_ci(ep_means),
        "pass^k": _mean(all(v[:k]) for v in complete.values()) if complete else None,
        "pass@k": _mean(any(v[:k]) for v in complete.values()) if complete else None,
        "greedy_success": _mean(bool(r["success"]) for r in greedy),
        **{key: _mean(r["metrics"][key] for r in basis) for key in MEAN_KEYS},
        "format_error_rate": _mean(_fmt_err(r) for r in basis),
        "success_std_episode": _mean(statistics.pstdev(v[:k]) for v in complete.values()) if complete and k > 1
        else None,
        "success_std_runs": statistics.pstdev(seed_rates) if len(seed_rates) > 1 else None,
        "mean_turns": _mean(r["turns"] for r in basis),
        "mean_calls": _mean(r["metrics"]["n_calls"] for r in basis),
        "tokens": {
            "prompt_per_run": _mean(u.get("prompt_tokens") or 0 for u in usage),
            "completion_per_run": _mean(u.get("completion_tokens") or 0 for u in usage),
            "reasoning_per_run": _mean(u.get("reasoning_tokens") or 0 for u in usage),
            "prompt_total": sum(u.get("prompt_tokens") or 0 for u in usage),
            "completion_total": sum(u.get("completion_tokens") or 0 for u in usage),
            "reasoning_total": sum(u.get("reasoning_tokens") or 0 for u in usage),
            "cached_total": sum(u.get("cached_tokens") or 0 for u in usage),
            "cost_total": round(sum(costs), 6) if costs else None,
        },
        "latency_per_turn": (sum(u.get("api_seconds") or 0 for u in usage) / calls) if calls else None,
        "retries": sum(u.get("retries") or 0 for u in usage),
        "truncated_turns": sum(r.get("truncated_turns") or 0 for r in allr),
        "reasoning_leak_turns": sum(r.get("reasoning_leaks") or 0 for r in allr),
        "failures": {f: n for f, n in ((f, sum(f in r["failures"] for r in basis)) for f in E.FAILURE_REASONS) if n},
        "failures_greedy": {f: n for f, n in ((f, sum(f in r["failures"] for r in greedy)) for f in E.FAILURE_REASONS)
                            if n},
        "sole_failures": {f: n for f, n in ((f, sum(r["failures"] == [f] for r in basis)) for f in E.FAILURE_REASONS)
                          if n},
        "diagnostic_success_paraphrase_ok": _mean(_paraphrase_ok(r) for r in basis),
        "diagnostic_success_order_free": _mean(_order_free_ok(r) for r in basis),
        "end_reasons": dict(Counter(r["end_reason"] for r in basis)),
        "infra_kinds": dict(Counter((r.get("infra_error") or {}).get("kind") for r in infra)),
    }
    return st


def _split(runs: list[dict]) -> tuple[list[dict], list[dict]]:
    return [r for r in runs if int(r["run_seed"]) >= 1], [r for r in runs if int(r["run_seed"]) == 0]


def _bucket(r: dict) -> str:
    n = int(r.get("n_nodes") or 0)
    return str(n) if n < 6 else "6+"


def model_report(m: dict, episode_ids: set | None = None) -> dict:
    runs = [r for r in m["runs"].values() if episode_ids is None or r["episode_id"] in episode_ids]
    infra = [r for r in m["infra"].values() if episode_ids is None or r["episode_id"] in episode_ids]
    sample, greedy = _split(runs)
    seeds = sorted({int(r["run_seed"]) for r in sample} | {int(r["run_seed"]) for r in _split(infra)[0]})
    k = len(seeds)
    temps = sorted({float(r["temperature"]) for r in sample})
    rep: dict[str, Any] = {
        "model": m["model"], "backend": m.get("backend"), "files": m["files"], "k": k, "sample_temperatures": temps,
        "stale_runs_dropped": m.get("stale", 0), "runs_of_other_episodes_dropped": m.get("unknown", 0),
        "temperature_applied": sorted({str(r.get("temperature_applied")) for r in runs}),
        "reasoning": sorted({str(r.get("reasoning")) for r in runs}),
        "providers": dict(Counter(p for r in runs for p in (r.get("providers") or []))),
        "all": group_stats(sample, greedy, infra, k),
    }
    if len(temps) > 1:
        rep["warning"] = f"temperature runs at several temperatures {temps}: success mixes them"
    for name, fn in (("by_domain", lambda r: r.get("domain")), ("by_type", lambda r: r.get("type")),
                     ("by_nodes", _bucket)):
        groups = sorted({fn(r) for r in runs + infra}, key=lambda g: (str(g).rstrip("+").zfill(3), str(g)))
        rep[name] = {}
        for g in groups:
            s = [r for r in sample if fn(r) == g]
            gr = [r for r in greedy if fn(r) == g]
            inf = [r for r in infra if fn(r) == g]
            rep[name][str(g)] = group_stats(s, gr, inf, k)
    return rep


def _per_episode_success(m: dict, ids: set, greedy: bool) -> dict[str, float]:
    acc: dict[str, list[bool]] = defaultdict(list)
    for r in m["runs"].values():
        if r["episode_id"] in ids and ((int(r["run_seed"]) == 0) == greedy):
            acc[r["episode_id"]].append(bool(r["success"]))
    return {e: statistics.mean(v) for e, v in acc.items()}


def paired_delta(a: dict[str, float], b: dict[str, float], seed: int = 0) -> dict | None:
    """b - a over the episodes both have: mean difference, bootstrap 95% interval, wins/losses."""
    ids = sorted(set(a) & set(b))
    if not ids:
        return None
    d = [b[e] - a[e] for e in ids]
    return {"episodes": len(ids), "delta": statistics.mean(d), "ci95": bootstrap_ci(d, seed=seed),
            "better": sum(x > 0 for x in d), "worse": sum(x < 0 for x in d), "same": sum(x == 0 for x in d)}


def build_report(paths: list[str], episodes_file: str | None = None) -> dict:
    loaded = load_results(paths, episodes_file)
    rep: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "inputs": paths, "episodes_file": episodes_file,
                           "models": {t: model_report(m) for t, m in loaded.items()}}
    if len(loaded) > 1:
        def eps(m):
            return {r["episode_id"] for r in m["runs"].values()}
        common = set.intersection(*(eps(m) for m in loaded.values()))
        # an episode is common only if no model has an infra error left on it
        for m in loaded.values():
            common -= {r["episode_id"] for r in m["infra"].values()}
        tags = list(loaded)
        base = loaded[tags[0]]
        comp: dict[str, Any] = {"episodes": len(common), "models": {}, "delta_vs_first": {}}
        for t in tags:
            comp["models"][t] = model_report(loaded[t], common)
        for t in tags[1:]:
            comp["delta_vs_first"][t] = {
                "sample": paired_delta(_per_episode_success(base, common, False),
                                       _per_episode_success(loaded[t], common, False)),
                "greedy": paired_delta(_per_episode_success(base, common, True),
                                       _per_episode_success(loaded[t], common, True)),
            }
        rep["comparison"] = comp
    return rep


# ---------------------------------------------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------------------------------------------
def _p(x: Any, digits: int = 1) -> str:
    return "-" if x is None else f"{100 * x:.{digits}f}%"


def _f(x: Any, digits: int = 3) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def _i(x: Any) -> str:
    return "-" if x is None else f"{x:,.0f}"


def _ci(ci: Any) -> str:
    return "" if not ci else f" [{100 * ci[0]:.1f}, {100 * ci[1]:.1f}]"


def _table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def _group_table(groups: dict, k: int, label: str) -> str:
    rows = []
    for g, s in groups.items():
        rows.append([g, str(s["episodes"]), _p(s["success"]), _p(s["pass^k"]), _p(s["pass@k"]),
                     _p(s["greedy_success"]), _f(s["node_f1"]), _f(s["edge_acc"]), _f(s["arg_score"]),
                     _p(s["format_error_rate"]), str(s["infra_errors"])])
    return _table([label, "episodes", "success", f"pass^{k}", f"pass@{k}", "greedy", "node_f1", "edge_acc",
                   "arg_score", "format err", "infra"], rows)


def _overall_rows(s: dict, k: int) -> list[list[str]]:
    t = s["tokens"]
    return [
        ["episodes / temperature runs / greedy runs", f"{s['episodes']} / {s['runs_sample']} / {s['runs_greedy']}"],
        ["success (mean over temperature runs) [95% CI]", _p(s["success"]) + _ci(s["success_ci95"])],
        [f"pass^{k} / pass@{k} (over {s['complete_episodes']} complete episodes)",
         f"{_p(s['pass^k'])} / {_p(s['pass@k'])}"],
        ["greedy success (temperature 0)", _p(s["greedy_success"])],
        ["node_f1 / edge_acc / arg_score", f"{_f(s['node_f1'])} / {_f(s['edge_acc'])} / {_f(s['arg_score'])}"],
        ["node precision / recall", f"{_f(s['node_precision'])} / {_f(s['node_recall'])}"],
        ["format-error rate (runs)", _p(s["format_error_rate"])],
        ["std of per-episode success across runs (mean over episodes)", _f(s["success_std_episode"])],
        ["std of success rate across run seeds", _f(s["success_std_runs"])],
        ["infra errors (runs, excluded)", f"{s['infra_errors']}" + (f" {s['infra_kinds']}" if s["infra_kinds"] else "")],
        ["mean turns / ask_agent calls per run", f"{_f(s['mean_turns'], 2)} / {_f(s['mean_calls'], 2)}"],
        ["tokens per run: prompt / completion / reasoning",
         f"{_i(t['prompt_per_run'])} / {_i(t['completion_per_run'])} / {_i(t['reasoning_per_run'])}"],
        ["tokens total: prompt / completion (cached prompt)",
         f"{_i(t['prompt_total'])} / {_i(t['completion_total'])} ({_i(t['cached_total'])})"],
        ["cost total (USD, as reported by the API)", "-" if t["cost_total"] is None else f"{t['cost_total']:.4f}"],
        ["API latency per turn (s) / retries", f"{_f(s['latency_per_turn'], 2)} / {s['retries']}"],
        ["truncated turns (finish_reason length) / reasoning leaks", f"{s['truncated_turns']} / "
                                                                     f"{s['reasoning_leak_turns']}"],
        ["diagnostic (not SPEC): success if overlapping free-text paraphrases pass",
         _p(s["diagnostic_success_paraphrase_ok"])],
        ["diagnostic (not SPEC): success if gold edge order is ignored", _p(s["diagnostic_success_order_free"])],
    ]


def _failure_table(s: dict) -> str:
    n = s["runs_sample"] if s["basis"] == "sample" else s["runs_greedy"]
    ng = s["runs_greedy"]
    rows = []
    for f in E.FAILURE_REASONS:
        a, g = s["failures"].get(f, 0), s["failures_greedy"].get(f, 0)
        if a or g:
            rows.append([f, str(a), _p(a / n if n else None), str(s["sole_failures"].get(f, 0)), str(g),
                         _p(g / ng if ng else None)])
    if not rows:
        return "(no failures)"
    basis = "temperature runs" if s["basis"] == "sample" else "greedy runs (no temperature runs)"
    return _table(["failure reason (a run can have several)", basis, "rate", "only reason", "greedy runs", "rate"],
                  rows)


def render_model(tag: str, m: dict, brief: bool = False) -> str:
    s, k = m["all"], m["k"]
    lines = [f"## {tag} (`{m['model']}`)", ""]
    notes = [f"backend {m.get('backend')}", f"temperature runs k={k} at {m['sample_temperatures'] or '-'}",
             f"temperature applied: {', '.join(m['temperature_applied'])}", f"reasoning: {', '.join(m['reasoning'])}"]
    if m["providers"]:
        notes.append("providers: " + ", ".join(f"{p} ({n})" for p, n in sorted(m["providers"].items())))
    if m["stale_runs_dropped"] or m["runs_of_other_episodes_dropped"]:
        notes.append(f"dropped {m['stale_runs_dropped']} stale runs, {m['runs_of_other_episodes_dropped']} runs of "
                     f"episodes not in the episode file")
    lines += ["; ".join(notes) + ".", ""]
    if m.get("warning"):
        lines += [f"WARNING: {m['warning']}", ""]
    if "False" in m["temperature_applied"]:
        lines += ["Note: the API dropped `temperature` for this model, so the temperature runs and the greedy run "
                  "all sample at the provider default.", ""]
    lines += [_table(["metric", "value"], _overall_rows(s, k)), ""]
    lines += ["By domain", "", _group_table(m["by_domain"], k, "domain"), ""]
    lines += ["By graph type", "", _group_table(m["by_type"], k, "type"), ""]
    if not brief:
        lines += ["By node count", "", _group_table(m["by_nodes"], k, "nodes"), ""]
    lines += ["Failure reasons", "", _failure_table(s), ""]
    if not brief and s["end_reasons"]:
        lines += ["End reasons: " + ", ".join(f"{e} {n}" for e, n in sorted(s["end_reasons"].items())), ""]
    return "\n".join(lines)


def render_comparison(comp: dict) -> str:
    tags = list(comp["models"])
    ms = comp["models"]
    k = max(ms[t]["k"] for t in tags)
    rows = []

    def row(label, fn):
        rows.append([label] + [fn(ms[t]["all"]) for t in tags])

    row("success (temperature runs) [95% CI]", lambda s: _p(s["success"]) + _ci(s["success_ci95"]))
    row(f"pass^{k}", lambda s: _p(s["pass^k"]))
    row(f"pass@{k}", lambda s: _p(s["pass@k"]))
    row("greedy success", lambda s: _p(s["greedy_success"]))
    row("node_f1", lambda s: _f(s["node_f1"]))
    row("edge_acc", lambda s: _f(s["edge_acc"]))
    row("arg_score", lambda s: _f(s["arg_score"]))
    row("format-error rate", lambda s: _p(s["format_error_rate"]))
    row("std of per-episode success", lambda s: _f(s["success_std_episode"]))
    row("infra errors (excluded)", lambda s: str(s["infra_errors"]))
    row("mean turns", lambda s: _f(s["mean_turns"], 2))
    row("prompt / completion tokens per run",
        lambda s: f"{_i(s['tokens']['prompt_per_run'])} / {_i(s['tokens']['completion_per_run'])}")
    row("diagnostic: success if free-text paraphrases pass", lambda s: _p(s["diagnostic_success_paraphrase_ok"]))
    row("diagnostic: success if edge order is ignored", lambda s: _p(s["diagnostic_success_order_free"]))
    for dom in sorted({d for t in tags for d in ms[t]["by_domain"]}):
        rows.append([f"success: {dom}"] + [_p(ms[t]["by_domain"].get(dom, {}).get("success")) for t in tags])
    for typ in ("single", "chain", "dag"):
        if any(typ in ms[t]["by_type"] for t in tags):
            rows.append([f"success: {typ}"] + [_p(ms[t]["by_type"].get(typ, {}).get("success")) for t in tags])
    out = [f"## Comparison over the {comp['episodes']} episodes every model has", "",
           _table(["metric"] + tags, rows), ""]
    if comp["delta_vs_first"]:
        drows = []
        for t, d in comp["delta_vs_first"].items():
            for mode in ("sample", "greedy"):
                x = d.get(mode)
                if x:
                    drows.append([f"{t} - {tags[0]}", mode, str(x["episodes"]),
                                  f"{100 * x['delta']:+.1f} pts" + _ci(x["ci95"]),
                                  f"{x['better']} / {x['worse']} / {x['same']}"])
        if drows:
            out += ["Paired difference in per-episode success (bootstrap 95% interval over episodes)", "",
                    _table(["models", "runs", "episodes", "difference", "episodes better / worse / same"], drows),
                    ""]
    return "\n".join(out)


def render_markdown(rep: dict, brief: bool = False) -> str:
    parts = [render_model(t, m, brief) for t, m in rep["models"].items()]
    if rep.get("comparison"):
        parts.append(render_comparison(rep["comparison"]))
    return "\n".join(parts)


# ---------------------------------------------------------------------------------------------------------------
# Trajectories (reading runs by eye)
# ---------------------------------------------------------------------------------------------------------------
def _j(x: Any, n: int = 160) -> str:
    s = json.dumps(x, ensure_ascii=False) if not isinstance(x, str) else x
    return s if len(s) <= n else s[: n - 3] + "..."


def render_run(r: dict, ep: dict | None = None) -> str:
    status = "SUCCESS" if r.get("success") else ("INFRA " + str((r.get("infra_error") or {}).get("kind"))
                                                 if r.get("infra_error") else "FAIL " + ",".join(r.get("failures", [])))
    lines = [f"### {r['episode_id']} ({r.get('domain')}/{r.get('type')}, {r.get('n_nodes')} nodes) "
             f"seed {r['run_seed']} temp {r['temperature']} -> {status}"]
    if ep:
        lines.append(f"request: {ep['request']}")
        for i, n in enumerate(ep["nodes"]):
            lines.append(f"  gold {i}: {n['agent']}.{n['skill']} {_j(n.get('input'), 220)}")
        lines.append(f"  gold edges: {ep.get('edges')}")
    calls = {(c["turn"], c["index"]): c for c in r.get("calls") or []}
    for t in r.get("trajectory") or []:
        head = f"  t{t['turn']}"
        if t.get("finish_reason") not in (None, "stop", "tool_calls"):
            head += f" [{t['finish_reason']}]"
        if t.get("content"):
            lines.append(f"{head} text: {_j(t['content'], 300)}")
            head = "    "
        idx = 0
        for c in t["calls"]:
            res = c.get("result") or {}
            extra = ""
            if c.get("name") == "ask_agent":
                mc = calls.get((t["turn"], idx)) or {}
                idx += 1
                extra = f" node={mc.get('node')} f1={_f(mc.get('arg_f1'), 2)}"
            lines.append(f"{head} {c.get('name')} {_j(c.get('arguments'), 260)} -> {_j(res, 80)}{extra}")
            head = "    "
    if r.get("final_reply") is not None:
        lines.append(f"  final: {_j(r['final_reply'], 300)}")
    if r.get("nodes"):
        bad = [n for n in r["nodes"] if not n["matched"] or any(v < 1.0 for v in (n.get("fields") or {}).values())]
        for n in bad:
            lines.append(f"  node {n['index']} {n['agent']}.{n['skill']}: matched={n['matched']} "
                         f"f1={_f(n['arg_f1'], 2)} fields={_j({k: round(v, 2) for k, v in (n.get('fields') or {}).items()}, 200)}")
    if r.get("edges"):
        bad_e = [e["edge"] for e in r["edges"] if not e["satisfied"]]
        if bad_e:
            lines.append(f"  unsatisfied edges: {bad_e}")
    return "\n".join(lines)


def show_runs(paths: list[str], episodes_file: str | None, n_fail: int, ids: list[str]) -> str:
    eps = {}
    if episodes_file:
        with open(episodes_file, encoding="utf-8") as fh:
            eps = {e["id"]: e for e in (json.loads(x) for x in fh if x.strip())}
    loaded = load_results(paths, episodes_file)
    out = []
    for tag, m in loaded.items():
        runs = sorted(m["runs"].values(), key=lambda r: (r["episode_id"], int(r["run_seed"])))
        picked = [r for r in runs if r["episode_id"] in ids] if ids else [r for r in runs if not r["success"]][:n_fail]
        if ids:
            picked += [r for r in m["infra"].values() if r["episode_id"] in ids]
        out.append(f"# {tag}: {len(picked)} runs\n")
        out += [render_run(r, eps.get(r["episode_id"])) + "\n" for r in picked]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+", help="results JSONL files from evaluate.py")
    ap.add_argument("--episodes", default=None, help="keep only runs of these episodes (content must match)")
    ap.add_argument("--out", default=None, help="output prefix for .json and .md")
    ap.add_argument("--show", type=int, default=0, help="print N failed runs per model (with --episodes: gold too)")
    ap.add_argument("--show-id", default=None, help="print every run of these episode ids (comma-separated)")
    a = ap.parse_args(argv)
    if a.show or a.show_id:
        print(show_runs(a.results, a.episodes, a.show, [x.strip() for x in (a.show_id or "").split(",") if x.strip()]))
        return 0
    rep = build_report(a.results, a.episodes)
    md = render_markdown(rep)
    if a.out:
        prefix = a.out
    else:
        tags = list(rep["models"])
        name = tags[0] if len(tags) == 1 else "compare_" + "__".join(tags)
        prefix = os.path.join(os.path.dirname(os.path.abspath(a.results[0])), name[:150] + ".report")
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    with open(prefix + ".md", "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    print(md)
    print(f"\nwrote {prefix}.json and {prefix}.md", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
