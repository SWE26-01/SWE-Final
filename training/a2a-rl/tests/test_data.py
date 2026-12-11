"""Tests for the data side: catalog, conversion, signature, split, verdict checker and audit merge."""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import apply_audit  # noqa: E402
import catalog  # noqa: E402
import check_verdicts  # noqa: E402
import convert  # noqa: E402

RAW = convert.RAW_DIR


def row(rid, instruction, nodes, links=(), typ="chain"):
    return {"id": rid, "type": typ, "instruction": instruction, "tool_nodes": json.dumps(nodes),
            "tool_links": json.dumps([{"source": s, "target": t} for s, t in links])}


def dl(rid, instruction, nodes, links=(), typ="chain"):
    nodes = [{"task": t, "arguments": [{"name": k, "value": v} for k, v in args]} for t, args in nodes]
    return convert.convert_dailylifeapis(row(rid, instruction, nodes, links, typ), collections.Counter())


def hf(rid, instruction, nodes, links=(), typ="chain"):
    nodes = [{"task": t, "arguments": list(args)} for t, args in nodes]
    return convert.convert_huggingface(row(rid, instruction, nodes, links, typ), collections.Counter())


def skip_reason(fn, *a, **kw):
    with pytest.raises(convert.Skip) as ei:
        fn(*a, **kw)
    return ei.value.reason


# ------------------------------------------------------------------------------------------- catalog
def test_catalog_agents_and_skills():
    want = {"dailylifeapis": (14, 40), "huggingface": (6, 23)}
    for dom in catalog.DOMAINS:
        cards = catalog.cards(dom)
        idx = catalog.skill_index(dom)
        assert (len(cards), len(idx)) == want[dom]
        for card in cards:
            assert catalog.AGENT_ID_RE.match(card["id"])
            assert set(card) == {"id", "name", "description", "skills"}
            for sk in card["skills"]:
                assert idx[sk["id"]]["agent"] == card["id"]
                sentence, inputs = sk["description"].split(" Input (DataPart): ")
                assert len(sentence.split()) <= 25
                for name, f in idx[sk["id"]]["fields"].items():
                    assert f"{name} ({f['type']}) — {f['desc']}" in inputs
                    assert f"input:{name}" in sk["tags"]
                assert sk["inputModes"] == sk["outputModes"] == ["application/json"]
    assert catalog.skill_index("dailylifeapis")["send_sms"]["agent"] == "messaging"
    assert catalog.skill_index("huggingface")["image-editing"]["fields"].keys() == {"instruction", "image"}
    assert list(catalog.skill_index("huggingface")["question-answering"]["fields"]) == ["context", "question"]
    assert catalog.skill_index("huggingface")["sentence-similarity"]["output_kind"] == "text"
    assert catalog.kebab("Image-to-Image") == "image-to-image"
    assert catalog.kebab("Automatic Speech Recognition") == "automatic-speech-recognition"


@pytest.mark.skipif(not (RAW / "data_dailylifeapis" / "tool_desc.json").exists(), reason="raw TaskBench not present")
def test_catalog_matches_tool_desc():
    for dom in catalog.DOMAINS:
        tools = json.loads((RAW / f"data_{dom}" / "tool_desc.json").read_text())["nodes"]
        idx = catalog.skill_index(dom)
        assert len(tools) == len(idx)
        for t in tools:
            if dom == "dailylifeapis":
                f = idx[t["id"]]["fields"]
                assert [(p["name"], p["type"]) for p in t["parameters"]] == [(n, v["type"]) for n, v in f.items()]
            else:
                s = idx[catalog.kebab(t["id"])]
                assert [v["type"] for v in s["fields"].values()] == t["input-type"]
                assert s["output_kind"] == (t["output-type"][0] if t["output-type"] else "text")


