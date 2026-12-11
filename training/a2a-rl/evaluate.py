#!/usr/bin/env python3
"""Evaluate one model on A2A-TaskBench episodes through the OpenAI chat API (SPEC 4, 6).

    python evaluate.py --model anthropic/claude-haiku-5.5 --base-url https://openrouter.ai/api/v1 \
        --episodes data/eval.jsonl --k 3 --temperature 0.7 --greedy-run --concurrency 16 \
        --tag haiku-5.5 --out-dir ~/.ambient-a2a/a2a-rl/results

Every model gets the same conversation (a2a_env.build_messages), the same two tools (a2a_env.TOOLS,
tool_choice auto), one chat completion per turn, and the same mock agents and scoring (a2a_env.EpisodeRunner).
Per episode: k runs at --temperature (run seeds 1..k) and, with --greedy-run, one run at temperature 0
(run seed 0). One JSONL line per run in <out-dir>/<tag>.jsonl (metrics, failure reasons, a compact trajectory,
tokens, latency); a rerun skips the runs already finished with the same episode, prompt and model, so an
interrupted evaluation resumes and an audited episode file only reruns the episodes that changed.

Backends (--backend auto picks from --base-url):
- openrouter: reasoning off for Qwen models (extra_body reasoning.enabled=false; --reasoning auto), provider
  preferences for Qwen default to bf16 endpoints that support every sent parameter (--provider-json to change).
  OpenRouter drops parameters an endpoint does not support (Claude Haiku 5.5 endpoints list no `temperature`):
  each record says whether the temperature was applied.
- vllm: extra_body chat_template_kwargs.enable_thinking=false (non-thinking Qwen3.5) and a per-request seed.
- openai: plain chat completions.
Reasoning tokens or reasoning text that come back while reasoning is off are counted per run (reasoning_leaks).

API failures are retried with backoff (429, 408/409, 5xx, timeouts, connection errors, empty choices); a run
whose API calls keep failing is written with `infra_error` and is not a model failure (report.py lists it
apart). Authentication, credit and unknown-model errors stop the whole evaluation. The API key is read from
the environment (--api-key-env) or the repo root .env; it is never printed or written.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import traceback
from collections import Counter
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import a2a_env as E  # noqa: E402

REPO_ENV = os.path.normpath(os.path.join(_HERE, "..", "..", ".env"))
DEFAULT_OUT = os.path.expanduser("~/.ambient-a2a/a2a-rl/results")
RECORD_VERSION = 1


# ---------------------------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------------------------
def read_key(env_name: str, env_file: str = REPO_ENV) -> str | None:
    """The API key from the environment, else from the repo root .env (NAME=value, optional quotes/export)."""
    v = os.environ.get(env_name)
    if v:
        return v.strip()
    if not os.path.exists(env_file):
        return None
    with open(env_file, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if not line.startswith(env_name + "="):
                continue
            val = line.split("=", 1)[1].strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            return val or None
    return None


def _sha(obj: Any, n: int = 12) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:n]


def episode_hash(ep: dict) -> str:
    """Changes when what the model sees or what is scored changes (request, gold nodes, edges)."""
    return _sha({"domain": ep.get("domain"), "request": ep.get("request"), "nodes": ep.get("nodes"),
                 "edges": ep.get("edges")})


_PROMPT_HASH: dict[str, str] = {}


def prompt_hash(domain: str) -> str:
    """Changes when the system prompt, the tools or the domain's Agent Cards change."""
    if domain not in _PROMPT_HASH:
        _PROMPT_HASH[domain] = _sha({"system": E.SYSTEM_PROMPT, "tools": E.TOOLS, "cards": E.load_cards(domain)})
    return _PROMPT_HASH[domain]


def safe_tag(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model).strip("_") or "model"


def base_url_label(url: str) -> str:
    """scheme://host[:port]/path without credentials or query (for the records)."""
    p = urlparse(url)
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    return f"{p.scheme}://{host}{p.path}".rstrip("/")


def detect_backend(base_url: str) -> str:
    host = (urlparse(base_url).hostname or "").lower()
    if host.endswith("openrouter.ai"):
        return "openrouter"
    if host.endswith("api.openai.com"):
        return "openai"
    return "vllm"


