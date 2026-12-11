"""A2A environment and scoring for A2A-TaskBench (SPEC.md 1.2, 1.3, 4, 5).

One module for evaluation and the RL reward, so both score the same way:

    build_messages(episode, cards=None)            -> initial OpenAI wire-format messages (system, user, cards call, cards result)
    to_template_messages(messages)                 -> copy with tool_call arguments as dicts (for HF chat templates)
    MockA2A(episode, run_seed=0, cards=None)       -> .handle(call, turn) -> tool result JSON string
    parse_qwen_tool_calls(text)                    -> (calls, content, malformed)
    parse_openai_message(msg)                      -> (calls, content, malformed)
    EpisodeRunner(cards_for=None).run(episode, policy, run_seed=0, max_turns=None) -> trajectory + metrics
    value_sim(pred, gold, refs=None), arg_f1(pred_input, gold_input, refs=None)
    episode_metrics(episode, call_log, end_reason, final_reply, format_errors=0) -> (metrics, nodes, edges, failures)
    step_reward(completion, state, episode)        -> (reward, details)
    gold_trajectory(episode, run_seed=0, cards=None) -> gold turns; oracle_policy(...) replays them
    aggregate_runs(runs)                           -> stability report (success, pass^k, pass@k, ...) by domain/type

A parsed call is a dict {"id", "name", "arguments", "error"}: `arguments` is a dict (None only when an OpenAI
`arguments` string is not a JSON object), `error` is None or a short code (the call is then malformed).
Everything here is deterministic: ids come from sha1(f"{episode_id}|{key}|{run_seed}").
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import re
import statistics
import string
import sys
import unicodedata
from collections import Counter
from typing import Any, Callable

_HERE = os.path.dirname(os.path.abspath(__file__))

SYSTEM_PROMPT = (
    "You are LG Home Agent, the orchestrator of a person's smart home. You complete the person's request by asking "
    "other agents over A2A. Use only agents and skills that appear in their Agent Cards. Ask one skill per sub-task the "
    "person asked for, and nothing they did not ask for. Fill the skill's input fields with the values the person "
    "gave. When a step needs the result of an earlier step, wait for that step's result and pass its artifact `ref` as "
    "the input value. When a step must happen after another one, ask it only after the earlier one has completed. "
    "Steps that do not depend on each other may be asked in the same turn. When everything is done, reply to the "
    "person with a short summary and do not call any tool."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "list_agent_cards",
        "description": "Read the A2A Agent Cards of the agents this person may use: each agent's id, name, description "
                       "and skills (id, description, input fields). Call it before ask_agent.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "ask_agent",
        "description": "Ask one agent to run one of its skills over A2A (SendMessage with one DataPart {type: <skill>, "
                       "...input}). Returns the A2A Task; a completed Task has an artifact whose `ref` you can pass as "
                       "an input value to a later ask_agent when that step needs this result.",
        "parameters": {"type": "object", "properties": {
            "agent": {"type": "string", "description": "agent id from list_agent_cards"},
            "skill": {"type": "string", "description": "skill id of that agent"},
            "input": {"type": "object", "description": "the skill's input fields; a value may be an artifact ref "
                                                       "(artifact://...) returned by an earlier ask_agent"}},
            "required": ["agent", "skill", "input"], "additionalProperties": False}}},
]
TOOL_NAMES = ("list_agent_cards", "ask_agent")
CARDS_CALL_ID = "call_cards"

FAILURE_REASONS = ("wrong_agent_or_skill", "missing_node", "extra_call", "order_violation", "bad_ref", "bad_args",
                   "no_final_reply", "format_error", "max_turns")

GOLD_REPLY = "Done: I asked the agents for every step you requested, and all of them completed."

# huggingface skill -> output kind (TaskBench tool_desc.json output-type; sentence-similarity -> text).
# Used only when catalog.skill_index is unavailable (e.g. tests with fixture cards).
HF_OUTPUT_KIND = {
    "token-classification": "text", "translation": "text", "summarization": "text", "question-answering": "text",
    "conversational": "text", "text-generation": "text", "sentence-similarity": "text",
    "tabular-classification": "text", "object-detection": "text", "image-classification": "text",
    "image-to-image": "image", "image-to-text": "text", "text-to-image": "image", "text-to-video": "video",
    "visual-question-answering": "text", "document-question-answering": "text", "image-segmentation": "image",
    "depth-estimation": "image", "text-to-speech": "audio", "automatic-speech-recognition": "text",
    "audio-to-audio": "audio", "audio-classification": "text", "image-editing": "image",
}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ---------------------------------------------------------------------------------------------------------------
# Catalog (imported lazily: catalog.py is the source of the Agent Cards)
# ---------------------------------------------------------------------------------------------------------------
def _catalog():
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    import catalog  # noqa: PLC0415

    return catalog


@functools.lru_cache(maxsize=None)
def _cards_cached(domain: str) -> str:
    cards = _catalog().cards(domain)
    if isinstance(cards, dict) and "agents" in cards:
        cards = cards["agents"]
    return _dumps(list(cards))


def load_cards(domain: str) -> list[dict]:
    """All Agent Cards of a domain, from catalog.cards (a fresh copy)."""
    return json.loads(_cards_cached(domain))


@functools.lru_cache(maxsize=None)
def _catalog_output_kinds(domain: str) -> dict:
    try:
        idx = _catalog().skill_index(domain)
        return {s: v.get("output_kind") for s, v in idx.items() if isinstance(v, dict) and v.get("output_kind")}
    except Exception:  # noqa: BLE001 - catalog missing or of another shape: fall back to the table above
        return {}


def output_kind(domain: str, skill: str) -> str:
    if domain == "dailylifeapis":
        return "status"
    return _catalog_output_kinds(domain).get(skill) or HF_OUTPUT_KIND.get(skill, "text")


def stable_hex(episode_id: str, key: str, run_seed: Any) -> str:
    return hashlib.sha1(f"{episode_id}|{key}|{run_seed}".encode("utf-8")).hexdigest()[:8]


def default_max_turns(episode: dict) -> int:
    return len(episode["nodes"]) + 3


def graph_type(episode: dict) -> str | None:
    """single | chain | dag: the episode's own graph type, else TaskBench's."""
    return episode.get("type") or (episode.get("source") or {}).get("type")


# ---------------------------------------------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------------------------------------------
def build_messages(episode: dict, cards: list[dict] | None = None) -> list[dict]:
    """system, user request, assistant list_agent_cards call (id call_cards), tool result with the domain's cards."""
    if cards is None:
        cards = load_cards(episode["domain"])
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": episode["request"]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": CARDS_CALL_ID, "type": "function", "function": {"name": "list_agent_cards", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": CARDS_CALL_ID, "content": _dumps({"agents": cards})},
    ]


