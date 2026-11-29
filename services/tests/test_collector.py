import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from support import DASHBOARD, ENV, HOME, bearer, config_with, token_of

import collector.main
from collector.events import TEXT_LIMIT
from collector.main import create_app
from common.hub import Hub
from homeconfig import HomeConfig, load_config

# Who logs in these tests: LG Home Agent (root), asked by the cloud health agent, and two room
# agents it passes requests to (the planned room agents, or Studio agents the Hub gave devices to).
# Only root is in config/agents.yaml; the room agents are added to a temporary copy.
AGENTS = {"bedroom": 19160, "living": 19280}
BEDROOM, LIVING = token_of("bedroom"), token_of("living")


def config(tmp_path: Path) -> HomeConfig:
    return config_with(tmp_path / "config", AGENTS)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(config(tmp_path), str(tmp_path / "events.sqlite"), watch_agents=False)
    with TestClient(app) as c:
        yield c


AC_TEMP = {"device": "input_number.bedroom_ac_temperature", "command": "SET", "value": 26}


def received(**kw) -> dict:
    """The bedroom agent's log line (agents/home-a2a-plugin/src/agent.ts `log()`) for a request
    LG Home Agent passed on for the health agent."""
    return {
        "ts": "2026-11-29T13:30:00.123Z",
        "agent": "bedroom",
        "dir": "in",
        "from": "root",
        "type": "device.control",
        "request_id": "evc0ffee-2230",
        "on_behalf_of": "health",
        "action": AC_TEMP,
        "accepted": True,
        "reason_code": "OK",
        "message": "SET input_number.bedroom_ac_temperature=26",
        **kw,
    }


def post(client: TestClient, headers, body: dict) -> httpx.Response:
    return client.post("/events", json=body, headers=headers)


def events(client: TestClient) -> list[dict]:
    return client.get("/events", headers=DASHBOARD).json()


def test_requires_token(client):
    assert client.get("/health").status_code == 200
    assert client.post("/events", json=received()).status_code == 401
    assert post(client, bearer("nope"), received()).status_code == 401
    assert client.get("/events").status_code == 401


def test_stores_the_agents_own_log_line(client):
    before = datetime.now(UTC)
    assert post(client, BEDROOM, received()).json() == {"id": 1}
    (stored,) = events(client)
    received_at = datetime.fromisoformat(stored.pop("received_at"))  # the Collector's own clock
    assert before <= received_at <= datetime.now(UTC)
    assert stored == {
        "id": 1,
        "flow": "evc0ffee-2230",
        **received(ts="2026-11-29T13:30:00.123000Z"),
    }


LINES = [
    {
        "dir": "out",
        "to": "bedroom",
        "type": "device.control",
        "request_id": "evc0ffee-2230",
        "action": AC_TEMP,
    },
    {
        "dir": "out-result",
        "to": "living",
        "type": "device.control",
        "accepted": False,
        "reason_code": "SAFETY_POLICY",
    },
    {"dir": "out-error", "to": "living", "type": "device.control", "error": "fetch failed"},
    {
        "dir": "exec",
        "action": {"device": "input_select.living_music", "command": "SET", "value": "calm"},
        "accepted": True,
        "reason_code": "OK",
    },
    {
        "dir": "rule",
        "rule": 'stress="high"',
        "action": {"macro": "energy_saving"},
        "accepted": False,
        "reason_code": "PARTIAL",
    },
    {
        "dir": "in",
        "from": "?",  # unknown bearer token
        "type": "context.query",
        "fields": ["glucose_trend"],
        "accepted": False,
        "reason_code": "UNAUTHORIZED",
    },
]


@pytest.mark.parametrize("line", LINES)
def test_every_kind_of_log_line(client, line):
    body = {"ts": "2026-11-29T13:30:00Z", "agent": "root", **line}
    assert post(client, HOME, body).status_code == 201


def test_unknown_fields_are_dropped(client):
    # A future log field must never carry raw personal data into the audit log.
    post(client, BEDROOM, received(data={"glucose_mg_dl": 182, "meal": "라면, 김밥"}, extra=1))
    (stored,) = events(client)
    assert "data" not in stored and "extra" not in stored


def test_long_text_is_cut(client):
    post(client, BEDROOM, received(message="x" * 1000))
    assert len(events(client)[0]["message"]) == TEXT_LIMIT


def test_agent_must_report_as_itself(client):
    assert post(client, HOME, received()).status_code == 403


def test_dashboard_cannot_post(client):
    assert post(client, DASHBOARD, received(agent="dashboard")).status_code == 403


@pytest.mark.parametrize(
    "bad",
    [
        {"dir": "sideways"},
        {"from": None},  # `in` needs from
        {"dir": "out"},  # `out` needs to
        {"ts": "2026-11-29T13:30:00"},  # naive datetime
        {"reason_code": "ok"},
        {"accepted": "maybe"},
        {"fields": "glucose_trend"},
    ],
)
def test_invalid_event_rejected(client, bad):
    assert post(client, BEDROOM, received(**bad)).status_code == 422