# ------------------------------------------------------------------------------- dailylifeapis
def test_dl_named_arguments_extra_fields_and_edges():
    ep = dl("1", "Check the weather in Paris on 2023-03-01, then text 555-1234 that I'm on my way.",
            [("send_sms", [("phone_number", "555-1234"), ("content", "Running late"), ("purpose", "notify")]),
             ("get_weather", [("location", "Paris"), ("date", "2023-03-01")])],
            links=[("get_weather", "send_sms")])
    assert ep["id"] == "dl-1" and ep["dependency"] == "temporal"
    # topological order: get_weather first, edge remapped to indices
    assert [n["skill"] for n in ep["nodes"]] == ["get_weather", "send_sms"]
    assert ep["edges"] == [[0, 1]]
    assert ep["nodes"][0] == {"agent": "weather", "skill": "get_weather",
                              "input": {"location": "Paris", "date": "2023-03-01"}}
    assert ep["nodes"][1]["agent"] == "messaging"
    assert ep["nodes"][1]["input"]["purpose"] == "notify"  # kept, flagged
    assert "extra_field:purpose" in ep["flags"]
    assert "value_not_in_request:content" in ep["flags"]
    assert "value_not_in_request:phone_number" not in ep["flags"]
    assert "no_order_words" not in ep["flags"]
    assert ep["type"] == "chain"
    assert ep["source"] == {"benchmark": "TaskBench", "domain": "dailylifeapis", "id": "1", "type": "chain",
                            "file": "improved.parquet"}


def test_dl_value_flags_and_nulls():
    ep = dl("2", "Pay my credit card and set an alarm for 7:00 AM.",
            [("pay_for_credit_card", [("credit_card", None)]), ("set_alarm", [("time", "7:00 AM"), ("extra", 5)])],
            links=[("pay_for_credit_card", "set_alarm")])
    assert "null_value:credit_card" in ep["flags"] and "missing_field:credit_card" in ep["flags"]
    assert ep["nodes"][1]["input"] == {"time": "7:00 AM", "extra": "5"}
    assert "nonstring_value:extra" in ep["flags"] and "extra_field:extra" in ep["flags"]
    assert "no_order_words" in ep["flags"]


def test_dl_filters():
    ok = [("take_note", [("content", "milk")])]
    assert skip_reason(dl, "3", "  ", ok, typ="single") == "empty_request"
    assert skip_reason(dl, "3", "Pay my bill", [("pay_bill", [("bill", "gas")])], typ="single") == "skill_not_in_catalog"
    assert skip_reason(dl, "3", "x", [("take_note", [("content", "a")]), ("set_alarm", [("time", "7")])],
                       links=[("take_note", "send_sms")]) == "dangling_edge"
    assert skip_reason(dl, "3", "x", [("take_note", [("content", "a")]), ("take_note", [("content", "b")]),
                                      ("set_alarm", [("time", "7")])],
                       links=[("take_note", "set_alarm")]) == "ambiguous_edge"
    assert skip_reason(dl, "3", "x", [("take_note", [("content", "a")]), ("set_alarm", [("time", "7")])],
                       links=[("take_note", "set_alarm"), ("set_alarm", "take_note")]) == "cycle"
    bad = {"id": "4", "type": "single", "instruction": "x", "tool_nodes": "[{not json", "tool_links": "[]"}
    assert skip_reason(convert.convert_dailylifeapis, bad, collections.Counter()) == "unparseable"
    # the same task twice is fine when no link needs to tell them apart
    ep = dl("5", "Note a and note b", [("take_note", [("content", "a")]), ("take_note", [("content", "b")])],
            typ="dag")
    assert len(ep["nodes"]) == 2 and ep["edges"] == []