def to_template_messages(messages: list[dict]) -> list[dict]:
    """Deep copy with every tool_call `arguments` JSON string turned into a dict (HF chat templates need a mapping).
    Arguments that are not a JSON object are left as they are."""
    out = []
    for m in messages:
        m = copy.deepcopy(m)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                fn = tc.get("function", tc)
                a = fn.get("arguments")
                if isinstance(a, str):
                    try:
                        v = json.loads(a) if a.strip() else {}
                    except ValueError:
                        continue
                    if isinstance(v, dict):
                        fn["arguments"] = v
        out.append(m)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Parsing model output
# ---------------------------------------------------------------------------------------------------------------
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)
_TOOL_BLOCK = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)
_FUNCTION = re.compile(r"<function=([^>\n]*)>(.*?)(?:</function>|\Z)", re.S)
_FENCE = re.compile(r"^```[A-Za-z0-9_+-]*[ \t]*\n?(.*?)\n?[ \t]*```$", re.S)
_SPECIAL_END = ("<|im_end|>", "<|endoftext|>")


def _strip_thinking(text: str) -> str:
    for tok in _SPECIAL_END:
        i = text.find(tok)
        if i >= 0:
            text = text[:i]
    text = _THINK_BLOCK.sub("", text)
    if "</think>" in text:  # generation started inside an opened <think>: drop everything up to its end
        text = text.split("</think>")[-1]
    if "<think>" in text:  # unclosed <think>: the rest is thinking
        text = text.split("<think>")[0]
    return text


def _strip_fences(s: str) -> str:
    s = s.strip()
    m = _FENCE.match(s)
    return m.group(1).strip() if m else s


def _check_ask(call: dict) -> None:
    """Set call["error"] for an ask_agent call whose agent/skill/input are not well formed."""
    a = call.get("arguments")
    if call.get("name") != "ask_agent" or not isinstance(a, dict) or call.get("error"):
        return
    if not isinstance(a.get("agent"), str) or not isinstance(a.get("skill"), str):
        call["error"] = "missing_agent_or_skill"
    elif not isinstance(a.get("input"), dict):
        call["error"] = "input_not_object"


def _parse_params(body: str) -> tuple[dict, bool]:
    """<parameter=NAME>\nVALUE\n</parameter> ... -> ({name: raw value}, ok). A missing </parameter> is tolerated."""
    parts = body.split("<parameter=")
    ok = not parts[0].strip()
    params: dict[str, str] = {}
    for part in parts[1:]:
        m = re.match(r"([^>\n]*)>(.*)", part, re.S)
        if not m or not m.group(1).strip():
            ok = False
            continue
        name, value = m.group(1).strip(), m.group(2)
        end = value.find("</parameter>")
        if end >= 0:
            if value[end + len("</parameter>"):].strip():
                ok = False
            value = value[:end]
        params[name] = value.strip()
    return params, ok