def test_get_pages_and_is_operator_only(client):
    for i in range(5):
        post(client, BEDROOM, received(request_id=f"r{i}"))
    assert client.get("/events", headers=BEDROOM).status_code == 403

    page = client.get("/events", params={"limit": 2}, headers=DASHBOARD).json()
    assert [e["id"] for e in page] == [1, 2]
    page = client.get("/events", params={"after_id": 2, "limit": 2}, headers=DASHBOARD).json()
    assert [(e["id"], e["request_id"]) for e in page] == [(3, "r2"), (4, "r3")]
    too_big = client.get("/events", params={"limit": 501}, headers=DASHBOARD)
    assert too_big.status_code == 422


def test_websocket_snapshot_then_live(client, monkeypatch):
    monkeypatch.setattr(collector.main, "SNAPSHOT_SIZE", 2)
    for i in range(3):
        post(client, BEDROOM, received(request_id=f"r{i}"))

    with client.websocket_connect("/ws?token=t-dashboard") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        assert [e["id"] for e in snap["events"]] == [2, 3]

        post(client, HOME, {"ts": "2026-11-29T13:30:00Z", "agent": "root", "dir": "exec"})
        msg = ws.receive_json()
        assert msg["type"] == "event"
        assert (msg["event"]["id"], msg["event"]["dir"]) == (4, "exec")
        assert "to" not in msg["event"]  # unset fields are left out


@pytest.mark.parametrize("query", ["", "?token=t-root", "?token=nope"])
def test_websocket_is_operator_only(client, query):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/ws{query}") as ws:
            ws.receive_json()
    assert exc.value.code == 1008


async def test_hub_drops_subscriber_that_falls_behind():
    hub = Hub(queue_size=2)
    queue = hub.subscribe()
    for i in range(3):
        hub.publish({"id": i})
    assert queue.qsize() == 1 and queue.get_nowait() is None
    hub.publish({"id": 9})
    assert queue.empty()


# --- flows: one request followed across agents -----------------------------------------------


def line(agent: str, dir: str, rid: str | None, at: int, **kw) -> dict:
    body = {"ts": f"2026-11-29T13:30:{at:02d}Z", "agent": agent, "dir": dir, **kw}
    return body | ({"request_id": rid} if rid else {})


TOKENS = {"root": HOME, "bedroom": BEDROOM, "living": LIVING}
SAVE = {"command": "ENERGY_SAVING"}
BEDTIME = "evc0ffee-2230"
SAVING = "evc0ffee-2300"

# What the agents log, in order, for three requests (agents/home-a2a-plugin/src/agent.ts):
SCENARIO = [
    # The health agent asks LG Home Agent for the bedroom temperature; it passes the request to
    # the bedroom agent, which runs it.
    line("root", "out", BEDTIME, 1, to="bedroom", type="device.control", action=AC_TEMP),
    line("bedroom", "exec", BEDTIME, 2, action=AC_TEMP, accepted=True, reason_code="OK"),
    line(
        "bedroom",
        "in",
        BEDTIME,
        2,
        **{"from": "root"},
        type="device.control",
        on_behalf_of="health",
        action=AC_TEMP,
        accepted=True,
        reason_code="OK",
    ),
    line(
        "root",
        "out-result",
        BEDTIME,
        3,
        to="bedroom",
        type="device.control",
        accepted=True,
        reason_code="OK",
    ),
    line(
        "root",
        "in",
        BEDTIME,
        3,
        **{"from": "health"},
        type="device.control",
        action=AC_TEMP,
        accepted=True,
        reason_code="OK",
    ),
    # Context updates without a request_id belong to no flow.
    line("bedroom", "in", None, 4, **{"from": "health"}, type="context.update", accepted=True),
    # Energy saving: each room agent gets `<id>/<room>`; the living room keeps its TV on.
    line(
        "living",
        "in",
        f"{SAVING}/living",
        5,
        **{"from": "root"},
        type="device.control",
        action=SAVE,
        accepted=False,
        reason_code="PARTIAL",
    ),
    line(
        "bedroom",
        "in",
        f"{SAVING}/bedroom",
        5,
        **{"from": "root"},
        type="device.control",
        action=SAVE,
        accepted=True,
        reason_code="OK",
    ),
    line(
        "root",
        "in",
        SAVING,
        6,
        **{"from": "health"},
        type="device.control",
        action=SAVE,
        accepted=False,
        reason_code="PARTIAL",
    ),
    # A rule the bedroom agent fired by itself.
    line("bedroom", "exec", "r-3", 7, action=AC_TEMP, accepted=True, reason_code="OK"),
    line(
        "bedroom",
        "rule",
        "r-3",
        7,
        rule='body_state="rest"',
        action=AC_TEMP,
        accepted=True,
        reason_code="OK",
    ),
]