# ------------------------------------------------------------------------------- huggingface
def test_hf_positional_mapping_by_kind():
    ep = hf("10", "Transcribe 'example.wav' and use it to edit 'example.jpg'. Then ask: 'What color is the car?'",
            [("Automatic Speech Recognition", ["example.wav"]),
             ("Image Editing", ["example.jpg", "<node-0>"]),
             ("Visual Question Answering", ["What color is the car?", "<node-1>"])])
    n = ep["nodes"]
    assert n[0] == {"agent": "speech", "skill": "automatic-speech-recognition", "input": {"audio": "example.wav"}}
    assert n[1]["input"] == {"instruction": "<node-0>", "image": "example.jpg"}
    assert n[2]["agent"] == "visual_qa"
    assert n[2]["input"] == {"image": "<node-1>", "question": "What color is the car?"}
    assert ep["edges"] == [[0, 1], [1, 2]]
    assert ep["dependency"] == "resource" and ep["id"] == "hf-10"
    assert not [f for f in ep["flags"] if f.startswith(("kind_mismatch", "extra_arg", "missing_field"))]


def test_hf_question_answering_order_and_extra_language():
    ep = hf("11", "Summarize 'example.txt', answer 'Who wrote it?', and translate the answer to French.",
            [("Summarization", ["example.txt"]),
             ("Question Answering", ["Who wrote it?", "<node-0>"]),
             ("Translation", ["French", "<node-1>"])])
    n = ep["nodes"]
    assert n[1]["input"] == {"context": "<node-0>", "question": "Who wrote it?"}
    assert "arg_reordered:context" in ep["flags"]
    assert n[2]["input"] == {"text": "<node-1>", "_extra1": "French"}
    assert "extra_arg:French" in ep["flags"]
    ss = hf("12", "Compare 'a b' and 'c d'", [("Sentence Similarity", ["a b", "c d"])], typ="single")
    assert ss["nodes"][0]["input"] == {"text_1": "a b", "text_2": "c d"}


def test_hf_kind_mismatch_goes_to_the_unfilled_field():
    ep = hf("13", "Detect objects in 'example.jpg' and answer 'What is the biggest object?'",
            [("Object Detection", ["example.jpg"]),
             ("Document Question Answering", ["<node-0>", "What is the biggest object?"])])
    assert ep["nodes"][1]["input"] == {"image": "<node-0>", "question": "What is the biggest object?"}
    assert "kind_mismatch:image" in ep["flags"]


def test_hf_refs_edges_order_and_tool_links():
    # nodes out of order; references are 0-based into the original list
    ep = hf("14", "Make an image of 'a red fox' and classify it.",
            [("Image Classification", ["<node-1>"]), ("Text-to-Image", ["a red fox"])],
            links=[("Text-to-Image", "Image Classification")])
    assert [x["skill"] for x in ep["nodes"]] == ["text-to-image", "image-classification"]
    assert ep["nodes"][1]["input"] == {"image": "<node-0>"} and ep["edges"] == [[0, 1]]
    assert "tool_links_differ" not in ep["flags"]
    ep2 = hf("15", "Make an image of 'a red fox' and classify it.",
             [("Text-to-Image", ["a red fox"]), ("Image Classification", ["<node-0>"])],
             links=[("Image Classification", "Text-to-Image")])
    assert "tool_links_differ" in ep2["flags"]


def test_hf_one_based_refs_are_reindexed():
    ep = hf("16", "Make an image of 'a red fox', segment it, then estimate depth.",
            [("Text-to-Image", ["a red fox"]), ("Image Segmentation", ["<node-1>"]), ("Depth Estimation", ["<node-2>"])],
            links=[("Text-to-Image", "Image Segmentation"), ("Image Segmentation", "Depth Estimation")])
    assert ep["nodes"][1]["input"] == {"image": "<node-0>"}
    assert ep["nodes"][2]["input"] == {"image": "<node-1>"}
    assert ep["edges"] == [[0, 1], [1, 2]] and "refs_reindexed_1based" in ep["flags"]


