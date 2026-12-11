"""Tests for evaluate.py and report.py with a fake OpenAI client (no network).

    ~/.ambient-a2a/venvs/a2arl/bin/python -m pytest training/a2a-rl/tests/test_evaluate.py -q
"""
from __future__ import annotations

import json
import os
import sys

import httpx
import openai
import pytest
from openai.types.chat import ChatCompletion

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import a2a_env as E  # noqa: E402
import evaluate as V  # noqa: E402
import report as R  # noqa: E402

DL = {"id": "dl-t1", "domain": "dailylifeapis", "type": "chain", "request": "Check the weather in Paris, then text Bob.",
      "nodes": [{"agent": "weather", "skill": "get_weather", "input": {"location": "Paris", "date": "today"}},
                {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "123", "content": "weather"}}],
      "edges": [[0, 1]]}
HF = {"id": "hf-t1", "domain": "huggingface", "type": "chain", "request": "Caption example.jpg and translate it.",
      "nodes": [{"agent": "vision", "skill": "image-to-text", "input": {"image": "example.jpg"}},
                {"agent": "text_generation", "skill": "translation", "input": {"text": "<node-0>"}}],
      "edges": [[0, 1]]}
ONE = {"id": "dl-t2", "domain": "dailylifeapis", "type": "single", "request": "Play Hey Jude.",
       "nodes": [{"agent": "media", "skill": "play_music_by_title", "input": {"title": "Hey Jude"}}], "edges": []}


def _completion(message: dict, finish: str = "stop", usage: dict | None = None, **extra) -> ChatCompletion:
    msg = {"role": "assistant", "content": message.get("content"), "tool_calls": message.get("tool_calls")}
    body = {"id": "x", "object": "chat.completion", "created": 0, "model": "fake/model",
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}, **extra}
    return ChatCompletion.model_validate(body)


def _err(cls, status: int):
    resp = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid/v1/chat/completions"))
    return cls(f"HTTP {status}", response=resp, body=None)


class FakeClient:
    """chat.completions.create replays the oracle of the episode in the request (identified by its user text);
    `script` can inject exceptions or replies per call number."""

    def __init__(self, episodes, script=None, bad_ids=()):
        self.by_request = {e["request"]: e for e in episodes}
        self.script = script or {}
        self.bad_ids = set(bad_ids)
        self.n = 0
        self.kwargs = []
        self.chat = self
        self.completions = self

    def create(self, **kw):
        self.n += 1
        self.kwargs.append(kw)
        s = self.script.get(self.n)
        if isinstance(s, Exception):
            raise s
        if s is not None:
            return s
        ep = self.by_request[kw["messages"][1]["content"]]
        if ep["id"] in self.bad_ids:
            return _completion({"content": "I cannot help."})
        msgs = kw["messages"]
        # the run seed is not in the request: recover it from the refs the mock returned so far (refs differ by seed)
        for seed in range(0, 8):
            pol = E.oracle_policy(ep, seed)
            out = pol(msgs)
            if _consistent(ep, seed, msgs):
                return _completion(out, "tool_calls" if out.get("tool_calls") else "stop")
        raise AssertionError("no consistent seed")


def _consistent(ep, seed, msgs) -> bool:
    turns = E.gold_trajectory(ep, seed)
    seen = [m for m in msgs[4:] if m["role"] == "tool"]
    gold = [m for t in turns for m in t["messages"] if m["role"] == "tool"]
    return all(a["content"] == b["content"] for a, b in zip(seen, gold))


def _ev(client, **kw):
    kw.setdefault("tag", "t")
    return V.Evaluator(client, "fake/model", kw.pop("backend", "openrouter"), sleep=lambda s: None, **kw)


def test_oracle_runs_succeed_and_record_is_compact():
    ev = _ev(FakeClient([DL, HF, ONE]))
    for ep in (DL, HF, ONE):
        for seed, temp in ((0, 0.0), (1, 0.7), (2, 0.7)):
            r = ev.run_one(ep, seed, temp)
            assert r["infra_error"] is None and r["success"], (ep["id"], seed, r.get("failures"))
            assert r["mode"] == ("greedy" if seed == 0 else "sample") and r["temperature"] == temp
            assert r["usage"]["prompt_tokens"] == 100 * r["turns"] and r["usage"]["calls"] == r["turns"]
            assert r["trajectory"][-1]["content"] == E.GOLD_REPLY and "messages" not in r
            json.dumps(r)
    hf = ev.run_one(HF, 1, 0.7)
    t2 = hf["trajectory"][1]["calls"][0]
    assert t2["arguments"]["input"]["text"] == hf["trajectory"][0]["calls"][0]["result"]["ref"]


