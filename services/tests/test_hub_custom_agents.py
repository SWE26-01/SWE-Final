"""Agents attached to the home by their address (main.py `to_home`): the home's runner reads the
card and keeps them (agents/runner custom.ts); the Hub only passes the person's request on, with
the runtime token, and stores nothing of it."""

import json

import httpx
from support import RUNTIME, USER
from test_hub_router import Agents, hub_with

from common import edge
from common.edge import EdgeGuard

DESKTOP = {
    "id": "custom-desktop",
    "name": "Desktop",
    "description": "My PC",
    "skills": [],
    "card_url": "http://192.168.0.12:9200/.well-known/agent-card.json",
    "a2a_url": "http://192.168.0.12:9200/a2a/v1",
    "attached_at": "2026-12-02T09:00:00Z",
}


class Home:
    """The home's runner: its /custom-agents routes, and /chat for anything else."""

    def __init__(self) -> None:
        self.kept: dict[str, dict] = {}
        self.calls: list[tuple[str, str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append((method, path, request.headers.get("authorization")))
        if path == "/custom-agents" and method == "GET":
            return httpx.Response(200, json={"agents": list(self.kept.values())})
        if path == "/custom-agents" and method == "POST":
            if "169.254" in json.loads(request.content)["url"]:
                return httpx.Response(422, json={"error": "the home does not read this address"})
            self.kept[DESKTOP["id"]] = DESKTOP
            return httpx.Response(201, json=DESKTOP)
        if path.startswith("/custom-agents/") and method == "DELETE":
            agent_id = path.rsplit("/", 1)[1]
            if self.kept.pop(agent_id, None) is None:
                return httpx.Response(404, json={"error": "no such custom agent"})
            return httpx.Response(200, json={"id": agent_id, "detached": True})
        return httpx.Response(200, json={"reply": "네"})


def test_the_home_keeps_them_and_the_hub_only_passes_the_request_on():
    home = Home()
    with hub_with(Agents(), None, home) as hub:
        assert hub.get("/home/custom-agents").status_code == 401  # a person's, after login
        r = hub.post("/home/custom-agents", json={"url": "http://192.168.0.12:9200"}, headers=USER)
        assert r.status_code == 201, r.text
        assert r.json()["id"] == "custom-desktop"
        assert home.calls[-1] == ("POST", "/custom-agents", RUNTIME["Authorization"])
        listed = hub.get("/home/custom-agents", headers=USER).json()["agents"]
        assert [a["id"] for a in listed] == ["custom-desktop"]
        # not the Hub's: no registration, not in its catalog
        assert "custom-desktop" not in [a["id"] for a in hub.get("/agents", headers=USER).json()]
        assert hub.get("/agents/custom-desktop", headers=USER).status_code == 404

        refused = hub.post(
            "/home/custom-agents", json={"url": "http://169.254.169.254"}, headers=USER
        )
        assert refused.status_code == 422
        assert refused.json()["detail"]["reason_code"] == "CUSTOM_AGENT_REFUSED"
        assert refused.json()["detail"]["message"] == "the home does not read this address"
        blank = hub.post("/home/custom-agents", json={"url": ""}, headers=USER)
        assert blank.status_code == 422  # checked before the home is asked

        assert hub.delete("/home/custom-agents/custom-desktop", headers=USER).status_code == 200
        gone = hub.delete("/home/custom-agents/custom-desktop", headers=USER)
        assert gone.status_code == 404 and gone.json()["detail"]["reason_code"] == "UNKNOWN_AGENT"
        assert hub.delete("/home/custom-agents/root", headers=USER).status_code == 422


def test_when_the_home_cannot_be_reached():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with hub_with(Agents(), None, down) as hub:
        r = hub.get("/home/custom-agents", headers=USER)
    assert r.status_code == 502 and r.json()["detail"]["reason_code"] == "HOME_UNREACHABLE"


def test_the_edge_lets_the_screens_reach_them():
    guard = EdgeGuard(None, edge.HUB)
    assert guard.allows("GET", "/home/custom-agents")
    assert guard.allows("POST", "/home/custom-agents")
    assert guard.allows("DELETE", "/home/custom-agents/custom-desktop")
    assert not guard.allows("DELETE", "/home/custom-agents/root")
    assert not guard.allows("PUT", "/home/custom-agents")