def parse_qwen_tool_calls(text: str | None) -> tuple[list[dict], str, bool]:
    """Qwen3.5 XML tool calls -> (calls, content, malformed).

    Tolerates whitespace, several calls, text before (or after) the calls, <think>...</think> blocks and a missing
    closing </tool_call> / </function> / </parameter>. ask_agent's `input` must hold a JSON object (code fences are
    stripped; nothing else is repaired); otherwise the call keeps the raw value and is marked malformed.
    """
    text = _strip_thinking(text or "")
    calls: list[dict] = []
    malformed = False
    outside: list[str] = []
    pos = 0
    for blk in _TOOL_BLOCK.finditer(text):
        outside.append(text[pos:blk.start()])
        pos = blk.end()
        inner = blk.group(1)
        if "<tool_call>" in inner:
            malformed = True
        funcs = list(_FUNCTION.finditer(inner))
        rest = _FUNCTION.sub("", inner).strip()
        if not funcs or rest:
            malformed = True
        for fm in funcs:
            name = fm.group(1).strip()
            params, ok = _parse_params(fm.group(2))
            ok = ok and "<function=" not in fm.group(2)
            call: dict[str, Any] = {"id": None, "name": name, "arguments": {}, "error": None if ok else "bad_params"}
            if name == "ask_agent":
                args: dict[str, Any] = {k: v for k, v in params.items() if k != "input"}
                if "input" in params:
                    raw = _strip_fences(params["input"])
                    try:
                        args["input"] = json.loads(raw)
                    except ValueError:
                        args["input"] = raw
                        call["error"] = call["error"] or "input_not_json"
                call["arguments"] = args
                _check_ask(call)
            else:
                call["arguments"] = params
            if not name:
                call["error"] = "no_function_name"
            if call["error"]:
                malformed = True
            calls.append(call)
    outside.append(text[pos:])
    content = "".join(outside)
    if re.search(r"</?tool_call>|<function=|</function>|<parameter=", content):
        malformed = True  # a call attempted outside the <tool_call> format
    return calls, content.strip(), malformed


def parse_openai_message(msg: Any) -> tuple[list[dict], str, bool]:
    """OpenAI chat message (content, tool_calls with JSON-string arguments) -> (calls, content, malformed).
    Qwen XML calls left in `content` (server without a tool parser) are parsed too. A string is parsed as Qwen text."""
    if msg is None:
        return [], "", False
    if isinstance(msg, str):
        return parse_qwen_tool_calls(msg)
    msg = _as_message(msg)
    content = msg.get("content")
    if isinstance(content, list):  # content parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    calls_x, text, malformed = parse_qwen_tool_calls(content if isinstance(content, str) else "")
    calls: list[dict] = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", tc) if isinstance(tc, dict) else {}
        name = fn.get("name")
        raw = fn.get("arguments")
        call: dict[str, Any] = {"id": tc.get("id") if isinstance(tc, dict) else None, "name": name, "error": None}
        if isinstance(raw, dict):
            call["arguments"] = raw
        elif raw is None or (isinstance(raw, str) and not raw.strip()):
            call["arguments"] = {}
        elif isinstance(raw, str):
            call["raw_arguments"] = raw
            try:
                v = json.loads(raw)
                if not isinstance(v, dict):
                    v, call["error"] = None, "arguments_not_object"
            except ValueError:
                v, call["error"] = None, "bad_json"
            call["arguments"] = v
        else:
            call["arguments"], call["error"] = None, "arguments_not_object"
        if not isinstance(name, str) or not name:
            call["name"], call["error"] = name or "", call["error"] or "no_function_name"
        _check_ask(call)
        if call["error"]:
            malformed = True
        calls.append(call)
    return calls + calls_x, text, malformed


def _normalize_call(call: dict) -> dict:
    """Accept a parsed call or an OpenAI tool_call ({"id", "function": {"name", "arguments"}})."""
    if "function" in call and "name" not in call:
        parsed, _, _ = parse_openai_message({"tool_calls": [call]})
        return parsed[0]
    return call


# ---------------------------------------------------------------------------------------------------------------
# Scoring primitives (SPEC 4)
# ---------------------------------------------------------------------------------------------------------------
_REF_GOLD = re.compile(r"^\s*<node-(\d+)>\s*$")
_REF_ANY = re.compile(r"<node-(\d+)>")
_KEEP_INNER = "@.:/+-"
_ARTICLES = frozenset({"a", "an", "the"})


def _to_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return _dumps(v)


def _is_punct(ch: str) -> bool:
    return ch in string.punctuation or unicodedata.category(ch).startswith("P")


def normalize_tokens(value: Any) -> list[str]:
    """lowercase, strip, collapse spaces, drop punctuation (keep @ . : / + - inside tokens), drop a/an/the."""
    out = []
    for tok in _to_text(value).lower().split():
        tok = "".join(ch for ch in tok if ch in _KEEP_INNER or not _is_punct(ch)).strip(_KEEP_INNER)
        if tok and tok not in _ARTICLES:
            out.append(tok)
    return out


def normalize_text(value: Any) -> str:
    return " ".join(normalize_tokens(value))


def gold_ref_node(gold: Any) -> int | None:
    """k if the gold value is the reference "<node-k>", else None."""
    m = _REF_GOLD.match(gold) if isinstance(gold, str) else None
    return int(m.group(1)) if m else None