def test_request_options_by_backend():
    ev = _ev(None, reasoning="auto", provider={"quantizations": ["bf16"]})
    kw = ev.request_kwargs([], 0.7, "a|1|1")
    assert kw["tools"] == E.TOOLS and kw["tool_choice"] == "auto" and "extra_body" in kw
    assert "reasoning" not in kw["extra_body"]  # fake/model is not Qwen: provider default
    q = V.Evaluator(None, "qwen/qwen3.5-9b", "openrouter", tag="q")
    assert q.request_kwargs([], 0.7, "a")["extra_body"]["reasoning"] == {"enabled": False}
    v = V.Evaluator(None, "a2a-lora", "vllm", tag="v")
    kv = v.request_kwargs([], 0.0, "a|0|1")
    assert kv["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}} and isinstance(kv["seed"], int)
    assert V.detect_backend("https://openrouter.ai/api/v1") == "openrouter"
    assert V.detect_backend("http://127.0.0.1:8000/v1") == "vllm"


def test_retries_then_success():
    script = {1: _err(openai.RateLimitError, 429), 2: _err(openai.InternalServerError, 503),
              3: openai.APITimeoutError(request=httpx.Request("POST", "https://example.invalid"))}
    ev = _ev(FakeClient([ONE], script))
    r = ev.run_one(ONE, 1, 0.7)
    assert r["success"] and r["trajectory"][0]["attempts"] == 4 and r["usage"]["retries"] == 3


def test_empty_choices_is_retried():
    empty = ChatCompletion.model_construct(id="x", choices=[], model="m", object="chat.completion", created=0)
    ev = _ev(FakeClient([ONE], {1: empty}))
    r = ev.run_one(ONE, 1, 0.7)
    assert r["success"] and r["trajectory"][0]["attempts"] == 2


def test_persistent_failure_is_infra_error_not_model_failure():
    script = {i: _err(openai.InternalServerError, 502) for i in range(1, 20)}
    ev = _ev(FakeClient([ONE], script), max_attempts=3)
    r = ev.run_one(ONE, 1, 0.7)
    assert r["infra_error"]["kind"] == "http_502" and r["infra_error"]["attempts"] == 3
    assert "success" not in r and "metrics" not in r


def test_auth_error_aborts():
    ev = _ev(FakeClient([ONE], {1: _err(openai.AuthenticationError, 401)}))
    r = ev.run_one(ONE, 1, 0.7)
    assert r["infra_error"]["kind"] == "AuthenticationError" and ev.abort.is_set() and ev.fatal is not None
    r2 = ev.run_one(ONE, 2, 0.7)
    assert r2["infra_error"]["kind"] == "aborted"


def test_reasoning_leak_counted():
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
             "completion_tokens_details": {"reasoning_tokens": 7}}
    reply = _completion({"content": "Done."}, usage=usage)
    ev = V.Evaluator(FakeClient([ONE], {1: reply}), "qwen/qwen3.5-9b", "openrouter", tag="q",
                     sleep=lambda s: None)
    r = ev.run_one(ONE, 1, 0.7)
    assert r["reasoning_leaks"] == 1 and r["usage"]["reasoning_tokens"] == 7 and not r["success"]
    assert r["failures"] == ["missing_node"]


def test_model_failure_is_scored():
    ev = _ev(FakeClient([DL], bad_ids={"dl-t1"}))
    r = ev.run_one(DL, 1, 0.7)
    assert r["infra_error"] is None and not r["success"] and "missing_node" in r["failures"]


