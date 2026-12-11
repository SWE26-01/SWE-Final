"""Tests for a2a_env.py: parser, mock, scoring, step reward, and an oracle run over the eval candidates.

    ~/.ambient-a2a/venvs/a2arl/bin/python -m pytest training/a2a-rl/tests -q
"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import a2a_env as E  # noqa: E402

_FINAL_EVAL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "eval.jsonl")
EVAL_FILE = os.environ.get("A2A_EVAL_FILE") or (
    _FINAL_EVAL if os.path.exists(_FINAL_EVAL) else os.path.expanduser("~/.ambient-a2a/a2a-rl/candidates/eval.jsonl"))
TEMPLATE = os.path.expanduser("~/.ambient-a2a/models/qwen3.5-9b-meta/chat_template.jinja")


# ------------------------------------------------------------------------------------------------ fixtures
def _skill(sid, fields):
    return {"id": sid, "name": sid, "description": f"{sid}. Input (DataPart): " + "; ".join(fields),
            "tags": ["external"] + [f"input:{f}" for f in fields],
            "inputModes": ["application/json"], "outputModes": ["application/json"]}


DL_CARDS = [
    {"id": "finance", "name": "Finance Agent", "description": "money", "skills": [
        _skill("stock_operation", ["stock", "operation"])]},
    {"id": "messaging", "name": "Messaging Agent", "description": "messages", "skills": [
        _skill("send_sms", ["phone_number", "content"]), _skill("send_email", ["email_address", "content"])]},
    {"id": "weather", "name": "Weather Agent", "description": "weather", "skills": [
        _skill("get_weather", ["location", "date"])]},
    {"id": "productivity", "name": "Productivity Agent", "description": "notes", "skills": [
        _skill("print_document", ["document"])]},
]
HF_CARDS = [
    {"id": "vision", "name": "Vision Agent", "description": "images", "skills": [
        _skill("image-classification", ["image"])]},
    {"id": "text_generation", "name": "Text Generation Agent", "description": "text", "skills": [
        _skill("translation", ["text"]), _skill("summarization", ["text"])]},
    {"id": "speech", "name": "Speech Agent", "description": "audio", "skills": [_skill("text-to-speech", ["text"])]},
]
CARDS = {"dailylifeapis": DL_CARDS, "huggingface": HF_CARDS}

DL_CHAIN = {"id": "dl-1", "domain": "dailylifeapis", "dependency": "temporal",
            "source": {"type": "chain"}, "request": "Buy AAPL, then text 1234567890 that I bought it.",
            "nodes": [{"agent": "finance", "skill": "stock_operation", "input": {"stock": "AAPL", "operation": "buy"}},
                      {"agent": "messaging", "skill": "send_sms",
                       "input": {"phone_number": "1234567890", "content": "I bought AAPL"}}],
            "edges": [[0, 1]]}
DL_DAG = {"id": "dl-2", "domain": "dailylifeapis", "dependency": "temporal", "source": {"type": "dag"},
          "request": "Check the weather in Paris on 2023-05-01 and buy TSLA, then email bob@x.com the plan.",
          "nodes": [{"agent": "weather", "skill": "get_weather", "input": {"location": "Paris", "date": "2023-05-01"}},
                    {"agent": "finance", "skill": "stock_operation", "input": {"stock": "TSLA", "operation": "buy"}},
                    {"agent": "messaging", "skill": "send_email",
                     "input": {"email_address": "bob@x.com", "content": "the plan"}}],
          "edges": [[0, 2], [1, 2]]}
HF_CHAIN = {"id": "hf-1", "domain": "huggingface", "dependency": "resource", "source": {"type": "chain"},
            "request": "Classify example.jpg and translate the label.",
            "nodes": [{"agent": "vision", "skill": "image-classification", "input": {"image": "example.jpg"}},
                      {"agent": "text_generation", "skill": "translation", "input": {"text": "<node-0>"}}],
            "edges": [[0, 1]]}
SINGLE_NOFIELD = {"id": "dl-3", "domain": "dailylifeapis", "dependency": "temporal", "source": {"type": "single"},
                  "request": "Print it.", "nodes": [{"agent": "productivity", "skill": "print_document", "input": {}}],
                  "edges": []}

RUNNER = E.EpisodeRunner(cards_for=lambda d: CARDS[d])


def ask(agent, skill, inp, cid=None):
    return {"id": cid, "type": "function",
            "function": {"name": "ask_agent", "arguments": json.dumps({"agent": agent, "skill": skill, "input": inp})}}


def scripted(turns, reply="All done."):
    """Policy that sends `turns` (lists of tool_call builders taking the refs seen so far), then `reply`."""

    def policy(messages):
        k = sum(1 for m in messages if m["role"] == "assistant") - 1
        refs = []
        for m in messages:
            if m["role"] == "tool" and m["tool_call_id"] != "call_cards":
                body = json.loads(m["content"])
                for a in (body.get("task") or {}).get("artifacts", []):
                    refs.append(a["ref"])
        if k < len(turns):
            calls = [c(refs) if callable(c) else c for c in turns[k]]
            return {"role": "assistant", "content": None, "tool_calls": calls}
        return {"role": "assistant", "content": reply}

    return policy


def qwen_call(agent, skill, inp_text):
    return (f"<tool_call>\n<function=ask_agent>\n<parameter=agent>\n{agent}\n</parameter>\n"
            f"<parameter=skill>\n{skill}\n</parameter>\n<parameter=input>\n{inp_text}\n</parameter>\n"
            f"</function>\n</tool_call>")


# ------------------------------------------------------------------------------------------------ parser
def test_parse_single():
    calls, content, bad = E.parse_qwen_tool_calls(qwen_call("vision", "image-classification", '{"image": "a.jpg"}'))
    assert not bad and content == ""
    assert calls == [{"id": None, "name": "ask_agent", "error": None,
                      "arguments": {"agent": "vision", "skill": "image-classification", "input": {"image": "a.jpg"}}}]


def test_parse_multiple_with_text_and_whitespace():
    text = ("I will ask both agents.\n\n" + qwen_call("finance", "stock_operation", '{"stock": "AAPL"}') + "\n"
            + "<tool_call>  <function=ask_agent>\n<parameter=agent>  weather </parameter>"
              "<parameter=skill>\n\nget_weather\n\n</parameter>\n<parameter=input>\n  {\"location\": \"Paris\"}  \n"
              "</parameter></function>  </tool_call>")
    calls, content, bad = E.parse_qwen_tool_calls(text)
    assert not bad
    assert content == "I will ask both agents."
    assert [c["arguments"]["agent"] for c in calls] == ["finance", "weather"]
    assert calls[1]["arguments"] == {"agent": "weather", "skill": "get_weather", "input": {"location": "Paris"}}


def test_parse_think_block_and_special_tokens():
    text = ("<think>\nMaybe <tool_call> inside thinking is ignored\n</think>\n\n"
            + qwen_call("vision", "image-classification", '```json\n{"image": "a.jpg"}\n```') + "<|im_end|>junk")
    calls, content, bad = E.parse_qwen_tool_calls(text)
    assert not bad and len(calls) == 1 and calls[0]["arguments"]["input"] == {"image": "a.jpg"}
    # generation that started inside an opened <think>
    calls, content, bad = E.parse_qwen_tool_calls("reasoning...</think>\n\nAll set, the SMS was sent.")
    assert calls == [] and not bad and content == "All set, the SMS was sent."


def test_parse_plain_reply():
    calls, content, bad = E.parse_qwen_tool_calls("<think>\n\n</think>\n\nDone, I booked it.")
    assert calls == [] and not bad and content == "Done, I booked it."


@pytest.mark.parametrize("text", [
    qwen_call("vision", "image-classification", '{"image": "a.jpg",}'),  # bad JSON (no repair)
    qwen_call("vision", "image-classification", '["a.jpg"]'),  # not an object
    qwen_call("vision", "image-classification", "{'image': 'a.jpg'}"),  # python dict, not JSON
    "<tool_call>\n<parameter=agent>\nvision\n</parameter>\n</tool_call>",  # no function
    "<function=ask_agent>\n<parameter=agent>\nvision\n</parameter>\n</function>",  # outside <tool_call>
    "<tool_call>\n<function=ask_agent>\n<parameter=skill>\nx\n</parameter>\n<parameter=input>\n{}\n</parameter>\n"
    "</function>\n</tool_call>",  # agent missing
])
def test_parse_malformed(text):
    _, _, bad = E.parse_qwen_tool_calls(text)
    assert bad


def test_parse_openai_message():
    msg = {"role": "assistant", "content": "ok", "tool_calls": [ask("vision", "image-classification", {"image": "a"},
                                                                    "c1")]}
    calls, content, bad = E.parse_openai_message(msg)
    assert not bad and content == "ok" and calls[0]["id"] == "c1"
    assert calls[0]["arguments"]["input"] == {"image": "a"}
    bad_msg = {"content": None, "tool_calls": [{"id": "c2", "type": "function",
                                                 "function": {"name": "ask_agent", "arguments": "{not json"}}]}
    calls, _, bad = E.parse_openai_message(bad_msg)
    assert bad and calls[0]["arguments"] is None
    str_input = {"content": None, "tool_calls": [{"id": "c3", "type": "function", "function": {
        "name": "ask_agent", "arguments": json.dumps({"agent": "v", "skill": "s", "input": "{\"a\": 1}"})}}]}
    assert E.parse_openai_message(str_input)[2]
    # Qwen XML left in content by a server without a tool parser
    calls, content, bad = E.parse_openai_message({"content": qwen_call("vision", "image-classification", "{}")})
    assert not bad and calls[0]["arguments"]["agent"] == "vision"


def test_template_round_trip():
    """Gold turns rendered with the Qwen3.5 chat template parse back to the same calls."""
    pytest.importorskip("transformers")
    if not os.path.exists(TEMPLATE):
        pytest.skip("no Qwen3.5 chat template")
    from transformers.utils.chat_template_utils import render_jinja_template

    tpl = open(TEMPLATE, encoding="utf-8").read()
    turns = E.gold_trajectory(DL_DAG, 1, DL_CARDS)
    msgs = E.to_template_messages(E.build_messages(DL_DAG, DL_CARDS) + turns[0]["messages"])
    out = render_jinja_template(conversations=[msgs], tools=E.TOOLS, chat_template=tpl, add_generation_prompt=True,
                                enable_thinking=False)
    text = out[0][0] if isinstance(out, tuple) else out
    assert text.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    last = text.rsplit("<|im_start|>assistant\n", 2)[1]  # the gold assistant turn
    calls, _, bad = E.parse_qwen_tool_calls(last)
    assert not bad
    want = [json.loads(tc["function"]["arguments"]) for tc in turns[0]["messages"][0]["tool_calls"]]
    assert [c["arguments"] for c in calls] == want


# ------------------------------------------------------------------------------------------------ mock
def test_mock_unknown_agent_skill_and_input():
    m = E.MockA2A(DL_CHAIN, 0, DL_CARDS)
    r = json.loads(m.handle({"name": "ask_agent", "arguments": {"agent": "nobody", "skill": "x", "input": {}}}, 1))
    assert r == {"agent": "nobody", "error": {"code": "AGENT_NOT_FOUND"}}
    r = json.loads(m.handle({"name": "ask_agent", "arguments": {"agent": "finance", "skill": "send_sms",
                                                                 "input": {}}}, 1))
    assert r["task"]["status"] == {"state": "TASK_STATE_REJECTED", "message": "SKILL_NOT_FOUND"}
    r = json.loads(m.handle({"name": "ask_agent", "arguments": {"agent": "finance", "skill": "stock_operation",
                                                                 "input": "AAPL"}}, 1))
    assert r["task"]["status"] == {"state": "TASK_STATE_REJECTED", "message": "INVALID_INPUT"}
    r = json.loads(m.handle({"name": "get_weather", "arguments": {}}, 1))
    assert r["error"]["code"] == "UNKNOWN_TOOL"
    assert json.loads(m.handle({"name": "list_agent_cards", "arguments": {}}, 1)) == {"agents": DL_CARDS}
    assert all(rec["status"] == "failed" for rec in m.log) and len(m.log) == 3
    # missing fields are not rejected
    r = json.loads(m.handle({"name": "ask_agent", "arguments": {"agent": "finance", "skill": "stock_operation",
                                                                 "input": {}}}, 2))
    assert r["task"]["status"]["state"] == "TASK_STATE_COMPLETED"


def test_mock_refs_deterministic_and_hidden():
    def first_ref(seed):
        m = E.MockA2A(HF_CHAIN, seed, HF_CARDS)
        r = json.loads(m.handle({"name": "ask_agent", "arguments": {
            "agent": "vision", "skill": "image-classification", "input": {"image": "example.jpg"}}}, 1))
        return r, m

    r1, m1 = first_ref(5)
    r2, _ = first_ref(5)
    r3, _ = first_ref(6)
    assert r1 == r2 and r1 != r3
    art = r1["task"]["artifacts"][0]
    assert art["ref"] == "artifact://" + E.stable_hex("hf-1", "node-0", 5) == "artifact://" + art["artifactId"]
    assert art["kind"] == "text" and art["summary"] == "text output of image-classification"
    assert m1.refs == {0: art["ref"]} and m1.node_turn == {0: 1}
    assert "node" not in json.dumps(r1)  # the gold graph is not revealed
    dl = json.loads(E.MockA2A(DL_CHAIN, 0, DL_CARDS).handle(ask("finance", "stock_operation", {"stock": "AAPL"}), 1))
    assert dl["task"]["artifacts"][0]["kind"] == "status"
    assert dl["task"]["artifacts"][0]["summary"] == "stock_operation completed"


def test_mock_same_turn_ref_not_usable():
    m = E.MockA2A(HF_CHAIN, 0, HF_CARDS)
    r = json.loads(m.handle(ask("vision", "image-classification", {"image": "example.jpg"}), 1))
    ref = r["task"]["artifacts"][0]["ref"]
    m.handle(ask("text_generation", "translation", {"text": ref}), 1)  # same turn: ref not available yet
    assert m.log[1]["node"] == 1 and m.log[1]["arg_f1"] == 0.0


# ------------------------------------------------------------------------------------------------ scoring
def test_value_sim_and_arg_f1():
    assert E.value_sim("The Paris.", "paris") == 1.0
    assert E.value_sim("john@example.com", "John@Example.com") == 1.0
    assert 0 < E.value_sim("buy apple stock", "buy stock") < 1
    assert E.value_sim(None, "x") == 0.0
    assert E.value_sim("artifact://abcd1234", "<node-0>", {0: "artifact://abcd1234"}) == 1.0
    assert E.value_sim("see artifact://abcd1234 here", "<node-0>", {"0": {"turn": 1, "ref": "artifact://abcd1234"}}) == 1.0
    assert E.value_sim("artifact://abcd12345", "<node-0>", {0: "artifact://abcd1234"}) == 0.0
    assert E.value_sim("artifact://abcd1234", "<node-0>", {}) == 0.0  # not completed yet
    assert E.arg_f1({}, {}) == 1.0 and E.arg_f1({"a": "x"}, {}) == 0.5
    assert E.arg_f1({"stock": "AAPL", "operation": "buy"}, {"stock": "AAPL", "operation": "buy"}) == 1.0
    assert E.arg_f1({"stock": "AAPL"}, {"stock": "AAPL", "operation": "buy"}) == pytest.approx(2 / 3)
    assert E.arg_f1({"stock": "AAPL", "x": "y", "operation": "buy"}, {"stock": "AAPL", "operation": "buy"}) == \
        pytest.approx(0.8)
    assert E.arg_f1("AAPL", {"stock": "AAPL"}) == 0.0


def _perfect_dl_chain():
    return scripted([[ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})],
                     [ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"})]])


def test_perfect_run_success():
    r = RUNNER.run(DL_CHAIN, _perfect_dl_chain(), run_seed=0)
    m = r["metrics"]
    assert m["success"] and r["failures"] == [] and r["end_reason"] == "reply"
    assert m["node_f1"] == 1.0 and m["edge_acc"] == 1.0 and m["arg_score"] == 1.0 and m["format_errors"] == 0
    assert r["turns"] == 3
    # tool messages answer the right tool_call ids
    asks = [m for m in r["messages"] if m["role"] == "assistant" and m.get("tool_calls")][1:]
    tools = [m for m in r["messages"] if m["role"] == "tool"][1:]
    assert [tc["id"] for a in asks for tc in a["tool_calls"]] == [t["tool_call_id"] for t in tools]


def test_wrong_order_fails_edge():
    pol = scripted([[ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"})],
                    [ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})]])
    r = RUNNER.run(DL_CHAIN, pol)
    assert not r["metrics"]["success"] and r["metrics"]["edge_acc"] == 0.0
    assert r["metrics"]["node_f1"] == 1.0 and r["failures"] == ["order_violation"]


def test_dependent_call_same_turn_fails():
    pol = scripted([[ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"}),
                     ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"})]])
    r = RUNNER.run(DL_CHAIN, pol)
    assert not r["metrics"]["success"] and r["edges"] == [{"edge": [0, 1], "satisfied": False}]
    assert "order_violation" in r["failures"]
    # dag: the two roots together, then the sink -> success
    pol = scripted([[ask("weather", "get_weather", {"location": "Paris", "date": "2023-05-01"}),
                     ask("finance", "stock_operation", {"stock": "TSLA", "operation": "buy"})],
                    [ask("messaging", "send_email", {"email_address": "bob@x.com", "content": "the plan"})]])
    assert RUNNER.run(DL_DAG, pol)["metrics"]["success"]


def test_extra_call_no_success():
    pol = scripted([[ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})],
                    [ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"}),
                     ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "again"})]])
    r = RUNNER.run(DL_CHAIN, pol)
    assert not r["metrics"]["success"] and r["metrics"]["n_extra"] == 1
    assert r["metrics"]["node_precision"] == pytest.approx(2 / 3) and r["failures"] == ["extra_call"]
    pol = scripted([[ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})],
                    [ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"}),
                     ask("weather", "get_weather", {"location": "x"})]])
    assert RUNNER.run(DL_CHAIN, pol)["failures"] == ["wrong_agent_or_skill"]


def test_missing_ref_gives_arg_zero():
    pol = scripted([[ask("vision", "image-classification", {"image": "example.jpg"})],
                    [ask("text_generation", "translation", {"text": "the label"})]])
    r = RUNNER.run(HF_CHAIN, pol)
    assert not r["metrics"]["success"]
    assert r["nodes"][1]["matched"] and r["nodes"][1]["arg_f1"] == 0.0 and r["nodes"][1]["fields"] == {"text": 0.0}
    assert r["failures"] == ["bad_ref"] and r["metrics"]["arg_score"] == 0.5
    good = scripted([[ask("vision", "image-classification", {"image": "example.jpg"})],
                     [lambda refs: ask("text_generation", "translation", {"text": refs[0]})]])
    assert RUNNER.run(HF_CHAIN, good)["metrics"]["success"]


def test_end_conditions():
    # no final reply: max_turns
    loop = scripted([[ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})]] * 10)
    r = RUNNER.run(DL_CHAIN, loop)
    assert r["end_reason"] == "max_turns" and r["turns"] == 5 and "max_turns" in r["failures"]
    # empty reply
    r = RUNNER.run(DL_CHAIN, scripted([], reply="  "))
    assert r["end_reason"] == "empty_reply" and r["failures"] == ["missing_node", "no_final_reply"]
    # unreadable arguments end the episode
    bad = scripted([[{"id": "x", "type": "function", "function": {"name": "ask_agent", "arguments": "{oops"}}]])
    r = RUNNER.run(DL_CHAIN, bad)
    assert r["end_reason"] == "format_error" and r["metrics"]["format_errors"] == 1
    assert "format_error" in r["failures"] and r["messages"][-1]["role"] == "tool"
    # unknown tool: error result, the run goes on, no success
    pol = scripted([[{"id": "u", "type": "function", "function": {"name": "send_sms", "arguments": "{}"}}],
                    [ask("finance", "stock_operation", {"stock": "AAPL", "operation": "buy"})],
                    [ask("messaging", "send_sms", {"phone_number": "1234567890", "content": "I bought AAPL"})]])
    r = RUNNER.run(DL_CHAIN, pol)
    assert r["metrics"]["format_errors"] == 1 and r["metrics"]["node_f1"] == 1.0 and r["failures"] == ["format_error"]
    # a raw-text (Qwen XML) policy works too
    texts = iter([qwen_call("finance", "stock_operation", '{"stock": "AAPL", "operation": "buy"}'),
                  qwen_call("messaging", "send_sms", '{"phone_number": "1234567890", "content": "I bought AAPL"}'),
                  "<think>\n\n</think>\n\nBought AAPL and texted you."])
    assert RUNNER.run(DL_CHAIN, lambda msgs: next(texts))["metrics"]["success"]


def test_single_no_fields():
    r = RUNNER.run(SINGLE_NOFIELD, scripted([[ask("productivity", "print_document", {})]]))
    assert r["metrics"]["success"]
    r = RUNNER.run(SINGLE_NOFIELD, scripted([[ask("productivity", "print_document", {"document": "x"})]]))
    assert r["metrics"]["arg_score"] == 0.5 and r["metrics"]["success"]


def test_duplicate_skill_tie_goes_to_ready_node():
    ep = {"id": "dl-9", "domain": "dailylifeapis", "source": {"type": "chain"}, "request": "r",
          "nodes": [{"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "1", "content": "hi"}},
                    {"agent": "finance", "skill": "stock_operation", "input": {"stock": "A", "operation": "buy"}},
                    {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "1", "content": "hi"}}],
          "edges": [[1, 0]]}
    r = RUNNER.run(ep, E.oracle_policy(ep, 0, DL_CARDS))
    assert r["metrics"]["success"], r["failures"]


# ------------------------------------------------------------------------------------------------ step reward
def _state(ep, t, seed=0, cards=None):
    turns = E.gold_trajectory(ep, seed, cards)
    completed = {}
    for turn in turns[:t]:
        completed.update(turn["added"])
    if t == len(turns):
        return {"done": True, "frontier": [], "completed": completed}
    return {"done": False, "frontier": turns[t]["frontier"], "completed": completed}


def test_step_reward_cases():
    s0 = _state(DL_DAG, 0, cards=DL_CARDS)
    assert s0["frontier"] == [0, 1]
    both = {"content": None, "tool_calls": [ask("weather", "get_weather", {"location": "Paris", "date": "2023-05-01"}),
                                            ask("finance", "stock_operation", {"stock": "TSLA", "operation": "buy"})]}
    assert E.step_reward(both, s0, DL_DAG)[0] == pytest.approx(1.0)
    one = {"content": None, "tool_calls": both["tool_calls"][:1]}
    assert E.step_reward(one, s0, DL_DAG)[0] == pytest.approx(1.0 * (0.7 + 0.3 * 0.5))
    # a dependent (non-frontier) call scores 0 and dilutes the mean
    early = {"content": None, "tool_calls": both["tool_calls"] + [
        ask("messaging", "send_email", {"email_address": "bob@x.com", "content": "the plan"})]}
    assert E.step_reward(early, s0, DL_DAG)[0] == pytest.approx(2 / 3)
    # duplicate call to one node: the second scores 0
    dup = {"content": None, "tool_calls": [both["tool_calls"][0]] * 2}
    assert E.step_reward(dup, s0, DL_DAG)[0] == pytest.approx(0.5 * 0.85)
    # partial args
    half = {"content": None, "tool_calls": [ask("weather", "get_weather", {"location": "Paris"})]}
    assert E.step_reward(half, s0, DL_DAG)[0] == pytest.approx((0.3 + 0.7 * 2 / 3) * 0.85)
    # wrong skill / no call / malformed
    assert E.step_reward({"content": None, "tool_calls": [ask("weather", "send_sms", {})]}, s0, DL_DAG)[0] == 0.0
    assert E.step_reward("I will do it.", s0, DL_DAG)[0] == 0.0
    assert E.step_reward(qwen_call("weather", "get_weather", "{bad"), s0, DL_DAG)[0] == 0.0
    # Qwen text form of the full frontier
    text = "<think>\n\n</think>\n\n" + qwen_call("weather", "get_weather", '{"location": "Paris", "date": "2023-05-01"}') \
        + "\n" + qwen_call("finance", "stock_operation", '{"stock": "TSLA", "operation": "buy"}') + "<|im_end|>"
    assert E.step_reward(text, s0, DL_DAG)[0] == pytest.approx(1.0)
    # done state
    sd = _state(DL_DAG, 2, cards=DL_CARDS)
    assert sd["done"] and set(sd["completed"]) == {"0", "1", "2"}
    assert E.step_reward("All done.", sd, DL_DAG)[0] == 1.0
    assert E.step_reward("", sd, DL_DAG)[0] == 0.0
    assert E.step_reward(text, sd, DL_DAG)[0] == 0.0


def test_step_reward_refs():
    s1 = _state(HF_CHAIN, 1, seed=4, cards=HF_CARDS)
    ref = s1["completed"]["0"]["ref"]
    good = qwen_call("text_generation", "translation", json.dumps({"text": ref}))
    assert E.step_reward(good, s1, HF_CHAIN)[0] == pytest.approx(1.0)
    bad = qwen_call("text_generation", "translation", json.dumps({"text": "the label"}))
    assert E.step_reward(bad, s1, HF_CHAIN)[0] == pytest.approx(0.3)


def test_gold_trajectory_matches_runner_refs():
    turns = E.gold_trajectory(HF_CHAIN, 9, HF_CARDS)
    assert [t["frontier"] for t in turns] == [[0], [1]]
    sent = json.loads(turns[1]["messages"][0]["tool_calls"][0]["function"]["arguments"])
    assert sent["input"]["text"] == turns[0]["added"]["0"]["ref"]
    r = RUNNER.run(HF_CHAIN, E.oracle_policy(HF_CHAIN, 9, HF_CARDS), run_seed=9)
    assert r["metrics"]["success"] and r["nodes"][0]["ref"] == turns[0]["added"]["0"]["ref"]
    # a different seed gives other refs, so replaying seed-9 gold under seed 8 fails the ref
    r = RUNNER.run(HF_CHAIN, E.oracle_policy(HF_CHAIN, 9, HF_CARDS), run_seed=8)
    assert not r["metrics"]["success"] and r["failures"] == ["bad_ref"]


def test_build_rl_steps_states():
    import build_rl_steps as B

    steps = B.build_steps(DL_DAG, 0, DL_CARDS)
    assert [s["id"] for s in steps] == ["dl-2#t0", "dl-2#t1", "dl-2#t2"]
    assert [s["state"]["frontier"] for s in steps] == [[0, 1], [2], []]
    assert steps[-1]["state"]["done"] and len(steps[0]["messages"]) == 4
    assert isinstance(steps[1]["messages"][4]["tool_calls"][0]["function"]["arguments"], dict)
    assert steps[1]["state"]["completed"]["0"]["turn"] == 1


def test_aggregate_runs():
    good, bad = _perfect_dl_chain, lambda: scripted([])
    runs = [RUNNER.run(DL_CHAIN, good()), RUNNER.run(DL_CHAIN, good()), RUNNER.run(DL_CHAIN, bad()),
            RUNNER.run(HF_CHAIN, bad()), RUNNER.run(HF_CHAIN, bad()), RUNNER.run(HF_CHAIN, bad())]
    rep = E.aggregate_runs(runs)
    a = rep["all"]
    assert a["episodes"] == 2 and a["k"] == 3 and a["success"] == pytest.approx(2 / 6)
    assert a["pass^k"] == 0.0 and a["pass@k"] == 0.5
    assert rep["by_domain"]["dailylifeapis"]["success"] == pytest.approx(2 / 3)
    assert rep["by_type"]["chain"]["runs"] == 6 and a["failures"]["missing_node"] == pytest.approx(4 / 6)


# ------------------------------------------------------------------------------------------------ oracle on eval
def _eval_episodes():
    if not os.path.exists(EVAL_FILE):
        return []
    with open(EVAL_FILE, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_oracle_on_eval_candidates():
    episodes = _eval_episodes()
    if not episodes:
        pytest.skip(f"{EVAL_FILE} does not exist yet")
    try:
        E.load_cards("dailylifeapis")
    except Exception as ex:  # noqa: BLE001
        pytest.skip(f"catalog not importable: {ex}")
    runner = E.EpisodeRunner()
    failed = []
    for ep in episodes:
        for seed in (0, 1):
            try:
                r = runner.run(ep, E.oracle_policy(ep, seed), run_seed=seed)
            except Exception as ex:  # noqa: BLE001
                failed.append((ep["id"], seed, f"{type(ex).__name__}: {ex}"))
                continue
            if not r["metrics"]["success"]:
                failed.append((ep["id"], seed, r["failures"]))
    assert not failed, f"{len(failed)} oracle failures: {failed[:10]}"