def _norm_refs(refs: dict | None) -> dict[int, str]:
    out = {}
    for k, v in (refs or {}).items():
        out[int(k)] = v["ref"] if isinstance(v, dict) else v
    return out


def value_sim(pred: Any, gold: Any, refs: dict | None = None) -> float:
    """Similarity of a predicted input value to a gold value (SPEC 4).

    refs: {node index: "artifact://xxxxxxxx"} of the nodes completed before this call (int or str keys, or
    {"ref": ...} dicts as in a step state). Gold "<node-k>" -> 1.0 iff pred contains node k's ref, else 0.0.
    Otherwise 1.0 on equal normalized text, else token F1.
    """
    k = gold_ref_node(gold)
    if k is not None:
        ref = _norm_refs(refs).get(k)
        if not ref or pred is None:
            return 0.0
        return 1.0 if re.search(re.escape(ref) + r"(?![0-9a-fA-F])", _to_text(pred)) else 0.0
    if pred is None:
        return 0.0
    p, g = normalize_tokens(pred), normalize_tokens(gold)
    if p == g:
        return 1.0
    if not p or not g:
        return 0.0
    overlap = sum((Counter(p) & Counter(g)).values())
    if not overlap:
        return 0.0
    prec, rec = overlap / len(p), overlap / len(g)
    return 2 * prec * rec / (prec + rec)


def arg_f1(pred_input: Any, gold_input: dict | None, refs: dict | None = None) -> float:
    """F1 of predicted input fields against gold fields (SPEC 4); non-dict pred -> 0.0."""
    if not isinstance(pred_input, dict):
        return 0.0
    gold_input = gold_input or {}
    if not gold_input:
        return 1.0 if not pred_input else 0.5
    if not pred_input:
        return 0.0
    refs = _norm_refs(refs)
    s = sum(value_sim(pred_input.get(f), g, refs) for f, g in gold_input.items())
    if s <= 0:
        return 0.0
    prec, rec = s / len(pred_input), s / len(gold_input)
    return 2 * prec * rec / (prec + rec)


def predecessors(episode: dict) -> list[set[int]]:
    """Nodes each node waits for: the episode's edges plus every <node-k> mentioned in its input."""
    nodes = episode["nodes"]
    preds: list[set[int]] = [set() for _ in nodes]
    for u, v in episode.get("edges") or []:
        preds[int(v)].add(int(u))
    for j, node in enumerate(nodes):
        for val in (node.get("input") or {}).values():
            for k in _REF_ANY.findall(_to_text(val)):
                preds[j].add(int(k))
    return preds


def match_node(episode: dict, agent: Any, skill: Any, pred_input: Any, matched: set | dict,
               refs: dict | None = None, ready: set | None = None, candidates: list | None = None
               ) -> tuple[int | None, float]:
    """The gold node a call matches: same agent and skill, not matched yet, best arg_f1.
    Ties go to a node whose predecessors have completed (`ready`), then to the lowest index."""
    best = None
    pool = range(len(episode["nodes"])) if candidates is None else candidates
    for i in pool:
        node = episode["nodes"][i]
        if i in matched or node.get("agent") != agent or node.get("skill") != skill:
            continue
        f = arg_f1(pred_input, node.get("input") or {}, refs)
        key = (f, 1 if ready is None or i in ready else 0, -i)
        if best is None or key > best[0]:
            best = (key, i, f)
    return (best[1], best[2]) if best else (None, 0.0)


