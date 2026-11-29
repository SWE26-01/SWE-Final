"""The Gateway with the Agent Hub in charge (GATEWAY_HUB_URL): Hub-issued tokens and the Hub's
current device owners decide, and a Hub that cannot be reached means no commands."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from support import DASHBOARD, ENV, HOME, bearer

from common.hublink import HubLink
from gateway.main import create_app
from homeconfig import load_config

SCENE = "input_select.living_light_scene"
LIGHT = "input_boolean.living_light"
TEMP = "input_number.bedroom_ac_temperature"
SCENE_AGENT = bearer("hub-issued-scene")  # a Studio agent the user handed the light scene to
HEALTH = bearer("hub-issued-health")  # the cloud health agent, connected in the Hub


class FakeHub:
    """Hub answers: LG Home Agent (root) handed the living-room light scene to a Studio agent;
    the health agent is connected but owns nothing."""

    def __init__(self) -> None:
        self.owners = {LIGHT: "root", SCENE: "living-scene-ab12", TEMP: "root"}
        self.tokens = {"hub-issued-scene": "living-scene-ab12", "hub-issued-health": "health"}
        self.down = False
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("refused")
        assert request.headers["authorization"] == "Bearer t-runtime"
        if request.url.path == "/ownership":
            return httpx.Response(200, json=self.owners)
        if request.url.path == "/tokens/verify":
            agent = self.tokens.get(json.loads(request.content)["token"])
            return httpx.Response(200, json={"active": agent is not None, "agent_id": agent})
        return httpx.Response(404)


@pytest.fixture
def hub() -> FakeHub:
    return FakeHub()


@pytest.fixture
def client(hub):
    link = HubLink("http://hub", "t-runtime", ttl=0, transport=httpx.MockTransport(hub))
    with TestClient(create_app(load_config(env=ENV), link)) as c:
        yield c


def select(client: TestClient, headers, option: str) -> httpx.Response:
    body = {"entity_id": SCENE, "option": option}
    return client.post("/api/services/input_select/select_option", json=body, headers=headers)


def test_the_connected_owner_commands_with_its_hub_token(client):
    r = select(client, SCENE_AGENT, "bright")
    assert r.status_code == 200 and r.json()[0]["state"] == "bright"
    assert client.get(f"/api/states/{SCENE}", headers=SCENE_AGENT).json()["state"] == "bright"


def test_the_config_owner_lost_the_device_it_handed_over(client):
    r = select(client, HOME, "soft")
    assert r.status_code == 403 and "owned by living-scene-ab12" in r.json()["message"]
    on = client.post("/api/services/input_boolean/turn_on", json={"entity_id": LIGHT}, headers=HOME)
    assert on.status_code == 200  # what it still owns


def test_a_connected_cloud_agent_still_asks_root(client):
    body = {"entity_id": TEMP, "value": 26}
    r = client.post("/api/services/input_number/set_value", json=body, headers=HEALTH)
    assert r.status_code == 403 and "send device.control to root" in r.json()["message"]
    assert client.get(f"/api/states/{TEMP}", headers=HEALTH).json()["state"] == "24.0"


def test_a_device_without_a_connected_owner_moves_for_nobody(client, hub):
    hub.owners[SCENE] = None
    assert select(client, HOME, "soft").status_code == 403
    assert "no connected owner" in select(client, SCENE_AGENT, "soft").json()["message"]


def test_revoked_and_unknown_tokens_are_refused(client, hub):
    hub.tokens.clear()
    assert select(client, SCENE_AGENT, "bright").status_code == 401
    assert client.get(f"/api/states/{SCENE}", headers=SCENE_AGENT).status_code == 401
    assert select(client, DASHBOARD, "bright").status_code == 403  # operators read only


def test_no_hub_no_commands(client, hub):
    hub.down = True
    r = select(client, HOME, "soft")  # even a config agent: owners come from the Hub
    assert r.status_code == 503 and "refused" in r.json()["message"]
    assert select(client, SCENE_AGENT, "soft").status_code == 503
    assert client.get(f"/api/states/{SCENE}", headers=HOME).status_code == 200  # reads go on
    assert client.get("/devices", headers=DASHBOARD).status_code == 200


def test_answers_are_cached_for_the_ttl(hub):
    link = HubLink("http://hub", "t-runtime", ttl=60, transport=httpx.MockTransport(hub))
    with TestClient(create_app(load_config(env=ENV), link)) as c:
        for _ in range(3):
            assert select(c, SCENE_AGENT, "bright").status_code == 200
    assert hub.calls.count("/ownership") == 1 and hub.calls.count("/tokens/verify") == 1