def test_hf_filters():
    assert skip_reason(hf, "20", "x", [("Image Enhancement", ["example.jpg"])], typ="single") == "skill_not_in_catalog"
    # a self reference that is not explained by 1-based numbering (node 0 cannot refer to node "-1")
    assert skip_reason(hf, "21", "x", [("Text-to-Image", ["<node-0>"])], typ="single") == "ref_cycle"
    assert skip_reason(hf, "22", "x", [("Text-to-Image", ["a"]), ("Image Classification", ["<node-5>"])]) \
        == "ref_missing_node"
    assert skip_reason(hf, "23", "x", [("Text-to-Image", [{"from": "x"}])], typ="single") == "unparseable"
    assert skip_reason(hf, "24", "", [("Text-to-Image", ["a"])], typ="single") == "empty_request"
    # variants of the reference syntax are normalized
    ep = hf("25", "Make 'a cat' and classify", [("Text-to-Image", ["a cat"]), ("Image Classification", ["<node-0-output>"])])
    assert ep["nodes"][1]["input"] == {"image": "<node-0>"} and "ref_normalized" in ep["flags"]


# ----------------------------------------------------------------------------- signature / type
def test_signature_and_graph_type():
    a = [{"skill": "get_weather"}, {"skill": "send_sms"}, {"skill": "take_note"}]
    b = [{"skill": "take_note"}, {"skill": "get_weather"}, {"skill": "send_sms"}]
    s1 = convert.signature("dailylifeapis", a, [[0, 1]])
    s2 = convert.signature("dailylifeapis", b, [[1, 2]])
    assert s1 == s2 == "dailylifeapis|get_weather,send_sms,take_note|get_weather>send_sms"
    assert convert.signature("dailylifeapis", a, []) != s1
    assert convert.graph_type(1, []) == "single"
    assert convert.graph_type(3, [[0, 1], [1, 2]]) == "chain"
    assert convert.graph_type(3, [[0, 1], [0, 2]]) == "dag"
    assert convert.graph_type(3, [[0, 2]]) == "dag"
    assert convert.graph_type(2, []) == "dag"


# --------------------------------------------------------------------------------------- split
def _synthetic_episodes():
    skills = list(catalog.skill_index("dailylifeapis"))
    eps = []
    k = 0
    for i in range(60):  # singles (some share a request)
        sk = skills[i % len(skills)]
        nodes = [{"agent": catalog.skill_index("dailylifeapis")[sk]["agent"], "skill": sk, "input": {}}]
        eps.append(convert.make_episode("dailylifeapis", f"s{i}", "single", f"single request {i % 50}", nodes, [], []))
    for i in range(200):  # chains of 2 with repeated signatures
        a, b = skills[i % 7], skills[(i % 7) + 10]
        idx = catalog.skill_index("dailylifeapis")
        nodes = [{"agent": idx[a]["agent"], "skill": a, "input": {}}, {"agent": idx[b]["agent"], "skill": b, "input": {}}]
        edges = [[0, 1]] if i % 2 == 0 else []
        eps.append(convert.make_episode("dailylifeapis", f"m{i}", "chain", f"multi request {i}", nodes, edges, []))
        k += 1
    return eps


def test_split_has_no_leakage(monkeypatch):
    monkeypatch.setattr(convert, "EVAL_QUOTA", {"single": 5, "chain": 4, "dag": 3})
    monkeypatch.setattr(convert, "TRAIN_POOL", 50)
    eps = _synthetic_episodes()
    ev, tr, info = convert.split_domain(eps, "dailylifeapis")
    assert convert.type_counts(ev) == {"single": 5, "chain": 4, "dag": 3}
    assert len(tr) == 50 and sum(1 for e in tr if e["type"] == "single") == 10
    eval_sigs = {e["signature"] for e in ev if len(e["nodes"]) > 1}
    eval_reqs = {convert.norm_request(e["request"]) for e in ev}
    assert len(eval_sigs) == 7  # one eval episode per multi-node signature
    assert not {e["id"] for e in ev} & {e["id"] for e in tr}
    for e in tr:
        assert e["signature"] not in eval_sigs
        assert convert.norm_request(e["request"]) not in eval_reqs
    assert info["excluded_from_train"]["signature_in_eval"] > 0
    # deterministic
    ev2, tr2, _ = convert.split_domain(_synthetic_episodes(), "dailylifeapis")
    assert [e["id"] for e in ev] == [e["id"] for e in ev2] and [e["id"] for e in tr] == [e["id"] for e in tr2]


