"""The cloud edge (common/edge.py): requests CloudFront forwards (`X-Swe-Edge: 1`) reach only the
allowed routes of each service; requests inside the cloud network are not limited by it."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from support import DASHBOARD, ENV, HOME, RUNTIME, STUDIO, USER

from agenthub.main import create_app as create_hub
from collector.main import create_app as create_collector
from common import edge
from common.edge import EdgeGuard
from gateway.main import create_app as create_gateway
from homeconfig import load_config
from studio.filler import RuleFiller
from studio.hubclient import HubClient
from studio.main import create_app as create_studio

CONFIG = load_config(env=ENV)
EDGE = {"X-Swe-Edge": "1"}


def outside(headers: dict[str, str]) -> dict[str, str]:
    return {**headers, **EDGE}


@pytest.mark.parametrize(
    "rules, method, path, allowed",
    [
        (edge.HUB, "GET", "/health", True),
        (edge.HUB, "POST", "/auth/signup", True),
        (edge.HUB, "GET", "/agents/workout/activity", True),
        (edge.HUB, "POST", "/agents/workout/chat", True),
        (edge.HUB, "POST", "/agents/root/route", True),
        (edge.HUB, "POST", "/agents/workout/route", False),
        (edge.HUB, "DELETE", "/connections/0a1b2c", True),
        (edge.HUB, "PUT", "/connections/0a1b2c/settings", True),
        (edge.HUB, "GET", "/connections/0a1b2c/oauth/google/token", True),
        (edge.HUB, "POST", "/oauth/google/callback", True),
        (edge.HUB, "GET", "/oauth/google/setup", True),
        (edge.HUB, "POST", "/auth/kakao/start", True),
        (edge.HUB, "POST", "/auth/kakao/callback", True),
        (edge.HUB, "GET", "/auth/kakao/start", False),
        (edge.HUB, "PUT", "/oauth/google/setup", True),
        (edge.HUB, "DELETE", "/oauth/google/setup", False),
        (edge.HUB, "GET", "/turns/0123abcd-ef", True),  # the screen asks who is talking
        (edge.HUB, "GET", "/turns/0123abcd-ef/cards", False),  # LG Home Agent, inside the cloud
        (edge.HUB, "POST", "/turns/0123abcd-ef/ask", False),
        (edge.HUB, "POST", "/inbox/0a1b2c/accept", True),
        (edge.HUB, "POST", "/scenarios/evening/play", True),
        (edge.HUB, "GET", "/runtime/acl/workout", True),
        (edge.HUB, "GET", "/audit", False),
        (edge.HUB, "POST", "/agents", False),  # Studio's registration stays inside
        (edge.HUB, "DELETE", "/connections/0a1b2c/settings", False),
        (edge.HUB, "GET", "/docs", False),
        (edge.HUB, "GET", "/openapi.json", False),
        (edge.HUB, "GET", "/agents/Root", False),
        (edge.HUB, "GET", "/agents/../audit", False),
        (edge.HUB, "GET", "/inbox/", False),
        (edge.STUDIO, "GET", "/drafts/0a1b/files", True),
        (edge.STUDIO, "POST", "/drafts/0a1b/approve", True),
        (edge.STUDIO, "GET", "/health", True),
        (edge.STUDIO, "GET", "/templates", False),
        (edge.STUDIO, "POST", "/harness/check", False),
        (edge.COLLECTOR, "POST", "/events", True),
        (edge.COLLECTOR, "GET", "/flows/evc0ffee-1930", True),
        (edge.COLLECTOR, "GET", "/events", False),
        (edge.COLLECTOR, "WEBSOCKET", "/ws", False),
        (edge.GATEWAY, "GET", "/devices", True),
        (edge.GATEWAY, "POST", "/api/services/input_boolean/turn_on", False),
        (edge.GATEWAY, "GET", "/api/states/input_boolean.living_tv", False),
    ],
)
def test_allowlists(rules, method, path, allowed):
    assert EdgeGuard(None, rules).allows(method, path) is allowed


@pytest.fixture
def hub():
    with TestClient(create_hub(CONFIG, "sqlite://", sync_cards=False)) as c:
        yield c


def test_the_hub_from_outside(hub):
    assert hub.get("/health", headers=EDGE).status_code == 200
    assert hub.get("/agents", headers=outside(USER)).status_code == 200
    assert hub.get("/ownership", headers=outside(HOME)).status_code == 200
    r = hub.post("/tokens/verify", json={"token": "x"}, headers=outside(RUNTIME))
    assert r.status_code == 200
    for path in ("/audit", "/docs", "/openapi.json"):
        r = hub.get(path, headers=outside(USER))
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path
    assert hub.post("/agents", json={}, headers=outside(STUDIO)).status_code == 404
    assert hub.get("/audit", headers=USER).status_code == 200  # inside: as before
    assert hub.get("/audit", headers={**USER, "x-swe-edge": "0"}).status_code == 404


def test_the_edge_keeps_no_answer(hub):
    """CloudFront keeps a 404 for 10 s unless told not to: a screen that asked for a chat turn a
    moment before it opened would see "unknown" for 10 s (docs: CloudFront error caching)."""
    r = hub.get("/turns/0123abcd-ef", headers=outside(USER))
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
    assert hub.get("/agents", headers=outside(USER)).headers["cache-control"] == "no-store"
    denied = hub.get("/audit", headers=outside(USER))
    assert denied.status_code == 404 and denied.headers["cache-control"] == "no-store"
    assert "cache-control" not in hub.get("/agents", headers=USER).headers  # inside: as before


def test_the_collector_and_the_gateway_from_outside(tmp_path: Path):
    app = create_collector(CONFIG, str(tmp_path / "e.sqlite"), watch_agents=False)
    with TestClient(app) as c:
        assert c.get("/events", headers=outside(DASHBOARD)).status_code == 404
        assert c.get("/flows", headers=outside(DASHBOARD)).status_code == 200
        event = {"ts": "2026-11-29T10:30:00Z", "agent": "root", "dir": "exec"}
        assert c.post("/events", json=event, headers=outside(HOME)).status_code == 201
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws?token=t-dashboard", headers=EDGE) as ws:
                ws.receive_json()
    with TestClient(create_gateway(CONFIG)) as g:
        assert g.get("/devices", headers=outside(DASHBOARD)).status_code == 200
        on = {"entity_id": "input_boolean.living_tv"}
        path = "/api/services/input_boolean/turn_on"
        assert g.post(path, json=on, headers=outside(HOME)).status_code == 404
        assert g.post(path, json=on, headers=HOME).status_code == 200  # the home's own agent


def test_studio_from_outside(hub, tmp_path: Path):
    as_studio = HubClient(TestClient(hub.app, headers=STUDIO))
    app = create_studio(CONFIG, RuleFiller(CONFIG), as_studio, "sqlite://", tmp_path / "gen")
    with TestClient(app) as studio:
        assert studio.get("/health", headers=EDGE).status_code == 200
        assert studio.get("/drafts", headers=outside(USER)).status_code == 200
        assert studio.get("/templates", headers=outside(USER)).status_code == 404
        r = studio.post("/harness/check", json={"text": "hi"}, headers=outside(USER))
        assert r.status_code == 404
