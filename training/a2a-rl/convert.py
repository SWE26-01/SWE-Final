"""TaskBench improved.parquet -> A2A episodes (SPEC 2), split (SPEC 3) and audit shards.

    python -I convert.py [--raw ~/.ambient-a2a/datasets/taskbench] [--out ~/.ambient-a2a/a2a-rl]

Writes <out>/candidates/{eval,train_pool}.jsonl, <out>/candidates/stats.json and
<out>/audit/shard-01.jsonl ... shard-08.jsonl (compact lines for the auditors).

The graph helpers here (signature, graph_type, topo_order, graph_problems, compact_line) are shared
by check_verdicts.py and apply_audit.py.
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog  # noqa: E402

SEED = 7
HOME = Path.home()
RAW_DIR = HOME / ".ambient-a2a" / "datasets" / "taskbench"
OUT_DIR = HOME / ".ambient-a2a" / "a2a-rl"
SOURCE_FILE = "improved.parquet"

EVAL_QUOTA = {"single": 40, "chain": 110, "dag": 50}  # per domain
TRAIN_POOL = 1000  # per domain
TRAIN_SINGLE_SHARE = 0.20
N_SHARDS = 8

REF_RE = re.compile(r"^<node-(\d+)>$")
# any reference-like token inside a string: <node-3>, <node-3-output>, <node-id-3>, <node_3.output.text> ...
ANY_REF_RE = re.compile(r"<\s*node[-_ ]?(?:id[-_ ]?)?(\d+)")
VARIANT_REF_RE = re.compile(r"^\s*<\s*node[-_ ]?(?:id[-_ ]?)?(\d+)(?:[-_.:][^<>]*)?>\s*$")
TASK_REF_RE = re.compile(r"^\s*<node[-_ ]([A-Za-z][^<>]*)>\s*$")

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".bmp")
AUDIO_EXT = (".wav", ".mp3", ".flac", ".ogg")
VIDEO_EXT = (".mp4", ".avi", ".mov")

LANGS = {"english", "french", "spanish", "german", "italian", "chinese", "japanese", "korean", "portuguese",
         "russian", "arabic", "hindi", "dutch", "swedish", "greek", "turkish", "mandarin", "en", "fr", "es",
         "de", "it", "zh", "ja", "ko", "pt", "ru", "ar", "hi", "nl"}
LANG_GLUE = {"to", "from", "into", "in", "language", "->", "-", "target", "source", ":"}

ORDER_RE = re.compile(
    r"\b(then|after|afterwards?|once|before|beforehand|first|firstly|second|secondly|third|finally|lastly|"
    r"next|later|subsequently|following|followed|prior|until|eventually|ultimately|meanwhile|when|upon|"
    r"in the end|at the end|to start|start by|begin|begin by|depending on|based on)\b", re.I)


# ---------------------------------------------------------------------------------------------
# text normalization
# ---------------------------------------------------------------------------------------------
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def norm_request(text: str) -> str:
    """Normalization used to compare requests for leakage: lowercase, alphanumerics only, single spaces."""
    t = str(text).translate(_QUOTES).lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def norm_loose(text: str) -> str:
    """Normalization for 'is this value written in the request': keeps @ . : / + - _ inside tokens."""
    t = str(text).translate(_QUOTES).lower()
    t = re.sub(r"[^a-z0-9@.:/+\-_]+", " ", t)
    toks = [tok.strip(".:/+-_") for tok in t.split()]
    return " ".join(tok for tok in toks if tok)


def value_in_request(value: str, request: str) -> bool:
    v = norm_loose(value)
    if not v:
        return True
    return f" {v} " in f" {norm_loose(request)} "


# ---------------------------------------------------------------------------------------------
# graph helpers (shared)
# ---------------------------------------------------------------------------------------------
def topo_order(n: int, edges) -> list[int] | None:
    """Stable topological order (smallest index first among ready nodes); None if there is a cycle."""
    indeg = [0] * n
    succ = collections.defaultdict(list)
    for s, t in edges:
        succ[s].append(t)
        indeg[t] += 1
    ready = sorted(i for i in range(n) if indeg[i] == 0)
    order = []
    while ready:
        x = ready.pop(0)
        order.append(x)
        for y in succ[x]:
            indeg[y] -= 1
            if indeg[y] == 0:
                ready.append(y)
                ready.sort()
    return order if len(order) == n else None


def graph_type(n: int, edges) -> str:
    """single (1 node); chain (one directed path through all nodes); dag (anything else, incl. parallel)."""
    if n <= 1:
        return "single"
    es = {tuple(e) for e in edges}
    if len(es) == n - 1:
        outd = collections.Counter(s for s, _ in es)
        ind = collections.Counter(t for _, t in es)
        if all(outd[i] <= 1 and ind[i] <= 1 for i in range(n)) and topo_order(n, es) is not None:
            starts = [i for i in range(n) if ind[i] == 0]
            if len(starts) == 1:
                return "chain"
    return "dag"


def signature(domain: str, nodes: list[dict], edges) -> str:
    """domain | sorted skill multiset | sorted edge list as skill pairs."""
    skills = [nd["skill"] for nd in nodes]
    pairs = sorted(f"{skills[s]}>{skills[t]}" for s, t in {tuple(e) for e in edges})
    return f"{domain}|{','.join(sorted(skills))}|{','.join(pairs)}"


def literal_kind(value: str) -> str:
    v = str(value).strip().strip("'\"").lower()
    if v.endswith(IMAGE_EXT):
        return "image"
    if v.endswith(AUDIO_EXT):
        return "audio"
    if v.endswith(VIDEO_EXT):
        return "video"
    return "text"


def refs_in(value) -> list[int]:
    return [int(m) for m in ANY_REF_RE.findall(str(value))]


def implied_edges(nodes: list[dict]) -> set[tuple[int, int]]:
    """Edges implied by "<node-k>" values (resource dependency)."""
    out = set()
    for j, nd in enumerate(nodes):
        for v in (nd.get("input") or {}).values():
            for k in refs_in(v):
                out.add((k, j))
    return out


def graph_problems(domain: str, nodes, edges) -> list[str]:
    """Everything that makes a (nodes, edges) graph invalid for its domain. Empty list = valid.

    Used for audited graphs: every field must belong to the skill, values are non-empty strings,
    "<node-k>" references are exact and point to another node, edges are valid and acyclic, and for
    huggingface edges equal the references and every field gets a value of its kind.
    """
    probs: list[str] = []
    if domain not in catalog.DOMAINS:
        return [f"unknown domain {domain!r}"]
    idx = catalog.skill_index(domain)
    agents = set(catalog.agent_ids(domain))
    if not isinstance(nodes, list) or not nodes:
        return ["nodes must be a non-empty list"]
    n = len(nodes)
    out_kind = []
    for j, nd in enumerate(nodes):
        sk = nd.get("skill") if isinstance(nd, dict) else None
        out_kind.append(idx[sk]["output_kind"] if sk in idx else None)
    for j, nd in enumerate(nodes):
        where = f"node {j}"
        if not isinstance(nd, dict):
            probs.append(f"{where}: not an object")
            continue
        extra_keys = set(nd) - {"agent", "skill", "input", "i"}
        if extra_keys:
            probs.append(f"{where}: unexpected keys {sorted(extra_keys)}")
        if "i" in nd and nd["i"] != j:
            probs.append(f"{where}: 'i' is {nd['i']!r} but the node is at position {j}")
        agent, skill, inp = nd.get("agent"), nd.get("skill"), nd.get("input")
        if agent not in agents:
            probs.append(f"{where}: unknown agent {agent!r}")
        if skill not in idx:
            probs.append(f"{where}: unknown skill {skill!r}")
            continue
        if agent in agents and idx[skill]["agent"] != agent:
            probs.append(f"{where}: agent {agent!r} does not own skill {skill!r} (owner: {idx[skill]['agent']})")
        if not isinstance(inp, dict):
            probs.append(f"{where}: input must be an object")
            continue
        fields = idx[skill]["fields"]
        for name, val in inp.items():
            if name not in fields:
                probs.append(f"{where}: field {name!r} is not an input of {skill} (fields: {list(fields)})")
                continue
            if not isinstance(val, str):
                probs.append(f"{where}: {name} must be a string, got {type(val).__name__}")
                continue
            if not val.strip():
                probs.append(f"{where}: {name} is empty (leave the field out instead)")
                continue
            has_ref = "<node" in val
            m = REF_RE.match(val)
            if has_ref and not m:
                probs.append(f"{where}: {name}={val!r}: a reference must be exactly \"<node-k>\"")
                continue
            if m:
                if domain == "dailylifeapis":
                    probs.append(f"{where}: {name}: dailylifeapis has no result references (temporal only)")
                    continue
                k = int(m.group(1))
                if k >= n:
                    probs.append(f"{where}: {name}: <node-{k}> points to a missing node")
                    continue
                if k == j:
                    probs.append(f"{where}: {name}: <node-{k}> points to itself")
                    continue
                vkind = out_kind[k]
            else:
                vkind = literal_kind(val)
            if domain == "huggingface":
                fkind = fields[name]["type"]
                if vkind != fkind:
                    src = f"node {m.group(1)} outputs {vkind}" if m else f"value is {vkind}"
                    probs.append(f"{where}: {name} is a {fkind} field but {src} ({val!r})")
    # edges
    es = []
    if not isinstance(edges, list):
        probs.append("edges must be a list")
    else:
        for e in edges:
            if (not isinstance(e, (list, tuple)) or len(e) != 2
                    or not all(isinstance(x, int) and not isinstance(x, bool) for x in e)):
                probs.append(f"edge {e!r}: must be [source_index, target_index]")
                continue
            s, t = e
            if not (0 <= s < n and 0 <= t < n):
                probs.append(f"edge {e!r}: index out of range (0..{n - 1})")
                continue
            if s == t:
                probs.append(f"edge {e!r}: self loop")
                continue
            if (s, t) in es:
                probs.append(f"edge {e!r}: duplicate")
                continue
            es.append((s, t))
        if es and topo_order(n, es) is None:
            probs.append("edges contain a cycle")
    if domain == "huggingface" and isinstance(edges, list):
        imp = {(k, j) for (k, j) in implied_edges([nd if isinstance(nd, dict) else {} for nd in nodes])
               if k < n and k != j}
        if set(es) != imp:
            probs.append(f"huggingface edges must equal the references: edges {sorted(es)} vs implied {sorted(imp)}")
    return probs


def compact_line(ep: dict, split: str | None = None) -> dict:
    """One audit line (SPEC-independent compact form for auditors)."""
    dom = ep["domain"]
    idx = catalog.skill_index(dom)
    used = []
    for nd in ep["nodes"]:
        if nd["skill"] not in used:
            used.append(nd["skill"])
    skills = {}
    for s in used:
        info = idx[s]
        skills[s] = {"agent": info["agent"],
                     "fields": {name: f"({f['type']}) {f['desc']}" for name, f in info["fields"].items()},
                     "output_kind": info["output_kind"]}
    return {"id": ep["id"], "split": split or ep.get("split"), "domain": dom, "dependency": ep["dependency"],
            "request": ep["request"],
            "nodes": [{"i": i, "agent": nd["agent"], "skill": nd["skill"], "input": nd["input"]}
                      for i, nd in enumerate(ep["nodes"])],
            "edges": [list(e) for e in ep["edges"]], "flags": ep.get("flags", []),
            "skills": skills, "all_skills": {s: info["agent"] for s, info in idx.items()}}


def make_episode(domain: str, raw_id: str, raw_type: str, request: str, nodes: list[dict], edges,
                 flags: list[str]) -> dict:
    edges = sorted({tuple(e) for e in edges})
    return {"id": f"{catalog.ID_PREFIX[domain]}-{raw_id}", "domain": domain,
            "dependency": catalog.DEPENDENCY[domain],
            "source": {"benchmark": "TaskBench", "domain": domain, "id": str(raw_id), "type": raw_type,
                       "file": SOURCE_FILE},
            "request": request, "nodes": nodes, "edges": [list(e) for e in edges],
            "signature": signature(domain, nodes, edges), "type": graph_type(len(nodes), edges),
            "flags": list(dict.fromkeys(flags))}


def reorder(nodes: list[dict], edges, order: list[int]):
    """Apply a node order; remaps edges and "<node-k>" references."""
    new_of = {old: new for new, old in enumerate(order)}

    def fix(v):
        return ANY_REF_RE.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + str(new_of.get(int(m.group(1)), int(m.group(1)))), v)

    out_nodes = []
    for old in order:
        nd = nodes[old]
        out_nodes.append({"agent": nd["agent"], "skill": nd["skill"],
                          "input": {k: fix(v) if isinstance(v, str) else v for k, v in nd["input"].items()}})
    out_edges = sorted((new_of[s], new_of[t]) for s, t in edges)
    return out_nodes, out_edges


# ---------------------------------------------------------------------------------------------
# row conversion
# ---------------------------------------------------------------------------------------------
class Skip(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _load_json(s):
    try:
        return json.loads(s)
    except Exception as e:  # noqa: BLE001
        raise Skip("unparseable", f"json: {e}") from None


def _scalar_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return None


def convert_dailylifeapis(row: dict, stats: collections.Counter) -> dict:
    domain = "dailylifeapis"
    idx = catalog.skill_index(domain)
    request = str(row.get("instruction") or "").strip()
    if not request:
        raise Skip("empty_request")
    raw_nodes = _load_json(row["tool_nodes"])
    raw_links = _load_json(row["tool_links"]) if row.get("tool_links") not in (None, "") else []
    if not isinstance(raw_nodes, list) or not raw_nodes or not isinstance(raw_links, list):
        raise Skip("unparseable", "nodes/links not lists")
    tasks = []
    for nd in raw_nodes:
        if not isinstance(nd, dict) or not isinstance(nd.get("task"), str) or not isinstance(nd.get("arguments"), list):
            raise Skip("unparseable", "node shape")
        tasks.append(nd["task"])
    unknown = [t for t in tasks if t not in idx]
    if unknown:
        raise Skip("skill_not_in_catalog", ",".join(unknown))
    flags: list[str] = []
    nodes = []
    for nd in raw_nodes:
        skill = nd["task"]
        fields = idx[skill]["fields"]
        inp: dict[str, str] = {}
        for a in nd["arguments"]:
            if not isinstance(a, dict) or not isinstance(a.get("name"), str):
                raise Skip("unparseable", "argument shape")
            name, val = a["name"], a.get("value")
            if val is None:
                flags.append(f"null_value:{name}")
                continue
            if not isinstance(val, str):
                sv = _scalar_str(val)
                val = sv if sv is not None else json.dumps(val, ensure_ascii=False)
                flags.append(f"nonstring_value:{name}")
            if name in inp:
                flags.append(f"dup_field:{name}")
                continue
            if name not in fields:
                flags.append(f"extra_field:{name}")
            if "<node" in val:
                flags.append(f"ref_in_temporal:{name}")
            inp[name] = val
        for f in fields:
            if f not in inp:
                flags.append(f"missing_field:{f}")
        for name, val in inp.items():
            if val.strip() and not value_in_request(val, request):
                flags.append(f"value_not_in_request:{name}")
        nodes.append({"agent": idx[skill]["agent"], "skill": skill, "input": inp})
    # edges: tool_links are by task name
    pos = collections.defaultdict(list)
    for i, t in enumerate(tasks):
        pos[t].append(i)
    edges = set()
    for ln in raw_links:
        if not isinstance(ln, dict):
            raise Skip("unparseable", "link shape")
        s, t = ln.get("source"), ln.get("target")
        if s not in pos or t not in pos:
            raise Skip("dangling_edge", f"{s}->{t}")
        if len(pos[s]) > 1 or len(pos[t]) > 1:
            raise Skip("ambiguous_edge", f"{s}->{t} (task used twice)")
        if s == t:
            raise Skip("cycle", f"self link {s}")
        edges.add((pos[s][0], pos[t][0]))
    order = topo_order(len(nodes), edges)
    if order is None:
        raise Skip("cycle", "tool_links")
    if order != list(range(len(nodes))):
        stats["dl_nodes_reordered"] += 1
        nodes, edges = reorder(nodes, edges, order)
    if len(nodes) > 1 and edges and not ORDER_RE.search(request):
        flags.append("no_order_words")
    return make_episode(domain, str(row["id"]), str(row.get("type")), request, nodes, edges, flags)


def _is_lang_param(v: str) -> bool:
    toks = re.findall(r"[a-z]+|->", v.lower())
    return bool(toks) and len(toks) <= 5 and any(t in LANGS for t in toks) and all(t in LANGS or t in LANG_GLUE for t in toks)


def _looks_question(item) -> bool:
    value, _, is_ref, _ = item
    return not is_ref and value.strip().strip("'\"").endswith("?")


def convert_huggingface(row: dict, stats: collections.Counter) -> dict:
    domain = "huggingface"
    idx = catalog.skill_index(domain)
    request = str(row.get("instruction") or "").strip()
    if not request:
        raise Skip("empty_request")
    raw_nodes = _load_json(row["tool_nodes"])
    raw_links = _load_json(row["tool_links"]) if row.get("tool_links") not in (None, "") else []
    if not isinstance(raw_nodes, list) or not raw_nodes or not isinstance(raw_links, list):
        raise Skip("unparseable", "nodes/links not lists")
    tasks, args = [], []
    for nd in raw_nodes:
        if not isinstance(nd, dict) or not isinstance(nd.get("task"), str) or not isinstance(nd.get("arguments"), list):
            raise Skip("unparseable", "node shape")
        a_list = []
        for a in nd["arguments"]:
            if isinstance(a, str):
                a_list.append(a)
                continue
            sv = _scalar_str(a)
            if sv is None:
                raise Skip("unparseable", f"argument {a!r}")
            a_list.append(sv)
        tasks.append(nd["task"])
        args.append(a_list)
    skills = [catalog.HF_SKILL_BY_TASK.get(t) for t in tasks]
    if any(s is None for s in skills):
        raise Skip("skill_not_in_catalog", ",".join(t for t, s in zip(tasks, skills) if s is None))
    n = len(tasks)
    flags: list[str] = []

    # references: numeric (possibly 1-based) and by task name
    num_refs = [(k, j) for j, al in enumerate(args) for a in al for k in refs_in(a)]
    task_refs = {}  # (j, arg position) -> node index
    for j, al in enumerate(args):
        for p, a in enumerate(al):
            m = TASK_REF_RE.match(a)
            if m and not ANY_REF_RE.search(a):
                name = m.group(1).strip().lower()
                hits = [i for i, t in enumerate(tasks) if t.lower() == name or catalog.kebab(t) == catalog.kebab(name)]
                if len(hits) == 1:
                    task_refs[(j, p)] = hits[0]

    def valid(offset):
        es = {(k - offset, j) for k, j in num_refs} | {(t, j) for (j, _), t in task_refs.items()}
        if any(not (0 <= s < n) or s == t for s, t in es):
            return None
        return es if topo_order(n, es) is not None else None

    offset = 0
    edges = valid(0)
    if edges is None:
        edges = valid(1) if num_refs and min(k for k, _ in num_refs) >= 1 else None
        if edges is None:
            missing = any(k >= n for k, _ in num_refs)
            raise Skip("ref_missing_node" if missing else "ref_cycle")
        offset = 1
        flags.append("refs_reindexed_1based")
        stats["hf_refs_reindexed_1based"] += 1

    def shift(v):
        return ANY_REF_RE.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + str(int(m.group(1)) - offset), v)

    links = {(ln.get("source"), ln.get("target")) for ln in raw_links if isinstance(ln, dict)}
    implied_pairs = {(tasks[s], tasks[t]) for s, t in edges}
    if links != implied_pairs:
        flags.append("tool_links_differ")
        stats["hf_tool_links_mismatch"] += 1
    if any(s not in tasks or t not in tasks for s, t in links):
        stats["hf_tool_links_dangling"] += 1

    nodes = []
    for j, (skill, al) in enumerate(zip(skills, args)):
        fields = [(name, f["type"]) for name, f in idx[skill]["fields"].items()]
        items = []  # (value, kind, is_ref, is_lang)
        for p, a in enumerate(al):
            if (j, p) in task_refs:
                v = f"<node-{task_refs[(j, p)]}>"
                flags.append("ref_by_task_name")
            elif VARIANT_REF_RE.match(a):
                v = f"<node-{int(VARIANT_REF_RE.match(a).group(1)) - offset}>"
                if not REF_RE.match(a.strip()):
                    flags.append("ref_normalized")
            else:
                v = shift(a)
            m = REF_RE.match(v)
            if m:
                kind = idx[skills[int(m.group(1))]]["output_kind"]
                items.append((v, kind, True, False))
            else:
                if "<node" in v:
                    kind = "text"
                else:
                    kind = literal_kind(v)
                items.append((v, kind, False, _is_lang_param(v)))
        used = [False] * len(items)
        inp: dict[str, str] = {}
        # pass 1: same kind, in order; language parameters ("French") last; a `question` field prefers a
        # literal question and a `context` field a non-question (TaskBench often swaps the two)
        for name, fkind in fields:
            cands = [i for i, it in enumerate(items) if not used[i] and it[1] == fkind]
            if not cands:
                continue
            pref = [i for i in cands if not items[i][3]] or cands
            if name == "question":
                pref = [i for i in pref if _looks_question(items[i])] or pref
            elif name == "context":
                pref = [i for i in pref if not _looks_question(items[i])] or pref
            pick = pref[0]
            if pick != cands[0] and not items[cands[0]][3]:
                flags.append(f"arg_reordered:{name}")
            used[pick] = True
            inp[name] = items[pick][0]
        # pass 2: unfilled fields take leftovers of another kind
        for name, fkind in fields:
            if name in inp:
                continue
            left = [i for i in range(len(items)) if not used[i] and not items[i][3]]
            if not left:
                flags.append(f"missing_field:{name}")
                continue
            used[left[0]] = True
            inp[name] = items[left[0]][0]
            flags.append(f"kind_mismatch:{name}")
        # pass 3: leftovers become extra fields
        extra_n = 0
        for i, it in enumerate(items):
            if not used[i]:
                extra_n += 1
                inp[f"_extra{extra_n}"] = it[0]
                flags.append(f"extra_arg:{it[0][:40]}")
        for name, val in inp.items():
            if "<node" in val and not REF_RE.match(val):
                flags.append(f"embedded_ref:{name}")
            elif not REF_RE.match(val) and not value_in_request(val, request):
                flags.append(f"value_not_in_request:{name}")
        nodes.append({"agent": idx[skill]["agent"], "skill": skill, "input": inp})
    order = topo_order(n, edges)
    if order != list(range(n)):
        stats["hf_nodes_reordered"] += 1
        nodes, edges = reorder(nodes, edges, order)
    return make_episode(domain, str(row["id"]), str(row.get("type")), request, nodes, edges, flags)


CONVERTERS = {"dailylifeapis": convert_dailylifeapis, "huggingface": convert_huggingface}


def convert_domain(domain: str, raw_dir: Path):
    import pandas as pd

    df = pd.read_parquet(raw_dir / f"data_{domain}" / SOURCE_FILE)
    stats = collections.Counter()
    skipped = collections.Counter()
    skip_examples = collections.defaultdict(list)
    episodes = []
    seen_ids = set()
    for row in df.to_dict("records"):
        try:
            ep = CONVERTERS[domain](row, stats)
        except Skip as s:
            skipped[s.reason] += 1
            if len(skip_examples[s.reason]) < 5:
                skip_examples[s.reason].append(f"{row.get('id')}: {s.detail}"[:160])
            continue
        if ep["id"] in seen_ids:
            skipped["duplicate_id"] += 1
            continue
        seen_ids.add(ep["id"])
        episodes.append(ep)
    return episodes, {"raw_rows": len(df), "converted": len(episodes), "filtered": dict(skipped),
                      "filtered_total": sum(skipped.values()), "filter_examples": dict(skip_examples),
                      "notes": dict(stats)}


# ---------------------------------------------------------------------------------------------
# split (SPEC 3)
# ---------------------------------------------------------------------------------------------
def split_domain(episodes: list[dict], domain: str, seed: int = SEED):
    rng = random.Random(seed)
    eps = sorted(episodes, key=lambda e: e["id"])
    rng.shuffle(eps)
    by_type = collections.defaultdict(list)
    for e in eps:
        by_type[e["type"]].append(e)
    eval_eps, eval_reqs, eval_sigs = [], set(), set()
    for typ in ("single", "chain", "dag"):
        got = 0
        for e in by_type[typ]:
            if got >= EVAL_QUOTA[typ]:
                break
            r = norm_request(e["request"])
            if r in eval_reqs:
                continue
            if typ != "single" and e["signature"] in eval_sigs:
                continue  # one eval episode per multi-node signature
            eval_eps.append(e)
            eval_reqs.add(r)
            if typ != "single":
                eval_sigs.add(e["signature"])
            got += 1
        if got < EVAL_QUOTA[typ]:
            print(f"warning: {domain}: only {got} eval {typ} candidates (quota {EVAL_QUOTA[typ]})", file=sys.stderr)
    eval_ids = {e["id"] for e in eval_eps}
    excluded = collections.Counter()
    avail_single, avail_multi = [], []
    train_reqs = set()
    for e in eps:
        if e["id"] in eval_ids:
            continue
        if e["type"] != "single" and e["signature"] in eval_sigs:
            excluded["signature_in_eval"] += 1
            continue
        r = norm_request(e["request"])
        if r in eval_reqs:
            excluded["request_in_eval"] += 1
            continue
        if r in train_reqs:
            excluded["duplicate_request"] += 1
            continue
        train_reqs.add(r)
        (avail_single if e["type"] == "single" else avail_multi).append(e)
    n_single = min(round(TRAIN_POOL * TRAIN_SINGLE_SHARE), len(avail_single))
    n_multi = min(TRAIN_POOL - n_single, len(avail_multi))
    if n_single + n_multi < TRAIN_POOL:  # fill from singles if multi-node ran out
        n_single = min(TRAIN_POOL - n_multi, len(avail_single))
    train = rng.sample(avail_single, n_single) + rng.sample(avail_multi, n_multi)
    train.sort(key=lambda e: e["id"])
    eval_eps.sort(key=lambda e: e["id"])
    for e in eval_eps:
        e["split"] = "eval"
    for e in train:
        e["split"] = "train"
    info = {"available_after_exclusion": {"single": len(avail_single), "multi": len(avail_multi)},
            "excluded_from_train": dict(excluded)}
    return eval_eps, train, info


def write_shards(eval_eps: list[dict], train: list[dict], audit_dir: Path, n_shards: int = N_SHARDS,
                 prefix: str = "shard", seed: int = SEED) -> list[Path]:
    """Deal episodes round-robin (sorted by domain/type so every shard gets the same mix), then shuffle."""
    audit_dir.mkdir(parents=True, exist_ok=True)
    shards = [[] for _ in range(n_shards)]
    for group in (eval_eps, train):
        g = sorted(group, key=lambda e: (e["domain"], e["type"], e["id"]))
        for i, e in enumerate(g):
            shards[i % n_shards].append(e)
    rng = random.Random(seed)
    paths = []
    for i, sh in enumerate(shards, 1):
        rng.shuffle(sh)
        p = audit_dir / f"{prefix}-{i:02d}.jsonl"
        with p.open("w", encoding="utf-8") as f:
            for e in sh:
                f.write(json.dumps(compact_line(e), ensure_ascii=False, separators=(",", ":")) + "\n")
        paths.append(p)
    return paths


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def type_counts(eps):
    c = collections.Counter(e["type"] for e in eps)
    return {t: c.get(t, 0) for t in ("single", "chain", "dag")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", type=Path, default=RAW_DIR)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    args = ap.parse_args(argv)

    all_eval, all_train = [], []
    stats = {"seed": SEED, "source_file": SOURCE_FILE, "domains": {}}
    for domain in catalog.DOMAINS:
        eps, cstats = convert_domain(domain, args.raw)
        ev, tr, sinfo = split_domain(eps, domain)
        flag_counts = collections.Counter(f.split(":", 1)[0] for e in eps for f in set(e["flags"]))
        src_vs_graph = collections.Counter(f"{e['source']['type']}->{e['type']}" for e in eps
                                           if e["source"]["type"] != e["type"])
        stats["domains"][domain] = {
            **cstats,
            "converted_by_type": type_counts(eps),
            "taskbench_type_vs_graph_type": dict(src_vs_graph),
            "episodes_with_flag": dict(sorted(flag_counts.items(), key=lambda kv: -kv[1])),
            "episodes_without_flags": sum(1 for e in eps if not e["flags"]),
            "eval_candidates": type_counts(ev), "train_pool": type_counts(tr), **sinfo,
        }
        all_eval += ev
        all_train += tr
    cand = args.out / "candidates"
    write_jsonl(cand / "eval.jsonl", all_eval)
    write_jsonl(cand / "train_pool.jsonl", all_train)
    paths = write_shards(all_eval, all_train, args.out / "audit")
    stats["totals"] = {"eval_candidates": len(all_eval), "train_pool": len(all_train)}
    stats["shards"] = [str(p) for p in paths]
    (cand / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({d: {k: v for k, v in s.items() if k in ("raw_rows", "converted", "filtered", "eval_candidates",
                                                                "train_pool", "excluded_from_train")}
                      for d, s in stats["domains"].items()}, indent=1))
    print("wrote", cand / "eval.jsonl", cand / "train_pool.jsonl", cand / "stats.json")
    for p in paths:
        print("shard", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