# ------------------------------------------------------------------------------ check_verdicts
def _fixture_episodes():
    e_hf = convert.make_episode(
        "huggingface", "100", "chain", "Make an image of 'a red fox' and classify it.",
        [{"agent": "media_generation", "skill": "text-to-image", "input": {"text": "a red fox"}},
         {"agent": "vision", "skill": "image-classification", "input": {"image": "<node-0>"}}], [[0, 1]], [])
    e_dl = convert.make_episode(
        "dailylifeapis", "200", "chain", "Book the Grand Hotel for 2023-05-01 and text 555-1234 'booked'.",
        [{"agent": "travel", "skill": "book_hotel", "input": {"date": "2023-05-01", "name": "Grand Hotel",
                                                              "purpose": "trip"}},
         {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "555-1234", "content": "booked"}}],
        [[0, 1]], ["extra_field:purpose"])
    e_single = convert.make_episode(
        "dailylifeapis", "300", "single", "Set an alarm for 6:30 AM.",
        [{"agent": "productivity", "skill": "set_alarm", "input": {"time": "6:30 AM"}}], [], [])
    return e_hf, e_dl, e_single


def _write(path: Path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_check_verdicts_accepts_a_valid_file(tmp_path, capsys):
    e_hf, e_dl, e_single = _fixture_episodes()
    shard = tmp_path / "shard-01.jsonl"
    _write(shard, [convert.compact_line(e, "eval") for e in (e_hf, e_dl, e_single)])
    verdicts = tmp_path / "v.jsonl"
    fixed_dl = [{"agent": "travel", "skill": "book_hotel", "input": {"date": "2023-05-01", "name": "Grand Hotel"}},
                {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "555-1234", "content": "booked"}}]
    _write(verdicts, [{"id": "hf-100", "verdict": "keep", "reason": "correct"},
                      {"id": "dl-200", "verdict": "fix", "reason": "remove purpose; no order stated",
                       "nodes": fixed_dl, "edges": []},
                      {"id": "dl-300", "verdict": "drop", "reason": "ambiguous"}])
    assert check_verdicts.main([str(shard), str(verdicts)]) == 0
    assert "0 problem(s)" in capsys.readouterr().out


def test_check_verdicts_reports_problems(tmp_path, capsys):
    e_hf, e_dl, e_single = _fixture_episodes()
    shard = tmp_path / "shard-02.jsonl"
    _write(shard, [convert.compact_line(e, "train") for e in (e_hf, e_dl, e_single)])
    verdicts = tmp_path / "v.jsonl"
    lines = [
        {"id": "hf-100", "verdict": "fix", "reason": "wrong",
         "nodes": [{"agent": "vision", "skill": "text-to-image", "input": {"text": "a red fox"}},
                   {"agent": "vision", "skill": "image-classification", "input": {"image": "<node-0>"}}],
         "edges": []},                                                         # wrong owner + edges != refs
        {"id": "dl-200", "verdict": "keep", "reason": "looks fine"},             # keep with an extra field
        {"id": "dl-200", "verdict": "drop", "reason": "dup"},                    # duplicate id
        {"id": "dl-999", "verdict": "drop", "reason": "?"},                      # unknown id
        {"id": "dl-300", "verdict": "maybe", "reason": ""},                      # bad verdict + empty reason
    ]
    _write(verdicts, lines)
    with verdicts.open("a") as f:
        f.write("{broken json\n")
    assert check_verdicts.main([str(shard), str(verdicts)]) == 1
    out = capsys.readouterr().out
    for needle in ("does not own skill", "edges must equal the references", "keep, but the episode is not valid",
                   "more than once", "unknown id", "verdict must be one of", "reason must be a non-empty",
                   "not valid JSON"):
        assert needle in out, needle