def test_resume_and_report(tmp_path):
    out = tmp_path / "t.jsonl"
    ev = _ev(FakeClient([DL, HF, ONE], bad_ids={"hf-t1"}))
    recs = [ev.run_one(ep, s, 0.0 if s == 0 else 0.7) for ep in (DL, HF, ONE) for s in (0, 1, 2, 3)]
    # one infra error for ONE seed 3, then a later successful retry of the same run
    infra = dict(recs[-1], infra_error={"kind": "http_502", "status": 502, "attempts": 6, "message": "x"})
    for k in ("success", "metrics", "failures"):
        infra.pop(k, None)
    with open(out, "w") as fh:
        for r in recs[:-1] + [infra]:
            fh.write(json.dumps(r) + "\n")
    done, skipped = V.load_done(str(out), "fake/model", [DL, HF, ONE])
    assert len(done) == 11 and skipped == 1  # the infra-error run is run again
    changed = dict(DL, request=DL["request"] + " Thanks.")
    done2, skipped2 = V.load_done(str(out), "fake/model", [changed, HF, ONE])
    assert len(done2) == 7 and skipped2 == 5  # DL's 4 runs are stale after an edit
    with pytest.raises(SystemExit):
        V.load_done(str(out), "other/model", [DL])

    rep = R.build_report([str(out)])
    s = rep["models"]["t"]["all"]
    assert s["infra_errors"] == 1 and s["runs_sample"] == 8 and s["runs_greedy"] == 3
    assert s["success"] == pytest.approx(5 / 8) and s["greedy_success"] == pytest.approx(2 / 3)
    assert s["complete_episodes"] == 2 and s["pass^k"] == pytest.approx(0.5) and s["pass@k"] == pytest.approx(0.5)
    with open(out, "a") as fh:
        fh.write(json.dumps(recs[-1]) + "\n")
    s = R.build_report([str(out)])["models"]["t"]["all"]
    assert s["infra_errors"] == 0 and s["complete_episodes"] == 3 and s["pass^k"] == pytest.approx(2 / 3)
    assert s["failures"]["missing_node"] == 3 and rep["models"]["t"]["by_domain"]["huggingface"]["success"] == 0.0
    assert s["sole_failures"] == {"missing_node": 3}
    assert s["diagnostic_success_paraphrase_ok"] == s["success"] == s["diagnostic_success_order_free"]
    para = {"success": False, "failures": ["bad_args"], "nodes": [{"matched": True, "fields": {"a": 0.4, "b": 1.0}}]}
    assert R._paraphrase_ok(para) and not R._paraphrase_ok(dict(para, nodes=[{"matched": True, "fields": {"a": 0.0}}]))
    assert not R._paraphrase_ok(dict(para, failures=["bad_args", "order_violation"]))
    assert R._order_free_ok({"success": False, "failures": ["order_violation"]})
    md = R.render_markdown(R.build_report([str(out)]))
    assert "pass^3" in md and "By node count" in md

    # comparison with a second model on the same episodes
    out2 = tmp_path / "u.jsonl"
    with open(out2, "w") as fh:
        for r in recs[:-1] + [recs[-1]]:
            r2 = dict(r, tag="u", model="fake/other", success=True, failures=[])
            fh.write(json.dumps(r2) + "\n")
    rep2 = R.build_report([str(out), str(out2)])
    comp = rep2["comparison"]
    assert comp["episodes"] == 3
    assert comp["delta_vs_first"]["u"]["sample"]["delta"] == pytest.approx(1 / 3)
    assert "Paired difference" in R.render_markdown(rep2)
    assert R.show_runs([str(out)], None, 2, [])  # renders without the episode file


def test_select_stratified():
    eps = [dict(DL, id=f"dl-{i}") for i in range(5)] + [dict(HF, id=f"hf-{i}") for i in range(5)] + \
          [dict(ONE, id=f"dl-s{i}") for i in range(5)]
    got = V.select_episodes(eps, 6, stratify=True)
    assert sorted(e["id"] for e in got) == ["dl-0", "dl-1", "dl-s0", "dl-s1", "hf-0", "hf-1"]
    assert [e["id"] for e in V.select_episodes(eps, 3)] == ["dl-0", "dl-1", "dl-2"]


def test_read_key_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("FAKE_KEY_X", raising=False)
    f = tmp_path / ".env"
    f.write_text("# c\nOTHER=1\nexport FAKE_KEY_X=\"abc\"\n")
    assert V.read_key("FAKE_KEY_X", str(f)) == "abc"
    monkeypatch.setenv("FAKE_KEY_X", "env")
    assert V.read_key("FAKE_KEY_X", str(f)) == "env"