def play(client: TestClient) -> None:
    for body in SCENARIO:
        assert post(client, TOKENS[body["agent"]], body).status_code == 201


def test_flows_follow_requests_across_agents(client):
    play(client)
    flows = client.get("/flows", headers=DASHBOARD).json()
    assert [f["flow"] for f in flows] == ["r-3", SAVING, BEDTIME]  # most recent first
    rule, saving, delegated = flows

    assert delegated["requester"] == "health" and delegated["entry"] == "root"
    assert delegated["agents"] == ["root", "bedroom"]
    assert (delegated["events"], delegated["accepted"], delegated["reason_code"]) == (5, True, "OK")
    assert delegated["action"]["device"] == "input_number.bedroom_ac_temperature"
    assert delegated["started_at"] == "2026-11-29T13:30:01Z"

    assert (saving["requester"], saving["entry"]) == ("health", "root")
    assert saving["agents"] == ["living", "bedroom", "root"]
    assert (saving["accepted"], saving["reason_code"]) == (False, "PARTIAL")

    assert (rule["requester"], rule["entry"], rule["accepted"]) == ("bedroom", "bedroom", True)

    assert len(client.get("/flows", params={"limit": 1}, headers=DASHBOARD).json()) == 1


def test_flow_detail_and_events_carry_their_flow(client):
    play(client)
    detail = client.get(f"/flows/{SAVING}", headers=DASHBOARD).json()
    assert detail["flow"]["flow"] == SAVING
    request_ids = [e["request_id"] for e in detail["events"]]
    assert request_ids == [f"{SAVING}/living", f"{SAVING}/bedroom", SAVING]
    assert client.get("/flows/nope", headers=DASHBOARD).status_code == 404
    flows_of = {e["id"]: e.get("flow") for e in events(client)}
    assert flows_of[6] is None and flows_of[7] == SAVING


def test_flows_are_operator_only(client):
    assert client.get("/flows", headers=BEDROOM).status_code == 403
    assert client.get(f"/flows/{BEDTIME}", headers=BEDROOM).status_code == 403
    assert client.get("/flows").status_code == 401


def test_old_database_gets_flows(tmp_path):
    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db)  # schema before flows existed
    with conn:
        conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, json TEXT)")
        for body in SCENARIO[:5]:
            conn.execute("INSERT INTO events (json) VALUES (?)", (json.dumps(body),))
    conn.close()
    with TestClient(create_app(config(tmp_path), str(db), watch_agents=False)) as c:
        (flow,) = c.get("/flows", headers=DASHBOARD).json()
        assert (flow["flow"], flow["events"], flow["requester"]) == (BEDTIME, 5, "health")
        old = events(c)
        assert all("received_at" not in e for e in old)  # arrival time was never recorded
        assert post(c, BEDROOM, received()).status_code == 201
        assert "received_at" in events(c)[-1]


def test_flow_follows_event_time_not_arrival(client):
    # Agents post concurrently, so lines can arrive out of order: here root's final answer and
    # the bedroom agent's execution arrive before the bedroom agent's own answer.
    at = {2: "13:30:02.500", 3: "13:30:03.100", 4: "13:30:03.900"}  # real lines have ms
    timed = [b | {"ts": f"2026-11-29T{at[i]}Z"} if i in at else b for i, b in enumerate(SCENARIO)]
    late = [timed[4], timed[0], timed[2], timed[3], timed[1]]
    for body in late:
        assert post(client, TOKENS[body["agent"]], body).status_code == 201
    detail = client.get(f"/flows/{BEDTIME}", headers=DASHBOARD).json()
    order = [(e["agent"], e["dir"]) for e in detail["events"]]
    assert order == [
        ("root", "out"),
        ("bedroom", "exec"),
        ("bedroom", "in"),
        ("root", "out-result"),
        ("root", "in"),
    ]
    summary = detail["flow"]
    assert (summary["requester"], summary["entry"]) == ("health", "root")
    assert (summary["first_id"], summary["last_id"]) == (1, 5)
    assert summary["started_at"] == "2026-11-29T13:30:01Z"


def test_collector_cors_only_for_configured_origins(tmp_path):
    env = {**ENV, "CORS_ORIGINS": "http://localhost:5173"}
    app = create_app(load_config(env=env), str(tmp_path / "e.sqlite"), watch_agents=False)
    with TestClient(app) as c:
        r = c.get("/flows", headers={**DASHBOARD, "Origin": "http://localhost:5173"})
        assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
        r = c.get("/flows", headers={**DASHBOARD, "Origin": "http://evil.test"})
        assert "access-control-allow-origin" not in r.headers
