"""Merge audit verdicts into the candidates and write the final data (SPEC 3).

    python apply_audit.py --pass1 <verdict files...> [--pass2 <verdict files...>] [--emit-review-shards N]

Pass 1 verdicts cover the audit shards (eval candidates + train pool). Pass 2 verdicts (optional) cover
the merged eval set written by --emit-review-shards and override pass 1 for the ids they cover:
drop wins, fix replaces nodes/edges, keep leaves the pass 1 result. Candidates without a pass 1
verdict are left out (reported as unaudited). Signatures and graph types are recomputed; a train
episode whose signature equals a final eval multi-node signature, or whose normalized request equals
a final eval request, is removed from train.

Writes <out-dir>/eval.jsonl, <out-dir>/train.jsonl and <out-dir>/stats.json (default
training/a2a-rl/data/), and with --emit-review-shards N the merged eval set as N compact files
<review-dir>/eval-review-<n>.jsonl (default ~/.ambient-a2a/a2a-rl/audit/).
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import convert  # noqa: E402
from check_verdicts import check_rows, parse_verdict_lines  # noqa: E402

CAND_DIR = convert.OUT_DIR / "candidates"
AUDIT_DIR = convert.OUT_DIR / "audit"
DATA_DIR = HERE / "data"
FINAL_KEYS = ("id", "domain", "dependency", "source", "request", "nodes", "edges", "signature", "type", "split",
              "audit")


def _by_name(path: Path) -> str:
    m = re.search(r"(shard-\d+|eval-review-\d+)", path.name)
    return m.group(1) if m else path.name.split(".")[0]


def _clean_nodes(nodes):
    return [{"agent": n["agent"], "skill": n["skill"], "input": dict(n["input"])} for n in nodes]


def _finalize_graph(ep: dict, nodes, edges) -> None:
    """Set nodes/edges in topological order (stable) and recompute signature and type."""
    nodes = _clean_nodes(nodes)
    edges = sorted({(int(s), int(t)) for s, t in edges})
    order = convert.topo_order(len(nodes), edges)
    if order is not None and order != list(range(len(nodes))):
        nodes, edges = convert.reorder(nodes, edges, order)
    ep["nodes"] = nodes
    ep["edges"] = [list(e) for e in edges]
    ep["signature"] = convert.signature(ep["domain"], nodes, edges)
    ep["type"] = convert.graph_type(len(nodes), edges)


def _load_pass(files: list[Path], episodes: dict[str, dict], label: str):
    """Validate verdict files against the given episodes; returns (problems, {id: (verdict, by)})."""
    compact = {i: convert.compact_line(e) for i, e in episodes.items()}
    problems, out = [], {}
    for path in files:
        rows, probs = parse_verdict_lines(path)
        p2, valid = check_rows(compact, rows, require_all=False)
        problems += [f"{label} {path.name}: {p}" for p in probs + p2]
        for vid, v in valid.items():
            if vid in out:
                problems.append(f"{label} {path.name}: {vid}: already judged in {out[vid][1]}")
                continue
            out[vid] = (v, _by_name(path))
    return problems, out


def merge(candidates: dict[str, dict], pass1: dict, pass2: dict | None = None):
    """Returns (merged episodes by id, info). Episodes keep their split; dropped/unaudited are left out."""
    merged, info = {}, collections.Counter()
    for vid, ep in candidates.items():
        if vid not in pass1:
            info[f"unaudited_{ep['split']}"] += 1
            continue
        v, by = pass1[vid]
        if v["verdict"] == "drop":
            info[f"dropped_pass1_{ep['split']}"] += 1
            continue
        e = {k: ep[k] for k in ("id", "domain", "dependency", "source", "request", "split")}
        _finalize_graph(e, v["nodes"] if v["verdict"] == "fix" else ep["nodes"],
                        v["edges"] if v["verdict"] == "fix" else ep["edges"])
        e["audit"] = {"verdict": v["verdict"], "reason": v["reason"].strip(), "by": by}
        merged[vid] = e
    for vid, (v, by) in (pass2 or {}).items():
        e = merged.get(vid)
        if e is None:
            continue
        review = {"verdict": v["verdict"], "reason": v["reason"].strip(), "by": by}
        if v["verdict"] == "drop":
            del merged[vid]
            info[f"dropped_pass2_{e['split']}"] += 1
            continue
        if v["verdict"] == "fix":
            _finalize_graph(e, v["nodes"], v["edges"])
            e["audit"]["verdict"] = "fix"
            info[f"fixed_pass2_{e['split']}"] += 1
        e["audit"]["review"] = review
    return merged, info


def remove_leakage(merged: dict[str, dict]):
    eval_eps = [e for e in merged.values() if e["split"] == "eval"]
    eval_sigs = {e["signature"] for e in eval_eps if len(e["nodes"]) >= 2}
    eval_reqs = {convert.norm_request(e["request"]) for e in eval_eps}
    removed = collections.Counter()
    train = []
    for e in merged.values():
        if e["split"] != "train":
            continue
        if e["signature"] in eval_sigs:
            removed["signature_in_eval"] += 1
            continue
        if convert.norm_request(e["request"]) in eval_reqs:
            removed["request_in_eval"] += 1
            continue
        train.append(e)
    eval_eps.sort(key=lambda e: e["id"])
    train.sort(key=lambda e: e["id"])
    return eval_eps, train, dict(removed)


def _final(e: dict) -> dict:
    return {k: e[k] for k in FINAL_KEYS}


def split_stats(eps: list[dict]) -> dict:
    out = {}
    for dom in sorted({e["domain"] for e in eps}):
        de = [e for e in eps if e["domain"] == dom]
        out[dom] = {
            "episodes": len(de),
            "by_type": convert.type_counts(de),
            "by_verdict": dict(collections.Counter(e["audit"]["verdict"] for e in de)),
            "by_type_and_verdict": {f"{t}/{v}": c for (t, v), c in sorted(
                collections.Counter((e["type"], e["audit"]["verdict"]) for e in de).items())},
            "reviewed_in_pass2": sum(1 for e in de if "review" in e["audit"]),
            "node_count_histogram": {str(k): v for k, v in sorted(collections.Counter(len(e["nodes"]) for e in de).items())},
            "edge_count_histogram": {str(k): v for k, v in sorted(collections.Counter(len(e["edges"]) for e in de).items())},
        }
    out["total"] = len(eps)
    return out


def emit_review_shards(eval_eps: list[dict], n: int, review_dir: Path, seed: int = convert.SEED) -> list[Path]:
    review_dir.mkdir(parents=True, exist_ok=True)
    shards = [[] for _ in range(n)]
    for i, e in enumerate(sorted(eval_eps, key=lambda e: (e["domain"], e["type"], e["id"]))):
        shards[i % n].append(e)
    rng = random.Random(seed)
    paths = []
    for k, sh in enumerate(shards, 1):
        rng.shuffle(sh)
        p = review_dir / f"eval-review-{k}.jsonl"
        with p.open("w", encoding="utf-8") as f:
            for e in sh:
                line = convert.compact_line(e, split="eval")
                line["flags"] = [f"pass1:{e['audit']['verdict']}", f"pass1_reason:{e['audit']['reason']}"]
                f.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
        paths.append(p)
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pass1", nargs="+", type=Path, required=True, help="verdict files for the audit shards")
    ap.add_argument("--pass2", nargs="*", type=Path, default=[], help="verdict files for the eval review shards")
    ap.add_argument("--candidates", type=Path, default=CAND_DIR, help="dir with eval.jsonl and train_pool.jsonl")
    ap.add_argument("--out-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--emit-review-shards", type=int, default=0, metavar="N")
    ap.add_argument("--review-dir", type=Path, default=AUDIT_DIR)
    ap.add_argument("--skip-invalid", action="store_true",
                    help="ignore invalid verdicts (their episodes count as unaudited) instead of failing")
    args = ap.parse_args(argv)

    candidates = {}
    for name, split in (("eval.jsonl", "eval"), ("train_pool.jsonl", "train")):
        for e in convert.read_jsonl(args.candidates / name):
            e["split"] = split
            candidates[e["id"]] = e

    problems, pass1 = _load_pass(args.pass1, candidates, "pass1")
    pass2 = {}
    if args.pass2:
        merged1, _ = merge(candidates, pass1)
        review_set = {i: e for i, e in merged1.items() if e["split"] == "eval"}
        p2, pass2 = _load_pass(args.pass2, review_set, "pass2")
        problems += p2
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        print(f"{len(problems)} problem(s) in the verdicts", file=sys.stderr)
        if not args.skip_invalid:
            print("nothing written (run check_verdicts.py, or pass --skip-invalid)", file=sys.stderr)
            return 1

    merged, info = merge(candidates, pass1, pass2)
    eval_eps, train, leaked = remove_leakage(merged)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    convert.write_jsonl(args.out_dir / "eval.jsonl", [_final(e) for e in eval_eps])
    convert.write_jsonl(args.out_dir / "train.jsonl", [_final(e) for e in train])
    cand_counts = collections.Counter((e["split"], e["domain"]) for e in candidates.values())
    verdict_counts = collections.Counter(
        (candidates[i]["split"], candidates[i]["domain"], v["verdict"]) for i, (v, _) in pass1.items())
    stats = {
        "candidates": {f"{s}/{d}": c for (s, d), c in sorted(cand_counts.items())},
        "pass1_verdicts": {f"{s}/{d}/{v}": c for (s, d, v), c in sorted(verdict_counts.items())},
        "pass2_verdicts": dict(collections.Counter(v["verdict"] for v, _ in pass2.values())),
        "merge": dict(sorted(info.items())),
        "removed_from_train_for_leakage": leaked,
        "invalid_verdicts_skipped": len(problems),
        "eval": split_stats(eval_eps),
        "train": split_stats(train),
    }
    (args.out_dir / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"eval {len(eval_eps)}, train {len(train)} -> {args.out_dir}")
    print(json.dumps({k: stats[k] for k in ("merge", "removed_from_train_for_leakage")}))
    if args.emit_review_shards:
        for p in emit_review_shards(eval_eps, args.emit_review_shards, args.review_dir):
            print("review shard", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
