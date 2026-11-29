import logging
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from support import DASHBOARD, ENV, HOME, PARTNERS, config_with

from collector.agents import AgentWatcher
from collector.main import create_app
from common.logs import HideTokens, hide_token
from homeconfig import load_config

ROOT_DEVICES = list(load_config(env=ENV).devices)


def card(tags: list[str]) -> dict:
    """Standard Agent Card: role, devices and fields are skill tags (no extension)."""
    return {"name": "x", "skills": [{"id": "device.control", "name": "c", "tags": tags}]}


class FakeAgents:
    """Agent Card endpoints by port (LG Home Agent and the cloud agents); agents in `down` refuse
    connections."""

    PORTS = {19040: "root", **{port: agent for agent, port in PARTNERS.items()}}

    def __init__(self) -> None:
        self.down = {"health"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        agent = self.PORTS[request.url.port]
        if agent in self.down:
            raise httpx.ConnectError("refused")
        if agent == "root":
            return httpx.Response(200, json=card(["home", *(f"device:{d}" for d in ROOT_DEVICES)]))
        return httpx.Response(200, json=card(["external", f"field:{agent}_state"]))


@pytest.fixture
def config(tmp_path: Path):
    """LG Home Agent plus the three cloud agents as config agents, to watch several at once."""
    return config_with(tmp_path / "config", PARTNERS)


async def test_watcher_reports_up_down_and_changes(config):
    agents = FakeAgents()
    calls = []
    watcher = AgentWatcher(config.agents(), lambda: calls.append(1), httpx.MockTransport(agents))
    assert await watcher.check_once() is True  # first check: three agents came up
    root, health = watcher.statuses["root"], watcher.statuses["health"]
    assert (root.online, root.role, root.space) == (True, "home", None)
    assert root.owned_devices == ROOT_DEVICES
    assert watcher.statuses["diet"].provided_fields == ["diet_state"]
    assert (health.online, health.checked_at is not None) == (False, True)

    assert await watcher.check_once() is False  # nothing changed but the check time
    agents.down = {"root"}
    assert await watcher.check_once() is True
    assert watcher.statuses["health"].online and not watcher.statuses["root"].online


async def test_the_home_alone_is_watched():
    agents = FakeAgents()
    watcher = AgentWatcher(load_config(env=ENV).agents(), lambda: None, httpx.MockTransport(agents))
    assert await watcher.check_once() is True
    assert list(watcher.statuses) == ["root"] and watcher.statuses["root"].online


def wait_for_first_check(client: TestClient) -> list[dict]:
    for _ in range(50):
        agents = client.get("/agents", headers=DASHBOARD).json()
        if all(a["checked_at"] for a in agents):
            return agents
        time.sleep(0.05)
    raise AssertionError("agents were never checked")


@pytest.fixture
def client(tmp_path: Path, config):
    app = create_app(
        config,
        str(tmp_path / "events.sqlite"),
        agent_transport=httpx.MockTransport(FakeAgents()),
    )
    with TestClient(app) as c:
        yield c


def test_agents_endpoint_and_snapshot(client):
    agents = wait_for_first_check(client)
    assert [a["id"] for a in agents] == ["root", "workout", "diet", "health"]
    assert {a["id"]: a["online"] for a in agents}["health"] is False

    event = {"ts": "2026-11-29T10:30:00Z", "agent": "root", "dir": "exec", "accepted": True}
    assert client.post("/events", json=event, headers=HOME).status_code == 201
    root = next(a for a in client.get("/agents", headers=DASHBOARD).json() if a["id"] == "root")
    assert (root["events"], root["last_event_at"]) == (1, "2026-11-29T10:30:00Z")

    with client.websocket_connect("/ws?token=t-dashboard") as ws:
        snapshot = ws.receive_json()
        offline = [a["id"] for a in snapshot["agents"] if not a["online"]]
        assert (len(snapshot["agents"]), offline) == (4, ["health"])

    assert client.get("/agents", headers=HOME).status_code == 403


def test_agents_host_for_services_in_docker():
    env = {**ENV, "AGENTS_HOST": "host.docker.internal"}
    urls = {a.id: a.url for a in load_config(env=env).agents()}
    assert urls["root"] == "http://host.docker.internal:19040/plugins/a2a"
    assert {a.id: a.url for a in load_config(env=ENV).agents()}["root"].startswith(
        "http://127.0.0.1"
    )


def test_tokens_are_hidden_in_server_logs():
    line = '"WebSocket /ws?token=abc123" [accepted]'
    assert hide_token(line) == '"WebSocket /ws?token=***" [accepted]'
    assert hide_token("/flows?limit=5&token=abc&x=1") == "/flows?limit=5&token=***&x=1"
    args = ("1.2.3.4", "/ws?token=s3cret")
    fmt = '%s - "WebSocket %s"'
    record = logging.LogRecord("uvicorn.error", logging.INFO, "", 0, fmt, args, None)
    HideTokens().filter(record)
    assert "s3cret" not in record.getMessage()