# ---------------------------------------------------------------------------------------------------------------
# Mock A2A agents (SPEC 1.3)
# ---------------------------------------------------------------------------------------------------------------
class MockA2A:
    """Deterministic A2A agents for one run of one episode.

    handle(call, turn) answers list_agent_cards / ask_agent / unknown tools and logs every ask_agent call:
    self.log[i] = {turn, index, id, agent, skill, input, status ("completed"|"failed"), error, node, arg_f1, ref,
    task_id, refs_visible}; self.node_turn {node: turn}, self.refs {node: ref} for matched nodes.
    """

    def __init__(self, episode: dict, run_seed: Any = 0, cards: list[dict] | None = None):
        self.episode = episode
        self.run_seed = run_seed
        self.cards = cards if cards is not None else load_cards(episode["domain"])
        self.skills = {c["id"]: {s["id"] for s in c.get("skills", [])} for c in self.cards}
        self.preds = predecessors(episode)
        self.log: list[dict] = []
        self.other: list[dict] = []
        self.node_call: dict[int, int] = {}
        self.node_turn: dict[int, int] = {}
        self.refs: dict[int, str] = {}

    def _hex(self, key: str) -> str:
        return stable_hex(self.episode["id"], key, self.run_seed)

    def refs_before(self, turn: int) -> dict[int, str]:
        """Refs of the nodes completed in a turn before `turn` (refs of the same turn are not usable)."""
        return {k: self.refs[k] for k, t in self.node_turn.items() if t < turn}

    def handle(self, call: dict, turn: int) -> str:
        call = _normalize_call(call)
        name = call.get("name")
        if name == "list_agent_cards":
            self.other.append({"turn": turn, "id": call.get("id"), "name": name})
            return _dumps({"agents": self.cards})
        if name != "ask_agent":
            self.other.append({"turn": turn, "id": call.get("id"), "name": name})
            return _dumps({"error": {"code": "UNKNOWN_TOOL", "message": f"there is no tool named {name!r}"}})

        index = sum(1 for r in self.log if r["turn"] == turn)
        key = f"call-{turn}-{index}"
        rec: dict[str, Any] = {"turn": turn, "index": index, "id": call.get("id"), "agent": None, "skill": None,
                               "input": None, "status": "failed", "error": None, "node": None, "arg_f1": None,
                               "ref": None, "task_id": None, "refs_visible": {}}
        self.log.append(rec)
        args = call.get("arguments")
        if not isinstance(args, dict):
            rec["error"] = "INVALID_ARGUMENTS"
            return _dumps({"error": {"code": "INVALID_ARGUMENTS"}})
        agent, skill, inp = args.get("agent"), args.get("skill"), args.get("input")
        rec.update(agent=agent, skill=skill, input=inp)
        if not isinstance(agent, str) or agent not in self.skills:
            rec["error"] = "AGENT_NOT_FOUND"
            return _dumps({"agent": agent, "error": {"code": "AGENT_NOT_FOUND"}})
        if not isinstance(skill, str) or skill not in self.skills[agent] or not isinstance(inp, dict):
            rec["error"] = "INVALID_INPUT" if isinstance(skill, str) and skill in self.skills[agent] else "SKILL_NOT_FOUND"
            rec["task_id"] = "task-" + self._hex(key + "/task")
            return _dumps({"agent": agent, "task": {"id": rec["task_id"], "status": {
                "state": "TASK_STATE_REJECTED", "message": rec["error"]}}})

        refs = self.refs_before(turn)
        done = set(refs)
        ready = {i for i, p in enumerate(self.preds) if p <= done}
        node, f = match_node(self.episode, agent, skill, inp, self.node_call, refs, ready)
        if node is not None:
            key = f"node-{node}"
            self.node_call[node] = len(self.log) - 1
            self.node_turn[node] = turn
        hx = self._hex(key)
        ref = "artifact://" + hx
        if node is not None:
            self.refs[node] = ref
        rec.update(status="completed", node=node, arg_f1=f if node is not None else None, ref=ref,
                   task_id="task-" + self._hex(key + "/task"), refs_visible={str(k): v for k, v in refs.items()})
        kind = output_kind(self.episode["domain"], skill)
        summary = f"{skill} completed" if kind == "status" else f"{kind} output of {skill}"
        return _dumps({"agent": agent, "task": {
            "id": rec["task_id"], "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [{"artifactId": hx, "name": f"{skill} result", "kind": kind, "ref": ref,
                           "summary": summary}]}})


# ---------------------------------------------------------------------------------------------------------------
# Episode metrics (SPEC 4)
# ---------------------------------------------------------------------------------------------------------------
def episode_metrics(episode: dict, call_log: list[dict], end_reason: str, final_reply: str | None,
                    format_errors: int = 0) -> tuple[dict, list[dict], list[dict], list[str]]:
    """Per-run metrics from a MockA2A log. end_reason: reply | empty_reply | format_error | max_turns.
    Returns (metrics, per-node detail, per-edge detail, failure reasons in FAILURE_REASONS order)."""
    nodes = episode["nodes"]
    edges = [(int(u), int(v)) for u, v in episode.get("edges") or []]
    gold_pairs = {(n.get("agent"), n.get("skill")) for n in nodes}
    matched = {r["node"]: r for r in call_log if r.get("node") is not None}
    n_calls = len(call_log)
    n_matched = len(matched)
    extra = [r for r in call_log if r["status"] == "completed" and r.get("node") is None]
    failed = [r for r in call_log if r["status"] != "completed"]

    reasons: set[str] = set()
    node_detail = []
    arg_sum = 0.0
    fields_ok = True
    for i, node in enumerate(nodes):
        r = matched.get(i)
        d: dict[str, Any] = {"index": i, "agent": node.get("agent"), "skill": node.get("skill"),
                             "matched": r is not None, "turn": None, "call": None, "ref": None, "arg_f1": 0.0,
                             "fields": {}}
        if r is not None:
            refs = r.get("refs_visible") or {}
            inp = r.get("input") if isinstance(r.get("input"), dict) else {}
            f = arg_f1(inp, node.get("input") or {}, refs)
            sims = {fld: value_sim(inp.get(fld), g, refs) for fld, g in (node.get("input") or {}).items()}
            d.update(turn=r["turn"], call=[r["turn"], r["index"]], ref=r.get("ref"), arg_f1=f, fields=sims)
            arg_sum += f
            for fld, s in sims.items():
                if gold_ref_node(node["input"][fld]) is not None:
                    if s < 1.0:
                        fields_ok = False
                        reasons.add("bad_ref")
                elif s < 0.5:
                    fields_ok = False
                    reasons.add("bad_args")
        node_detail.append(d)

    edge_detail = []
    sat = 0
    for u, v in edges:
        ok = u in matched and v in matched and matched[v]["turn"] > matched[u]["turn"]
        sat += ok
        if not ok and u in matched and v in matched:
            reasons.add("order_violation")
        edge_detail.append({"edge": [u, v], "satisfied": bool(ok)})

    precision = n_matched / n_calls if n_calls else 0.0
    recall = n_matched / len(nodes) if nodes else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    edge_acc = sat / len(edges) if edges else 1.0
    arg_score = arg_sum / len(nodes) if nodes else 1.0
    replied = end_reason == "reply" and bool((final_reply or "").strip())

    if n_matched < len(nodes):
        reasons.add("missing_node")
    for r in failed:
        reasons.add("wrong_agent_or_skill" if r.get("error") in ("AGENT_NOT_FOUND", "SKILL_NOT_FOUND")
                    else "format_error")
    for r in extra:
        reasons.add("extra_call" if (r.get("agent"), r.get("skill")) in gold_pairs else "wrong_agent_or_skill")
    if format_errors or end_reason == "format_error":
        reasons.add("format_error")
    if end_reason == "max_turns":
        reasons.add("max_turns")
    elif not replied:
        reasons.add("no_final_reply")

    # strict: a turn flagged as a format error (unknown tool, unreadable markup, non-object input) is a failed call
    success = (n_matched == len(nodes) and not extra and not failed and sat == len(edges) and fields_ok and replied
               and not format_errors and end_reason != "format_error")
    metrics = {"success": bool(success), "node_precision": precision, "node_recall": recall, "node_f1": f1,
               "edge_acc": edge_acc, "arg_score": arg_score, "format_errors": int(format_errors),
               "n_calls": n_calls, "n_matched": n_matched, "n_extra": len(extra), "n_failed": len(failed)}
    failures = [x for x in FAILURE_REASONS if x in reasons]
    assert success == (not failures), (success, failures)
    return metrics, node_detail, edge_detail, failures


