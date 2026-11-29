"""The Event Collector with the Agent Hub (COLLECTOR_HUB_URL): agents connected in the Hub post
events with their Hub-issued token and are watched while they stay connected."""

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from support import DASHBOARD, ENV, bearer

from collector.agents import AgentWatcher
from collector.main import create_app
from common.hublink import HubLink
from homeconfig import load_config

WORKOUT_URL = "http://127.0.0.1:9101"  # the cloud workout agent (docs/evening-scenario.md)


class FakeHub:
    def __init__(self) -> None:
        self.peers = {"root": "http://127.0.0.1:19040/plugins/a2a", "workout": WORKOUT_URL}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/runtime/peers":
            return httpx.Response(200, json=self.peers)
        if request.url.path == "/tokens/verify":
            active = json.loads(request.content)["token"] == "hub-workout"
            return httpx.Response(200, json={"active": active, "agent_id": "workout"})
        return httpx.Response(404)


def link(hub: FakeHub) -> HubLink:
    return HubLink("http://hub", "t-runtime", ttl=0, transport=httpx.MockTransport(hub))


def event(agent: str) -> dict:
    return {"ts": "2026-11-29T10:50:00Z", "agent": agent, "dir": "out", "to": "root"}


def test_a_hub_connected_agent_posts_its_own_events(tmp_path: Path):
    app = create_app(
        load_config(env=ENV),
        str(tmp_path / "e.sqlite"),
        watch_agents=False,
        hub_link_=link(FakeHub()),
    )
    with TestClient(app) as c:
        workout = bearer("hub-workout")
        assert c.post("/events", json=event("workout"), headers=workout).status_code == 201
        spoof = c.post("/events", json=event("root"), headers=workout)
        assert spoof.status_code == 403
        assert (
            c.post("/events", json=event("workout"), headers=bearer("revoked")).status_code == 401
        )
        assert [e["agent"] for e in c.get("/events", headers=DASHBOARD).json()] == ["workout"]


async def test_the_watcher_follows_hub_connections():
    hub = FakeHub()
    seen = []

    def agents(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        tags = ["external", "field:plan_today", "field:session_state"]
        return httpx.Response(200, json={"skills": [{"id": "workout.plan", "tags": tags}]})

    config = load_config(env=ENV)
    watcher = AgentWatcher(
        config.agents(),
        lambda: None,
        httpx.MockTransport(agents),
        hub=link(hub),
        agents_host="agents",
    )
    assert await watcher.check_once() is True
    workout = watcher.statuses["workout"]
    assert workout.online and workout.role == "external"
    assert workout.provided_fields == ["plan_today", "session_state"]
    assert "http://agents:9101/.well-known/agent-card.json" in seen

    del hub.peers["workout"]  # disconnected in the Hub
    assert await watcher.check_once() is True
    assert "workout" not in watcher.statuses and "root" in watcher.statuses
