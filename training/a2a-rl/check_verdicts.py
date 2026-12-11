"""Validate an auditor's verdict file against its audit shard.

    python check_verdicts.py <shard.jsonl> <verdicts.jsonl>

Verdict line: {"id": "...", "verdict": "keep"|"fix"|"drop", "reason": "short",
               "nodes": [{"agent", "skill", "input"}], "edges": [[s, t], ...]}   (nodes/edges only for fix)

Prints every problem and exits 1 if there is any; exits 0 when the file is valid.
Checks: every shard id exactly once and no unknown ids; verdict in keep/fix/drop; non-empty reason;
for fix: nodes and edges present, agents/skills/fields valid for the domain and the agent owns the skill,
"<node-k>" references exact and pointing to another node, edges valid and acyclic, huggingface edges
equal to the references and field kinds matching; a fix must change something; a keep needs an
episode that is already valid (otherwise fix or drop it).
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from convert import graph_problems  # noqa: E402

VERDICTS = ("keep", "fix", "drop")
ALLOWED_KEYS = {"id", "verdict", "reason", "nodes", "edges"}


def _strip_nodes(nodes):
    return [{"agent": n.get("agent"), "skill": n.get("skill"), "input": n.get("input")} if isinstance(n, dict) else n
            for n in nodes]


def _same_graph(a_nodes, a_edges, b_nodes, b_edges) -> bool:
    try:
        return (_strip_nodes(a_nodes) == _strip_nodes(b_nodes)
                and sorted(map(tuple, a_edges)) == sorted(map(tuple, b_edges)))
    except TypeError:
        return False


def parse_verdict_lines(path) -> tuple[list[tuple[int, dict]], list[str]]:
    rows, probs = [], []
    with open(path, encoding="utf-8") as f:
        for no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                probs.append(f"line {no}: not valid JSON ({e.msg})")
                continue
            if not isinstance(obj, dict):
                probs.append(f"line {no}: not a JSON object")
                continue
            rows.append((no, obj))
    return rows, probs


def check_rows(episodes: dict[str, dict], rows: list[tuple[int, dict]], require_all: bool = True,
               ) -> tuple[list[str], dict[str, dict]]:
    """episodes: id -> compact shard line (needs domain, nodes, edges). Returns (problems, valid verdicts by id)."""
    probs: list[str] = []
    seen = collections.Counter()
    valid: dict[str, dict] = {}
    for no, v in rows:
        vid = v.get("id")
        tag = f"line {no} ({vid})"
        if not isinstance(vid, str) or not vid:
            probs.append(f"line {no}: missing id")
            continue
        seen[vid] += 1
        if seen[vid] > 1:
            probs.append(f"{tag}: id appears more than once")
            continue
        if vid not in episodes:
            probs.append(f"{tag}: unknown id (not in the shard)")
            continue
        mine: list[str] = []
        extra = set(v) - ALLOWED_KEYS
        if extra:
            mine.append(f"unexpected keys {sorted(extra)}")
        verdict = v.get("verdict")
        if verdict not in VERDICTS:
            mine.append(f"verdict must be one of {VERDICTS}, got {verdict!r}")
        reason = v.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            mine.append("reason must be a non-empty string")
        ep = episodes[vid]
        has_graph = v.get("nodes") not in (None, []) or v.get("edges") not in (None, [])
        if verdict == "fix":
            if "nodes" not in v or "edges" not in v:
                mine.append("a fix needs both nodes and edges (the full corrected lists)")
            else:
                for p in graph_problems(ep["domain"], v["nodes"], v["edges"]):
                    mine.append(f"fix: {p}")
                if not mine and _same_graph(v["nodes"], v["edges"], ep["nodes"], ep["edges"]):
                    mine.append("fix is identical to the episode; use keep")
        elif verdict in ("keep", "drop"):
            if has_graph:
                mine.append(f"nodes/edges are only allowed for fix (verdict is {verdict})")
            if verdict == "keep":
                gp = graph_problems(ep["domain"], _strip_nodes(ep["nodes"]), ep["edges"])
                if gp:
                    mine.append("keep, but the episode is not valid as it stands (fix or drop it): " + "; ".join(gp))
        if mine:
            probs.extend(f"{tag}: {m}" for m in mine)
        else:
            valid[vid] = v
    if require_all:
        missing = [i for i in episodes if i not in seen]
        for i in missing:
            probs.append(f"{i}: no verdict for this shard id")
    return probs, valid


def load_shard(path) -> dict[str, dict]:
    eps = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                e = json.loads(line)
                eps[e["id"]] = e
    return eps


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    shard_path, verdict_path = argv
    episodes = load_shard(shard_path)
    rows, probs = parse_verdict_lines(verdict_path)
    p2, valid = check_rows(episodes, rows, require_all=True)
    probs += p2
    counts = collections.Counter(v.get("verdict") for _, v in rows)
    for p in probs:
        print(p)
    print(f"{verdict_path}: {len(rows)} verdicts for {len(episodes)} shard episodes "
          f"(keep {counts.get('keep', 0)}, fix {counts.get('fix', 0)}, drop {counts.get('drop', 0)}); "
          f"{len(probs)} problem(s)")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