# ---------------------------------------------------------------------------------------------------------------
# Episode runner
# ---------------------------------------------------------------------------------------------------------------
def _as_message(out: Any) -> dict:
    if isinstance(out, str):
        return {"role": "assistant", "content": out}
    if hasattr(out, "model_dump"):  # openai SDK ChatCompletionMessage
        out = out.model_dump()
    return dict(out or {})


class EpisodeRunner:
    """Runs one episode against a policy through MockA2A.

    policy(messages) -> assistant message dict {"content", "tool_calls"} in OpenAI format (a plain string is read as
    Qwen text). Calls of one turn run in parallel. The episode ends at the first turn with no tool call (its text is
    the final reply), after max_turns (default len(nodes) + 3) turns, or at a turn whose tool calls cannot be read
    at all (an unparseable call, or an OpenAI `arguments` that is not a JSON object): end_reason "format_error".
    Calls with a bad `input`, unknown tools or unknown agents/skills get an error result and the episode goes on.
    """

    def __init__(self, cards_for: Callable[[str], list[dict]] | None = None):
        self.cards_for = cards_for or load_cards

    def run(self, episode: dict, policy: Callable[[list[dict]], Any], run_seed: Any = 0,
            max_turns: int | None = None) -> dict:
        cards = self.cards_for(episode["domain"])
        messages = build_messages(episode, cards)
        mock = MockA2A(episode, run_seed, cards)
        max_turns = max_turns or default_max_turns(episode)
        end_reason, final_reply = "max_turns", None
        format_error_turns: list[int] = []
        turns = 0
        for turn in range(1, max_turns + 1):
            turns = turn
            msg = _as_message(policy(list(messages)))
            calls, content, malformed = parse_openai_message(msg)
            if not calls and not malformed:
                messages.append({"role": "assistant", "content": content})
                final_reply = content
                end_reason = "reply" if content.strip() else "empty_reply"
                break
            if not calls:  # only unreadable call markup
                messages.append({"role": "assistant", "content": msg.get("content") or ""})
                format_error_turns.append(turn)
                end_reason = "format_error"
                break
            used: set[str] = set()
            tool_calls = []
            for i, c in enumerate(calls):
                cid = c.get("id") if isinstance(c.get("id"), str) and c.get("id") else f"call_{turn}_{i}"
                while cid in used:
                    cid = f"{cid}_{i}"
                used.add(cid)
                c["id"] = cid
                if c.get("raw_arguments") is not None:
                    args_text = c["raw_arguments"]
                else:
                    args_text = _dumps(c["arguments"] if c.get("arguments") is not None else {})
                tool_calls.append({"id": cid, "type": "function",
                                   "function": {"name": c.get("name") or "", "arguments": args_text}})
            messages.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})
            bad_turn = malformed
            for c in calls:
                if c.get("name") not in TOOL_NAMES:
                    bad_turn = True
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": mock.handle(c, turn)})
            if bad_turn:
                format_error_turns.append(turn)
            if any(c.get("arguments") is None or not c.get("name") for c in calls):
                end_reason = "format_error"  # the history could not be sent back to a chat API
                break
        metrics, node_detail, edge_detail, failures = episode_metrics(
            episode, mock.log, end_reason, final_reply, len(format_error_turns))
        metrics["turns"] = turns
        return {"episode_id": episode["id"], "domain": episode.get("domain"),
                "type": graph_type(episode), "run_seed": run_seed, "max_turns": max_turns,
                "turns": turns, "end_reason": end_reason, "final_reply": final_reply,
                "format_error_turns": format_error_turns, "metrics": metrics, "nodes": node_detail,
                "edges": edge_detail, "failures": failures, "calls": mock.log, "other_calls": mock.other,
                "messages": messages}