def test_graph_problems_cases():
    gp = convert.graph_problems
    ok = [{"agent": "media_generation", "skill": "text-to-image", "input": {"text": "a fox"}},
          {"agent": "vision", "skill": "image-classification", "input": {"image": "<node-0>"}}]
    assert gp("huggingface", ok, [[0, 1]]) == []
    assert any("cycle" in p for p in gp("dailylifeapis",
               [{"agent": "productivity", "skill": "take_note", "input": {}}] * 2, [[0, 1], [1, 0]]))
    assert any("out of range" in p for p in gp("dailylifeapis",
               [{"agent": "productivity", "skill": "take_note", "input": {}}], [[0, 3]]))
    assert any("points to itself" in p for p in gp("huggingface",
               [{"agent": "vision", "skill": "image-classification", "input": {"image": "<node-0>"}}], []))
    assert any("text field but node 0 outputs image" in p for p in gp("huggingface",
               [ok[0], {"agent": "text_generation", "skill": "summarization", "input": {"text": "<node-0>"}}], [[0, 1]]))
    assert any("exactly" in p for p in gp("huggingface",
               [ok[0], {"agent": "vision", "skill": "image-classification", "input": {"image": "see <node-0>"}}],
               [[0, 1]]))
    assert any("no result references" in p for p in gp("dailylifeapis",
               [{"agent": "productivity", "skill": "take_note", "input": {"content": "x"}},
                {"agent": "productivity", "skill": "take_note", "input": {"content": "<node-0>"}}], [[0, 1]]))