def is_qwen(model: str) -> bool:
    return "qwen" in model.lower()


def n_nodes_bucket(n: int) -> str:
    return str(n) if n < 6 else "6+"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_episodes(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def select_episodes(episodes: list[dict], limit: int | None = None, stratify: bool = False,
                    ids: list[str] | None = None) -> list[dict]:
    """--ids keeps those episodes (file order); --limit N takes the first N, or with --stratify N picked
    round-robin over (domain, graph type) groups in file order (deterministic)."""
    if ids:
        want = set(ids)
        episodes = [e for e in episodes if e["id"] in want]
        missing = want - {e["id"] for e in episodes}
        if missing:
            raise SystemExit(f"--ids not in the episode file: {sorted(missing)}")
    if not limit or limit >= len(episodes):
        return list(episodes)
    if not stratify:
        return episodes[:limit]
    groups: dict[tuple, list[dict]] = {}
    for e in episodes:
        groups.setdefault((e.get("domain"), E.graph_type(e)), []).append(e)
    order = sorted(groups, key=str)
    picked: list[dict] = []
    i = 0
    while len(picked) < limit:
        added = False
        for g in order:
            if i < len(groups[g]) and len(picked) < limit:
                picked.append(groups[g][i])
                added = True
        if not added:
            break
        i += 1
    rank = {e["id"]: n for n, e in enumerate(episodes)}
    return sorted(picked, key=lambda e: rank[e["id"]])


# ---------------------------------------------------------------------------------------------------------------
# API errors
# ---------------------------------------------------------------------------------------------------------------
class InfraError(Exception):
    """An API call that kept failing: the run is an infrastructure error, not a model failure."""

    def __init__(self, kind: str, message: str, status: int | None = None, attempts: int = 0):
        super().__init__(f"{kind}: {message}")
        self.kind, self.message, self.status, self.attempts = kind, message, status, attempts

    def as_dict(self) -> dict:
        return {"kind": self.kind, "status": self.status, "attempts": self.attempts, "message": self.message[:500]}


class FatalAPIError(InfraError):
    """Authentication, credits, unknown model: every further call would fail the same way."""


class _Retryable(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.kind, self.message, self.status, self.retry_after = kind, message, status, retry_after


_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{6})[A-Za-z0-9_-]+")


def _scrub(text: str, key: str | None) -> str:
    text = str(text)
    if key:
        text = text.replace(key, "<key>")
    return _SECRET_RE.sub(r"\1...", text)


def _retry_after(exc: Any) -> float | None:
    resp = getattr(exc, "response", None)
    try:
        v = resp.headers.get("retry-after") if resp is not None else None
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------------------------------------------
class Evaluator:
    """Runs episodes of one model; `client` is an openai.OpenAI (or anything with .chat.completions.create)."""

    def __init__(self, client: Any, model: str, backend: str, *, tag: str, base_url: str = "",
                 temperature: float = 0.7, max_tokens: int = 4096, reasoning: str = "auto",
                 provider: dict | None = None, max_attempts: int = 6, backoff_base: float = 2.0,
                 backoff_cap: float = 60.0, temperature_applied: bool | None = None, api_key: str | None = None,
                 sleep=time.sleep):
        self.client, self.model, self.backend, self.tag = client, model, backend, tag
        self.base_url = base_url
        self.temperature, self.max_tokens = temperature, max_tokens
        self.reasoning_off = reasoning == "off" or (reasoning == "auto" and (
            backend == "vllm" or (backend == "openrouter" and is_qwen(model))))
        self.reasoning = "off" if self.reasoning_off else "default"
        self.provider = provider
        self.max_attempts, self.backoff_base, self.backoff_cap = max_attempts, backoff_base, backoff_cap
        self.temperature_applied = temperature_applied
        self.runner = E.EpisodeRunner()
        self.abort = threading.Event()
        self.fatal: FatalAPIError | None = None
        self._key = api_key
        self._sleep = sleep
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    # ----------------------------------------------------------------------------------------------- one call
    def _warn_once(self, key: str, msg: str) -> None:
        with self._lock:
            if key in self._warned:
                return
            self._warned.add(key)
        print(f"WARNING: {msg}", file=sys.stderr, flush=True)

    def request_kwargs(self, messages: list[dict], temperature: float, seed_key: str) -> dict:
        kw: dict[str, Any] = {"model": self.model, "messages": messages, "tools": E.TOOLS, "tool_choice": "auto",
                              "temperature": temperature, "max_tokens": self.max_tokens}
        extra: dict[str, Any] = {}
        if self.backend == "openrouter":
            if self.reasoning_off:
                extra["reasoning"] = {"enabled": False}
            if self.provider:
                extra["provider"] = self.provider
            extra["usage"] = {"include": True}
        elif self.backend == "vllm":
            if self.reasoning_off:
                extra["chat_template_kwargs"] = {"enable_thinking": False}
            kw["seed"] = int(hashlib.sha1(seed_key.encode()).hexdigest()[:8], 16) & 0x7FFFFFFF
        if extra:
            kw["extra_body"] = extra
        return kw

    def call(self, kwargs: dict) -> tuple[Any, int, float]:
        """One chat completion with retries -> (response, attempts, seconds of the successful attempt)."""
        import openai  # noqa: PLC0415

        last: _Retryable | None = None
        for attempt in range(1, self.max_attempts + 1):
            if self.abort.is_set():
                raise InfraError("aborted", "evaluation aborted", attempts=attempt - 1)
            t0 = time.monotonic()
            try:
                resp = self.client.chat.completions.create(**kwargs)
                choices = getattr(resp, "choices", None)
                if not choices:
                    extra = getattr(resp, "model_extra", None) or {}
                    raise _Retryable("empty_choices", _scrub(json.dumps(extra.get("error") or extra, default=str)[:300],
                                                             self._key))
                ch = choices[0]
                if getattr(ch, "finish_reason", None) == "error" or getattr(ch, "message", None) is None:
                    cx = getattr(ch, "model_extra", None) or {}
                    raise _Retryable("choice_error", _scrub(json.dumps(cx.get("error") or cx, default=str)[:300],
                                                            self._key))
                return resp, attempt, time.monotonic() - t0
            except _Retryable as ex:
                last = ex
            except (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError) as ex:
                self._fatal(FatalAPIError(type(ex).__name__, _scrub(ex, self._key),
                                          getattr(ex, "status_code", None), attempt))
            except openai.APIStatusError as ex:
                status = getattr(ex, "status_code", None)
                msg = _scrub(ex, self._key)
                if status == 402:
                    self._fatal(FatalAPIError("payment_required", msg, status, attempt))
                if status in (400, 413, 422) and attempt >= 2:  # a bad request stays bad: give up early
                    raise InfraError("bad_request", msg, status, attempt) from None
                last = _Retryable(f"http_{status}", msg, status, _retry_after(ex))
            except (openai.APITimeoutError, openai.APIConnectionError) as ex:
                last = _Retryable(type(ex).__name__, _scrub(ex, self._key))
            except openai.APIResponseValidationError as ex:
                last = _Retryable("response_validation", _scrub(ex, self._key))
            if attempt < self.max_attempts:
                delay = min(self.backoff_cap, self.backoff_base * 2 ** (attempt - 1)) * (0.5 + random.random())
                if last is not None and last.retry_after:
                    delay = max(delay, min(self.backoff_cap, last.retry_after))
                self._sleep(delay)
        assert last is not None
        raise InfraError(last.kind, last.message, last.status, self.max_attempts)

    def _fatal(self, err: FatalAPIError) -> None:
        with self._lock:
            if self.fatal is None:
                self.fatal = err
        self.abort.set()
        raise err

    # ----------------------------------------------------------------------------------------------- one run
    def _policy(self, episode: dict, run_seed: int, temperature: float, meta: list[dict]):
        def policy(messages: list[dict]) -> dict:
            turn = len(meta) + 1
            kw = self.request_kwargs(messages, temperature, f"{episode['id']}|{run_seed}|{turn}")
            resp, attempts, secs = self.call(kw)
            msg = resp.choices[0].message
            d = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
            usage = getattr(resp, "usage", None)
            u = usage.model_dump() if hasattr(usage, "model_dump") else (usage or {})
            ctd = u.get("completion_tokens_details") or {}
            ptd = u.get("prompt_tokens_details") or {}
            reasoning_text = d.get("reasoning") or d.get("reasoning_content") or ""
            if not isinstance(reasoning_text, str):
                reasoning_text = json.dumps(reasoning_text, default=str)
            content = d.get("content")
            think = ""
            if isinstance(content, str):
                think = "".join(re.findall(r"<think>(.*?)(?:</think>|\Z)", content, re.S)).strip()
            rt = int(ctd.get("reasoning_tokens") or 0)
            leak = self.reasoning_off and (rt > 0 or bool(reasoning_text.strip()) or bool(think))
            if leak:
                self._warn_once("reasoning", f"{self.model}: reasoning came back although reasoning is off "
                                             f"(reasoning_tokens={rt}, reasoning text {len(reasoning_text)} chars, "
                                             f"<think> {len(think)} chars); counted in reasoning_leaks")
            extra = getattr(resp, "model_extra", None) or {}
            meta.append({
                "latency": round(secs, 3), "attempts": attempts,
                "finish_reason": getattr(resp.choices[0], "finish_reason", None),
                "prompt_tokens": int(u.get("prompt_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or 0),
                "reasoning_tokens": rt, "cached_tokens": int(ptd.get("cached_tokens") or 0),
                "cost": u.get("cost"), "provider": extra.get("provider"),
                "response_model": getattr(resp, "model", None),
                "reasoning_chars": len(reasoning_text) + len(think), "reasoning_leak": bool(leak),
            })
            return {"role": "assistant", "content": content, "tool_calls": d.get("tool_calls")}

        return policy

    def base_record(self, episode: dict, run_seed: int, temperature: float) -> dict:
        return {
            "v": RECORD_VERSION, "tag": self.tag, "model": self.model, "backend": self.backend,
            "base_url": base_url_label(self.base_url), "episode_id": episode["id"], "domain": episode.get("domain"),
            "type": E.graph_type(episode), "n_nodes": len(episode["nodes"]), "n_edges": len(episode.get("edges") or []),
            "episode_hash": episode_hash(episode), "prompt_hash": prompt_hash(episode["domain"]),
            "run_seed": run_seed, "temperature": temperature, "mode": "greedy" if run_seed == 0 else "sample",
            "temperature_applied": self.temperature_applied, "reasoning": self.reasoning,
            "max_tokens": self.max_tokens, "provider_prefs": self.provider,
        }

    def run_one(self, episode: dict, run_seed: int, temperature: float) -> dict:
        rec = self.base_record(episode, run_seed, temperature)
        rec["started_at"] = now_iso()
        meta: list[dict] = []
        t0 = time.monotonic()
        try:
            res = self.runner.run(episode, self._policy(episode, run_seed, temperature, meta), run_seed=run_seed)
        except InfraError as ex:
            rec.update(infra_error=ex.as_dict(), turns_done=len(meta), wall=round(time.monotonic() - t0, 3),
                       usage=_sum_usage(meta))
            return rec
        except Exception as ex:  # noqa: BLE001 - a bug in the harness, never a model failure
            rec.update(infra_error={"kind": "harness_error", "status": None, "attempts": 0,
                                    "message": _scrub(f"{type(ex).__name__}: {ex}\n{traceback.format_exc()[-1500:]}",
                                                      self._key)},
                       turns_done=len(meta), wall=round(time.monotonic() - t0, 3), usage=_sum_usage(meta))
            return rec
        rec.update(compact_result(res, meta))
        rec["wall"] = round(time.monotonic() - t0, 3)
        rec["infra_error"] = None
        return rec


# ---------------------------------------------------------------------------------------------------------------
# Compact records
# ---------------------------------------------------------------------------------------------------------------
def _sum_usage(meta: list[dict]) -> dict:
    out = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "cached_tokens": 0, "cost": None,
           "api_seconds": 0.0, "attempts": 0, "retries": 0, "calls": len(meta)}
    costs = [m["cost"] for m in meta if isinstance(m.get("cost"), (int, float))]
    for m in meta:
        for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens"):
            out[k] += m.get(k) or 0
        out["api_seconds"] += m.get("latency") or 0.0
        out["attempts"] += m.get("attempts") or 0
        out["retries"] += max(0, (m.get("attempts") or 1) - 1)
    out["api_seconds"] = round(out["api_seconds"], 3)
    if costs:
        out["cost"] = round(sum(costs), 8)
    return out


def _compact_tool_result(content: str) -> dict:
    try:
        d = json.loads(content)
    except (TypeError, ValueError):
        return {"raw": str(content)[:200]}
    if not isinstance(d, dict):
        return {"raw": str(content)[:200]}
    if "agents" in d:
        return {"cards": len(d["agents"])}
    if "error" in d:
        return {"error": (d["error"] or {}).get("code")}
    task = d.get("task") or {}
    st = (task.get("status") or {})
    out = {"state": str(st.get("state", "")).replace("TASK_STATE_", "")}
    if st.get("message"):
        out["error"] = st["message"]
    arts = task.get("artifacts") or []
    if arts:
        out["ref"] = arts[0].get("ref")
    return out


def compact_turns(messages: list[dict], meta: list[dict]) -> list[dict]:
    """The model's turns after the cards call: text, tool calls (parsed arguments), compact tool results and
    per-turn API metadata (latency, tokens, finish reason)."""
    out = []
    i, t = 4, 0
    while i < len(messages):
        m = messages[i]
        if m.get("role") != "assistant":
            i += 1
            continue
        t += 1
        calls = []
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            a = fn.get("arguments")
            try:
                a = json.loads(a) if isinstance(a, str) and a.strip() else (a or {})
            except ValueError:
                pass
            calls.append({"id": tc.get("id"), "name": fn.get("name"), "arguments": a})
        j = i + 1
        results = {}
        while j < len(messages) and messages[j].get("role") == "tool":
            results[messages[j].get("tool_call_id")] = _compact_tool_result(messages[j].get("content"))
            j += 1
        for c in calls:
            c["result"] = results.get(c["id"])
        entry: dict[str, Any] = {"turn": t, "content": m.get("content") or "", "calls": calls}
        if t - 1 < len(meta):
            mt = meta[t - 1]
            entry.update({k: mt.get(k) for k in ("finish_reason", "latency", "attempts", "prompt_tokens",
                                                 "completion_tokens", "reasoning_tokens", "provider")})
        out.append(entry)
        i = j
    return out


def compact_result(res: dict, meta: list[dict]) -> dict:
    calls = [{k: c.get(k) for k in ("turn", "index", "agent", "skill", "status", "error", "node", "arg_f1")}
             for c in res["calls"]]
    providers = sorted({str(m["provider"]) for m in meta if m.get("provider")})
    resp_models = sorted({str(m["response_model"]) for m in meta if m.get("response_model")})
    return {
        "success": bool(res["metrics"]["success"]), "metrics": res["metrics"], "failures": res["failures"],
        "end_reason": res["end_reason"], "turns": res["turns"], "max_turns": res["max_turns"],
        "format_error_turns": res["format_error_turns"], "final_reply": res["final_reply"],
        "trajectory": compact_turns(res["messages"], meta), "calls": calls, "other_calls": res["other_calls"],
        "nodes": [{k: n.get(k) for k in ("index", "agent", "skill", "matched", "turn", "arg_f1", "fields")}
                  for n in res["nodes"]],
        "edges": res["edges"], "usage": _sum_usage(meta),
        "finish_reasons": dict(Counter(str(m.get("finish_reason")) for m in meta)),
        "truncated_turns": sum(1 for m in meta if m.get("finish_reason") == "length"),
        "reasoning_leaks": sum(1 for m in meta if m.get("reasoning_leak")),
        "providers": providers, "response_models": resp_models,
    }


# ---------------------------------------------------------------------------------------------------------------
# Results file (append-only JSONL, resumable)
# ---------------------------------------------------------------------------------------------------------------
def run_key(rec: dict) -> tuple:
    return (rec["episode_id"], int(rec["run_seed"]), float(rec["temperature"]))


def load_done(path: str, model: str, episodes: list[dict]) -> tuple[dict, int]:
    """Finished runs in an existing results file that are still valid for these episodes and this model:
    {run key: record}, and the number of lines that are stale (episode or prompt changed) or infra errors."""
    if not os.path.exists(path):
        return {}, 0
    cur = {e["id"]: episode_hash(e) for e in episodes}
    done: dict[tuple, dict] = {}
    skipped = 0
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                print(f"WARNING: {path}:{n} is not JSON (ignored)", file=sys.stderr)
                continue
            if r.get("model") != model:
                raise SystemExit(f"{path} holds runs of {r.get('model')!r}, not {model!r}: use another --tag")
            if r.get("infra_error") or r.get("episode_id") not in cur:
                skipped += 1
                continue
            if r.get("episode_hash") != cur[r["episode_id"]] or r.get("prompt_hash") != prompt_hash(r["domain"]):
                skipped += 1
                continue
            done[run_key(r)] = r
    return done, skipped


def openrouter_temperature_supported(model: str, timeout: float = 20.0) -> bool | None:
    """True/False when OpenRouter's endpoint list says whether any endpoint of the model takes `temperature`."""
    try:
        import httpx  # noqa: PLC0415

        r = httpx.get(f"https://openrouter.ai/api/v1/models/{model}/endpoints", timeout=timeout)
        r.raise_for_status()
        eps = (r.json().get("data") or {}).get("endpoints") or []
        if not eps:
            return None
        return any("temperature" in (e.get("supported_parameters") or []) for e in eps)
    except Exception:  # noqa: BLE001 - only informative
        return None


# ---------------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--api-key-env", default="OPENROUTER_API_KEY",
                    help="env var with the API key (falls back to the repo root .env); vLLM accepts any key")
    ap.add_argument("--episodes", required=True, help="episode JSONL (SPEC 2)")
    ap.add_argument("--k", type=int, default=3, help="runs per episode at --temperature (run seeds 1..k)")
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--greedy-run", action="store_true", help="also one run at temperature 0 (run seed 0)")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--limit", type=int, default=None, help="use only N episodes")
    ap.add_argument("--stratify", action="store_true", help="with --limit: round-robin over domain x graph type")
    ap.add_argument("--ids", default=None, help="comma-separated episode ids to run")
    ap.add_argument("--tag", default=None, help="results name (default: the model id)")
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--backend", choices=["auto", "openrouter", "vllm", "openai"], default="auto")
    ap.add_argument("--reasoning", choices=["auto", "off", "default"], default="auto",
                    help="auto: off for Qwen on OpenRouter and for vLLM, provider default otherwise")
    ap.add_argument("--provider-json", default=None,
                    help="OpenRouter provider preferences (JSON); default for Qwen: bf16 endpoints that support "
                         "every sent parameter; '{}' for OpenRouter's default routing")
    ap.add_argument("--max-tokens", type=int, default=4096, help="max completion tokens per turn")
    ap.add_argument("--timeout", type=float, default=180.0, help="seconds per API request")
    ap.add_argument("--max-attempts", type=int, default=6, help="attempts per API call before an infra error")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the first request, call nothing")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    backend = detect_backend(a.base_url) if a.backend == "auto" else a.backend
    tag = a.tag or safe_tag(a.model)
    os.makedirs(a.out_dir, exist_ok=True)
    out = os.path.join(a.out_dir, f"{tag}.jsonl")

    episodes = select_episodes(load_episodes(a.episodes), a.limit, a.stratify,
                               [x.strip() for x in a.ids.split(",")] if a.ids else None)
    for d in sorted({e["domain"] for e in episodes}):
        prompt_hash(d)  # loads the catalog once, before the threads start
    jobs = [(ep, s, a.temperature) for ep in episodes for s in range(1, a.k + 1)]
    if a.greedy_run:
        jobs = [(ep, 0, 0.0) for ep in episodes] + jobs
    done, skipped = load_done(out, a.model, episodes)
    todo = [j for j in jobs if (j[0]["id"], j[1], float(j[2])) not in done]

    if a.provider_json is not None:
        provider = json.loads(a.provider_json) or None
    elif backend == "openrouter" and is_qwen(a.model):
        provider = {"quantizations": ["bf16"], "require_parameters": True}
    else:
        provider = None
    temp_applied = None
    if backend == "openrouter":
        temp_applied = openrouter_temperature_supported(a.model)
        if temp_applied is False:
            print(f"WARNING: no OpenRouter endpoint of {a.model} lists `temperature`: it is dropped, every run "
                  f"samples at the provider default (records say temperature_applied=false)", file=sys.stderr)
    elif backend == "vllm":
        temp_applied = True

    print(f"[{tag}] model={a.model} backend={backend} episodes={len(episodes)} runs={len(jobs)} "
          f"(done {len(jobs) - len(todo)}, to run {len(todo)}; {skipped} stale/infra lines ignored) -> {out}",
          flush=True)

    key = read_key(a.api_key_env)
    if not key:
        if backend == "vllm":
            key = "EMPTY"
        elif not a.dry_run:
            print(f"ERROR: {a.api_key_env} is not set and not in {REPO_ENV}", file=sys.stderr)
            return 2

    if a.dry_run:
        ev = Evaluator(None, a.model, backend, tag=tag, base_url=a.base_url, temperature=a.temperature,
                       max_tokens=a.max_tokens, reasoning=a.reasoning, provider=provider,
                       temperature_applied=temp_applied)
        if todo:
            ep, s, t = todo[0]
            kw = ev.request_kwargs(E.build_messages(ep), t, f"{ep['id']}|{s}|1")
            kw["messages"] = f"<{len(kw['messages'])} messages>"
            kw["tools"] = [x["function"]["name"] for x in kw["tools"]]
            print(json.dumps(kw, ensure_ascii=False, indent=1))
        groups = Counter((e["domain"], E.graph_type(e)) for e in episodes)
        print(json.dumps({f"{d}/{g}": n for (d, g), n in sorted(groups.items(), key=str)}, indent=1))
        return 0

    import openai  # noqa: PLC0415

    client = openai.OpenAI(base_url=a.base_url, api_key=key, timeout=a.timeout, max_retries=0)
    ev = Evaluator(client, a.model, backend, tag=tag, base_url=a.base_url, temperature=a.temperature,
                   max_tokens=a.max_tokens, reasoning=a.reasoning, provider=provider, max_attempts=a.max_attempts,
                   temperature_applied=temp_applied, api_key=key)
    del key

    t0 = time.monotonic()
    n_ok = n_succ = n_infra = 0
    with open(out, "a", encoding="utf-8") as fh, cf.ThreadPoolExecutor(max(1, a.concurrency)) as pool:
        futs = {pool.submit(lambda j: None if ev.abort.is_set() else ev.run_one(*j), j): j for j in todo}
        try:
            for i, fut in enumerate(cf.as_completed(futs), 1):
                rec = fut.result()
                if rec is None:
                    continue
                if rec.get("infra_error") and rec["infra_error"].get("kind") == "aborted":
                    continue  # not written: the run never really started; a rerun picks it up
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                if rec.get("infra_error"):
                    n_infra += 1
                    print(f"  infra error {rec['episode_id']} seed {rec['run_seed']}: {rec['infra_error']['kind']} "
                          f"{(rec['infra_error'].get('message') or '')[:160]}", file=sys.stderr, flush=True)
                else:
                    n_ok += 1
                    n_succ += bool(rec["success"])
                if i % 20 == 0 or i == len(todo):
                    print(f"[{tag}] {i}/{len(todo)} runs, success {n_succ}/{n_ok}, infra errors {n_infra}, "
                          f"{time.monotonic() - t0:.0f}s", flush=True)
        except KeyboardInterrupt:
            ev.abort.set()
            for f in futs:
                f.cancel()
            print("interrupted: finished runs are saved; rerun the same command to resume", file=sys.stderr)
            return 130
    if ev.fatal is not None:
        print(f"ERROR: stopped on a fatal API error: {ev.fatal.kind} (HTTP {ev.fatal.status}): "
              f"{ev.fatal.message[:300]}", file=sys.stderr)
        return 3

    try:
        import report  # noqa: PLC0415

        rep = report.build_report([out], episodes_file=a.episodes)
        print(report.render_markdown(rep, brief=True))
    except Exception as ex:  # noqa: BLE001 - the results are saved either way
        print(f"(summary failed: {type(ex).__name__}: {ex}; run report.py {out})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