# ---------------------------------------------------------------------------------------------------------------
# Gold trajectory and oracle
# ---------------------------------------------------------------------------------------------------------------
def gold_trajectory(episode: dict, run_seed: Any = 0, cards: list[dict] | None = None) -> list[dict]:
    """Gold turns: each turn asks the whole frontier (unmatched nodes whose predecessors have completed).

    Returns [{"turn", "frontier", "completed" (before the turn: {"k": {"turn", "ref"}}), "added" (this turn's
    nodes, same shape), "messages": [assistant message calling the frontier (OpenAI format, JSON-string arguments),
    its tool messages]}]. A "<node-k>" inside a longer text value is replaced by the ref as well. Refs come from
    MockA2A with the same seed, so they equal the refs a run with run_seed issues. Raises ValueError when the
    graph has a cycle or a gold call does not match its own node (a data or scoring bug).
    """
    cards = cards if cards is not None else load_cards(episode["domain"])
    mock = MockA2A(episode, run_seed, cards)
    nodes = episode["nodes"]
    preds = predecessors(episode)
    completed: dict[int, dict] = {}
    turns = []
    t = 0
    while len(completed) < len(nodes):
        frontier = [i for i in range(len(nodes)) if i not in completed and preds[i] <= set(completed)]
        if not frontier:
            raise ValueError(f"{episode['id']}: dependency cycle or bad edge among {sorted(set(range(len(nodes))) - set(completed))}")
        t += 1
        tool_calls, results, new = [], [], {}
        for j, i in enumerate(frontier):
            node = nodes[i]
            inp = {}
            for f, v in (node.get("input") or {}).items():
                k = gold_ref_node(v)
                if k is not None:
                    inp[f] = completed[k]["ref"]
                elif isinstance(v, str):  # a ref inside text: pass the ref there too
                    inp[f] = _REF_ANY.sub(lambda m: completed[int(m.group(1))]["ref"], v)
                else:
                    inp[f] = v
            args = {"agent": node["agent"], "skill": node["skill"], "input": inp}
            cid = f"call_{t}_{j}"
            tool_calls.append({"id": cid, "type": "function",
                               "function": {"name": "ask_agent", "arguments": _dumps(args)}})
            result = mock.handle({"id": cid, "name": "ask_agent", "arguments": args, "error": None}, t)
            rec = mock.log[-1]
            if rec["node"] != i:
                raise ValueError(f"{episode['id']}: gold call for node {i} matched node {rec['node']} "
                                 f"({rec['error'] or 'arg tie'})")
            new[i] = {"turn": t, "ref": rec["ref"]}
            results.append({"role": "tool", "tool_call_id": cid, "content": result})
        turns.append({"turn": t, "frontier": frontier,
                      "completed": {str(k): dict(v) for k, v in sorted(completed.items())},
                      "added": {str(k): dict(v) for k, v in sorted(new.items())},
                      "messages": [{"role": "assistant", "content": None, "tool_calls": tool_calls}] + results})
        completed.update(new)
    return turns


def oracle_policy(episode: dict, run_seed: Any = 0, cards: list[dict] | None = None,
                  reply: str = GOLD_REPLY) -> Callable[[list[dict]], dict]:
    """A policy that replays gold_trajectory turn by turn, then replies with `reply`."""
    turns = gold_trajectory(episode, run_seed, cards)

    def policy(messages: list[dict]) -> dict:
        k = sum(1 for m in messages if m.get("role") == "assistant") - 1  # minus the cards call
        if k < len(turns):
            return copy.deepcopy(turns[k]["messages"][0])
        return {"role": "assistant", "content": reply}

    return policy