# -------------------------------------------------------------------------------- apply_audit
def test_apply_audit_on_a_tiny_fixture(tmp_path):
    e_hf, e_dl, e_single = _fixture_episodes()
    # train: one that a fix turns into the eval HF signature, one with an eval request, one plain, one unaudited
    t_sig = convert.make_episode(
        "huggingface", "400", "chain", "Generate a picture of a bridge and tell me what it shows.",
        [{"agent": "media_generation", "skill": "text-to-image", "input": {"text": "a bridge"}},
         {"agent": "vision", "skill": "image-to-text", "input": {"image": "<node-0>"}}], [[0, 1]], [])
    t_req = convert.make_episode(
        "dailylifeapis", "500", "single", "set an alarm for 6:30 am",
        [{"agent": "productivity", "skill": "set_alarm", "input": {"time": "6:30 am"}}], [], [])
    t_ok = convert.make_episode(
        "dailylifeapis", "600", "single", "Play 'Inception'.",
        [{"agent": "media", "skill": "play_movie_by_title", "input": {"title": "Inception"}}], [], [])
    t_unaudited = convert.make_episode(
        "dailylifeapis", "700", "single", "Take a note: milk.",
        [{"agent": "productivity", "skill": "take_note", "input": {"content": "milk"}}], [], [])
    cand = tmp_path / "candidates"
    cand.mkdir()
    for e in (e_hf, e_dl, e_single):
        e["split"] = "eval"
    for e in (t_sig, t_req, t_ok, t_unaudited):
        e["split"] = "train"
    convert.write_jsonl(cand / "eval.jsonl", [e_hf, e_dl, e_single])
    convert.write_jsonl(cand / "train_pool.jsonl", [t_sig, t_req, t_ok, t_unaudited])
    fixed_dl = [{"agent": "travel", "skill": "book_hotel", "input": {"date": "2023-05-01", "name": "Grand Hotel"}},
                {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "555-1234", "content": "booked"}}]
    p1 = tmp_path / "shard-01.verdicts.jsonl"
    _write(p1, [
        {"id": "hf-100", "verdict": "keep", "reason": "ok"},
        {"id": "dl-200", "verdict": "fix", "reason": "remove purpose", "nodes": fixed_dl, "edges": [[0, 1]]},
        {"id": "dl-300", "verdict": "keep", "reason": "ok"},
        {"id": "hf-400", "verdict": "fix", "reason": "classification was asked",
         "nodes": [{"agent": "vision", "skill": "image-classification", "input": {"image": "<node-1>"}},
                   {"agent": "media_generation", "skill": "text-to-image", "input": {"text": "a bridge"}}],
         "edges": [[1, 0]]},
        {"id": "dl-500", "verdict": "keep", "reason": "ok"},
        {"id": "dl-600", "verdict": "keep", "reason": "ok"},
    ])
    out, review = tmp_path / "data", tmp_path / "review"
    assert apply_audit.main(["--pass1", str(p1), "--candidates", str(cand), "--out-dir", str(out),
                             "--emit-review-shards", "2", "--review-dir", str(review)]) == 0
    ev = {e["id"]: e for e in convert.read_jsonl(out / "eval.jsonl")}
    tr = {e["id"]: e for e in convert.read_jsonl(out / "train.jsonl")}
    assert set(ev) == {"hf-100", "dl-200", "dl-300"}
    assert ev["dl-200"]["audit"] == {"verdict": "fix", "reason": "remove purpose", "by": "shard-01"}
    assert "purpose" not in ev["dl-200"]["nodes"][0]["input"]
    assert set(tr) == {"dl-600"}  # hf-400 leaks by signature, dl-500 by request, dl-700 unaudited
    assert set(ev["hf-100"]) == set(apply_audit.FINAL_KEYS)
    stats = json.loads((out / "stats.json").read_text())
    assert stats["removed_from_train_for_leakage"] == {"signature_in_eval": 1, "request_in_eval": 1}
    assert stats["merge"]["unaudited_train"] == 1
    assert stats["eval"]["dailylifeapis"]["by_verdict"] == {"fix": 1, "keep": 1}
    assert stats["eval"]["huggingface"]["node_count_histogram"] == {"2": 1}
    shards = sorted(review.glob("eval-review-*.jsonl"))
    assert [p.name for p in shards] == ["eval-review-1.jsonl", "eval-review-2.jsonl"]
    lines = [json.loads(x) for p in shards for x in p.read_text().splitlines()]
    assert sorted(x["id"] for x in lines) == ["dl-200", "dl-300", "hf-100"]
    assert all(set(x) >= {"id", "split", "domain", "request", "nodes", "edges", "skills", "all_skills"} for x in lines)

    # pass 2 on the review shards: drop one, fix one; check_verdicts accepts the review shard format
    r_shard = next(p for p in shards if "dl-200" in p.read_text())
    p2 = tmp_path / "eval-review-1.verdicts.jsonl"
    fixed2 = [dict(n) for n in fixed_dl]
    fixed2[1] = {"agent": "messaging", "skill": "send_sms", "input": {"phone_number": "555-1234", "content": "booked"}}
    _write(p2, [{"id": "dl-200", "verdict": "fix", "reason": "order not stated", "nodes": fixed2, "edges": []},
                {"id": "dl-300", "verdict": "drop", "reason": "duplicate of train"}])
    assert apply_audit.main(["--pass1", str(p1), "--pass2", str(p2), "--candidates", str(cand),
                             "--out-dir", str(out)]) == 0
    ev = {e["id"]: e for e in convert.read_jsonl(out / "eval.jsonl")}
    assert set(ev) == {"hf-100", "dl-200"}
    assert ev["dl-200"]["edges"] == [] and ev["dl-200"]["type"] == "dag"
    assert ev["dl-200"]["audit"]["review"] == {"verdict": "fix", "reason": "order not stated", "by": "eval-review-1"}
    assert ev["dl-200"]["signature"] == "dailylifeapis|book_hotel,send_sms|"
    tr = {e["id"] for e in convert.read_jsonl(out / "train.jsonl")}
    assert "dl-500" in tr  # its eval twin dl-300 was dropped in pass 2, so it no longer leaks
    assert r_shard.exists()

    # invalid verdicts stop the merge unless --skip-invalid
    bad = tmp_path / "shard-02.verdicts.jsonl"
    _write(bad, [{"id": "dl-700", "verdict": "keep", "reason": ""}])
    assert apply_audit.main(["--pass1", str(p1), str(bad), "--candidates", str(cand), "--out-dir", str(out)]) == 1
