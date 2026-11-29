"""The Event Collector and the evening scenario: what the cloud agents and LG Home Agent log for one
run (partners/partners/agent.py, request ids `<run>-<HHMM>[/<step>]`), read back per run."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support import DASHBOARD, HOME, bearer, config_with

from collector.events import AgentEvent
from collector.flows import combine
from collector.main import create_app

RUN = "evc0ffee"
AGENTS = {"workout": 9101, "diet": 9102, "health": 9103}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = config_with(tmp_path / "config", AGENTS)  # tokens t-workout, t-diet, t-health
    app = create_app(config, str(tmp_path / "events.sqlite"), watch_agents=False)
    with TestClient(app) as c:
        yield c


def line(agent: str, dir: str, rid: str, second: int) -> dict:
    return {"ts": f"2026-11-29T10:35:{second:02d}Z", "agent": agent, "dir": dir, "request_id": rid}


def post(client: TestClient, body: dict) -> None:
    token = "t-root" if body["agent"] == "root" else f"t-{body['agent']}"
    r = client.post("/events", json=body, headers=bearer(token))
    assert r.status_code == 201, r.text


def control(device: str, value=None) -> dict:
    action = {"device": device, "command": "SET" if value is not None else "TURN_ON"}
    return action | ({"value": value} if value is not None else {})


TV = control("input_boolean.living_tv")
CONTENT = control("input_select.living_tv_content", "walking")
MUSIC = control("input_select.living_music", "upbeat")


def answer(agent: str, rid: str, second: int, action: dict, ok: bool, code: str, **kw) -> dict:
    return line(agent, "in", rid, second) | {
        "from": kw.pop("frm", "workout"),
        "type": "device.control",
        "action": action,
        "accepted": ok,
        "reason_code": code,
    }


def test_the_answers_of_one_step_are_combined(client):
    rid = f"{RUN}-2000"
    for i, (action, ok) in enumerate([(TV, True), (CONTENT, True), (MUSIC, True)]):
        post(client, answer("root", rid, i, action, ok, "OK"))
    (flow,) = client.get("/flows", headers=DASHBOARD).json()
    assert (flow["requester"], flow["entry"]) == ("workout", "root")
    assert (flow["accepted"], flow["reason_code"]) == (True, "OK")


@pytest.mark.parametrize(
    "verdicts, expected",
    [
        ([(True, "OK"), (False, "SAFETY_POLICY"), (True, "OK")], (False, "PARTIAL")),
        ([(False, "SAFETY_POLICY"), (False, "NOT_OWNER")], (False, "SAFETY_POLICY")),
        ([(False, "PARTIAL"), (False, "SAFETY_POLICY")], (False, "PARTIAL")),
        ([(True, "OK")], (True, "OK")),
        ([(False, "UNAUTHORIZED")], (False, "UNAUTHORIZED")),
    ],
)
def test_combine(verdicts, expected):
    answers = [{"accepted": ok, "reason_code": code} for ok, code in verdicts]
    assert combine(answers) == expected


def test_only_the_entry_agents_answers_to_its_requester_count(client):
    rid = f"{RUN}-1930"
    post(client, answer("health", rid, 1, TV, False, "UNAUTHORIZED", frm="diet"))
    post(client, answer("root", rid, 2, TV, True, "OK", frm="diet"))
    post(client, answer("root", rid, 3, MUSIC, True, "OK", frm="diet"))
    (flow,) = client.get("/flows", headers=DASHBOARD).json()
    assert (flow["entry"], flow["accepted"], flow["reason_code"]) == ("root", True, "OK")


def test_flows_of_one_run(client):
    for rid in (f"{RUN}-1930", f"{RUN}-1935/ask", f"{RUN}-reset/diet", "evother-1930", "ev_c%"):
        post(client, line("root", "exec", rid, 1))
    flows = client.get("/flows", params={"prefix": f"{RUN}-"}, headers=DASHBOARD).json()
    assert sorted(f["flow"] for f in flows) == [f"{RUN}-1930", f"{RUN}-1935", f"{RUN}-reset"]
    # LIKE wildcards in a prefix are plain characters
    assert client.get("/flows", params={"prefix": "ev_"}, headers=DASHBOARD).json()[0]["flow"] == (
        "ev_c%"
    )
    assert client.get("/flows", params={"prefix": "ev%"}, headers=DASHBOARD).status_code == 422
    assert client.get("/flows", params={"prefix": "evx"}, headers=DASHBOARD).json() == []


def test_what_agents_exchange_with_people(client):
    rid = f"{RUN}-1935"
    post(client, line("workout", "rule", rid, 9) | {"rule": "scene=plan", "accepted": True})
    post(
        client,
        line("workout", "out", f"{rid}/propose", 1) | {"to": "user", "type": "user.proposal"},
    )
    decision = {"from": "user", "type": "user.decision", "accepted": True, "reason_code": "OK"}
    post(client, line("workout", "in", f"{rid}/accept", 20) | decision)
    post(client, line("diet", "out", f"{RUN}-1930", 1) | {"to": "user", "type": "user.message"})
    detail = client.get(f"/flows/{rid}", headers=DASHBOARD).json()
    assert [e.get("to") or e.get("from") for e in detail["events"]] == ["user", None, "user"]
    assert (detail["flow"]["requester"], detail["flow"]["entry"]) == ("workout", "workout")


@pytest.mark.parametrize(
    "value, stored",
    [
        (True, True),
        (26, 26),
        (26.5, 26.5),
        ("calm", "calm"),
        ("morning_tip", "morning_tip"),
        ("라면과 김밥", None),
        ("Calm", None),
        ("x" * 33, None),
        ({"glucose": 182}, None),
        ([1, 2], None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_action_values_are_plain(value, stored):
    event = AgentEvent.model_validate(
        {
            "ts": "2026-11-29T10:35:00Z",
            "agent": "root",
            "dir": "exec",
            "action": {"device": "input_select.living_music", "command": "SET", "value": value},
        }
    )
    assert event.action.value == stored


def test_a_free_text_value_is_dropped_not_refused(client):
    body = line("root", "exec", f"{RUN}-2130", 1) | {
        "action": {"device": "input_select.living_music", "command": "SET", "value": "혈당 182"}
    }
    r = client.post("/events", json=body, headers=HOME)
    assert r.status_code == 201
    (stored,) = client.get("/events", headers=DASHBOARD).json()
    assert stored["action"] == {"device": "input_select.living_music", "command": "SET"}