# ---------------------------------------------------------------------------------------------------------------
# Step reward (SPEC 5)
# ---------------------------------------------------------------------------------------------------------------
def step_reward(completion: Any, state: dict, episode: dict) -> tuple[float, dict]:
    """Reward in [0, 1] for one completion at one RL state.

    completion: Qwen3.5 text (XML tool calls) or an OpenAI assistant message. Malformed call -> 0. Done state ->
    1 if no call and non-empty text. Otherwise each call scores 0.3 + 0.7 * arg_f1 if it matches a frontier node
    (same agent and skill, each node once), else 0; reward = mean(call scores) * (0.7 + 0.3 * covered / |frontier|).
    """
    if completion is None or isinstance(completion, str):
        calls, content, malformed = parse_qwen_tool_calls(completion)
    else:
        calls, content, malformed = parse_openai_message(completion)
    details: dict[str, Any] = {"n_calls": len(calls), "malformed": malformed, "matched": [], "scores": [],
                               "covered": 0, "frontier": len(state.get("frontier") or []), "reason": ""}
    if malformed:
        details["reason"] = "malformed"
        return 0.0, details
    if state.get("done"):
        ok = not calls and bool(content.strip())
        details["reason"] = "reply" if ok else ("called_tool_when_done" if calls else "empty_reply")
        return (1.0 if ok else 0.0), details
    if not calls:
        details["reason"] = "no_call"
        return 0.0, details
    frontier = [int(i) for i in state.get("frontier") or []]
    if not frontier:
        details["reason"] = "empty_frontier"
        return 0.0, details
    refs = _norm_refs(state.get("completed"))
    used: set[int] = set()
    scores = []
    for c in calls:
        a = c.get("arguments")
        if c.get("name") != "ask_agent" or not isinstance(a, dict):
            scores.append(0.0)
            details["matched"].append(None)
            continue
        node, f = match_node(episode, a.get("agent"), a.get("skill"), a.get("input"), used, refs,
                             candidates=frontier)
        if node is None:
            scores.append(0.0)
            details["matched"].append(None)
            continue
        used.add(node)
        scores.append(0.3 + 0.7 * f)
        details["matched"].append(node)
    details["scores"] = scores
    details["covered"] = len(used)
    reward = (sum(scores) / len(scores)) * (0.7 + 0.3 * len(used) / len(frontier))
    details["reason"] = "scored"
    return float(reward), details


# ---------------------------------------------------------------------------------------------------------------
# Stability report (SPEC 4)
# ---------------------------------------------------------------------------------------------------------------
_MEAN_KEYS = ("node_precision", "node_recall", "node_f1", "edge_acc", "arg_score")


def _summarize(runs: list[dict]) -> dict:
    by_ep: dict[str, list[dict]] = {}
    for r in runs:
        by_ep.setdefault(r["episode_id"], []).append(r)
    per_ep = [[bool(x["metrics"]["success"]) for x in v] for v in by_ep.values()]
    k = max(len(v) for v in per_ep)
    run_rates = [statistics.mean(v[i] for v in per_ep if len(v) > i) for i in range(k)]
    turns = sum(r["metrics"].get("turns", r.get("turns", 0)) for r in runs)
    fails = Counter(f for r in runs for f in r.get("failures", []))
    out = {
        "episodes": len(by_ep), "runs": len(runs), "k": k,
        "success": statistics.mean(x for v in per_ep for x in v),
        "pass^k": statistics.mean(all(v) for v in per_ep),
        "pass@k": statistics.mean(any(v) for v in per_ep),
        **{key: statistics.mean(r["metrics"][key] for r in runs) for key in _MEAN_KEYS},
        "format_error_rate": statistics.mean(r["metrics"]["format_errors"] > 0 for r in runs),
        "format_errors_per_turn": (sum(r["metrics"]["format_errors"] for r in runs) / turns) if turns else 0.0,
        # std over the k runs of the success rate, and mean over episodes of the std of its own k successes
        "success_std_runs": statistics.pstdev(run_rates) if k > 1 else 0.0,
        "success_std_episode": statistics.mean(statistics.pstdev(v) if len(v) > 1 else 0.0 for v in per_ep),
        "failures": {f: n / len(runs) for f, n in sorted(fails.items(), key=lambda kv: FAILURE_REASONS.index(kv[0]))},
    }
    return out


def aggregate_runs(runs: list[dict]) -> dict:
    """Stability report over EpisodeRunner.run results of one model and one setting (e.g. the k = 3 runs at
    temperature 0.7; report the temperature-0 run as a separate call). Runs of one episode are taken in list
    order. Returns {"all": {...}, "by_domain": {domain: {...}}, "by_type": {single|chain|dag: {...}}} with mean
    success, pass^k, pass@k, mean node/edge/arg scores, format-error rate, success std and failure-reason rates."""
    if not runs:
        return {"all": {}, "by_domain": {}, "by_type": {}}
    group = lambda key: {g: _summarize([r for r in runs if r.get(key) == g])  # noqa: E731
                         for g in sorted({r.get(key) for r in runs}, key=str)}
    return {"all": _summarize(runs), "by_domain": group("domain"), "by_type": group("type")}


__all__ = [
    "SYSTEM_PROMPT", "TOOLS", "TOOL_NAMES", "FAILURE_REASONS", "GOLD_REPLY", "build_messages", "to_template_messages",
    "load_cards", "MockA2A", "parse_qwen_tool_calls", "parse_openai_message", "EpisodeRunner", "value_sim", "arg_f1",
    "normalize_text", "normalize_tokens", "match_node", "predecessors", "episode_metrics", "step_reward",
    "gold_trajectory", "oracle_policy", "default_max_turns", "graph_type", "stable_hex", "output_kind",
    "aggregate_runs",
]
