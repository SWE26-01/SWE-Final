from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from support import DASHBOARD, ENV, HOME, PARTNERS, bearer, config_with, token_of

from gateway.main import create_app
from homeconfig import load_config

CONFIG = load_config(env=ENV)
SCENE = "input_select.living_light_scene"
MUSIC = "input_select.living_music"
LIGHT = "input_boolean.living_light"
TV = "input_boolean.living_tv"
BEDROOM_LIGHT = "input_boolean.bedroom_light"
TEMP = "input_number.bedroom_ac_temperature"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(CONFIG)) as c:
        yield c


def call(client: TestClient, headers, service: str, **body) -> httpx.Response:
    return client.post(f"/api/services/{service}", json=body, headers=headers)


def state_of(client: TestClient, entity: str) -> str:
    return client.get(f"/api/states/{entity}", headers=DASHBOARD).json()["state"]


def test_devices_start_in_their_initial_state(client):
    listed = {d["entity"]: d for d in client.get("/devices", headers=HOME).json()}
    assert list(listed) == list(CONFIG.devices)  # every device of devices.yaml, in its order
    assert listed[LIGHT]["state"] == "off"
    assert listed[SCENE]["state"] == "normal" and listed[MUSIC]["state"] == "silent"
    assert listed[TEMP]["state"] == "24.0"
    assert listed[SCENE]["attributes"] == {
        "friendly_name": "거실 조명 장면",
        "kind": "light_scene",
        "options": ["normal", "bright", "soft", "indirect"],
    }
    assert listed[TEMP]["attributes"] == {
        "friendly_name": "침실 에어컨 온도",
        "kind": "ac_temperature",
        "min": 18.0,
        "max": 28.0,
        "step": 0.5,
        "unit_of_measurement": "°C",
    }
    assert listed[LIGHT]["attributes"] == {"friendly_name": "거실 조명", "kind": "light"}
    assert all("kind" in d["attributes"] for d in listed.values())  # screens group by kind
    assert (listed[TEMP]["owner"], listed[TEMP]["space"]) == ("root", "bedroom")


def test_the_owner_command_changes_the_device(client):
    r = call(client, HOME, "input_select/select_option", entity_id=SCENE, option="bright")
    assert r.status_code == 200
    (new,) = r.json()  # like Home Assistant: the states that the call touched
    assert (new["entity_id"], new["state"]) == (SCENE, "bright")
    assert state_of(client, SCENE) == "bright"

    assert call(client, HOME, "input_boolean/turn_on", entity_id=LIGHT).status_code == 200
    assert state_of(client, LIGHT) == "on"
    assert call(client, HOME, "input_boolean/toggle", entity_id=[LIGHT]).status_code == 200
    assert state_of(client, LIGHT) == "off"

    for value, state in [(26, "26.0"), (18.5, "18.5"), (28, "28.0")]:  # the range includes max
        r = call(client, HOME, "input_number/set_value", entity_id=TEMP, value=value)
        assert r.status_code == 200 and r.json()[0]["state"] == state
    assert state_of(client, TEMP) == "28.0"


# --- ownership: only the owner moves a device ------------------------------------------------


@pytest.fixture
def more_agents(tmp_path: Path) -> Iterator[TestClient]:
    """The cloud agents as config agents, and a room agent that owns the bedroom (the planned room
    agents; today the Hub hands devices to Studio agents)."""
    bedroom = [e for e, d in CONFIG.devices.items() if d.space == "bedroom"]
    config = config_with(
        tmp_path, {**PARTNERS, "bedroom": 19160}, owners=dict.fromkeys(bedroom, "bedroom")
    )
    with TestClient(create_app(config)) as c:
        yield c


def test_a_cloud_agent_asks_the_owner_instead(more_agents):
    health = token_of("health")
    r = call(more_agents, health, "input_select/select_option", entity_id=MUSIC, option="calm")
    assert r.status_code == 403
    assert r.json()["message"].endswith("owned by root; send device.control to root")
    r = call(more_agents, health, "input_boolean/turn_off", entity_id=BEDROOM_LIGHT)
    assert r.status_code == 403 and "owned by bedroom" in r.json()["message"]
    assert (state_of(more_agents, MUSIC), state_of(more_agents, BEDROOM_LIGHT)) == ("silent", "off")


def test_root_cannot_move_a_device_another_agent_owns(more_agents):
    r = call(more_agents, HOME, "input_number/set_value", entity_id=TEMP, value=26)
    assert r.status_code == 403 and "owned by bedroom" in r.json()["message"]
    assert state_of(more_agents, TEMP) == "24.0"
    bedroom = token_of("bedroom")
    r = call(more_agents, bedroom, "input_boolean/turn_on", entity_id=BEDROOM_LIGHT)
    assert r.status_code == 200 and state_of(more_agents, BEDROOM_LIGHT) == "on"
    # One target that is not the caller's stops the whole call.
    r = call(more_agents, bedroom, "input_boolean/turn_off", entity_id=[BEDROOM_LIGHT, TV])
    assert r.status_code == 403 and state_of(more_agents, BEDROOM_LIGHT) == "on"


@pytest.mark.parametrize(
    ("service", "body", "code"),
    [
        ("input_boolean/turn_off", {"entity_id": "all"}, 403),
        ("input_boolean/turn_off", {"entity_id": "input_boolean.not_home"}, 403),
        ("input_boolean/turn_off", {"entity_id": f"{LIGHT}, input_boolean.x"}, 403),
        ("homeassistant/restart", {}, 403),
        ("input_boolean/reload", {"entity_id": LIGHT}, 403),
        ("homeassistant/turn_off", {"entity_id": LIGHT}, 403),
        ("input_number/increment", {"entity_id": TEMP}, 403),
        ("input_boolean/turn_on", {"entity_id": SCENE}, 400),  # wrong domain for the entity
        ("input_boolean/turn_on", {"entity_id": [LIGHT, TEMP]}, 400),
        ("input_boolean/turn_on", {"area_id": "living_room"}, 400),
        ("input_boolean/turn_on", {"entity_id": LIGHT, "area_id": "x"}, 400),
        ("input_select/select_option", {"entity_id": SCENE}, 400),  # option missing
        ("input_select/select_option", {"entity_id": SCENE, "option": "party"}, 400),
        ("input_select/select_option", {"entity_id": SCENE, "option": "Bright"}, 400),
        # `calm` is a music option, not a light scene: neither device changes.
        ("input_select/select_option", {"entity_id": [MUSIC, SCENE], "option": "calm"}, 400),
        ("input_number/set_value", {"entity_id": TEMP}, 400),  # value missing
        ("input_boolean/turn_on", {"entity_id": []}, 400),
        ("input_boolean/turn_on", {"entity_id": 7}, 400),
    ],
)
def test_blocked_without_changing_anything(client, service, body, code):
    before = client.get("/devices", headers=HOME).json()
    r = client.post(f"/api/services/{service}", json=body, headers=HOME)
    assert r.status_code == code, r.json()
    assert "message" in r.json()
    assert client.get("/devices", headers=HOME).json() == before


# --- numbers (input_number): a finite value in range and on the step, checked before any change ---


@pytest.mark.parametrize(
    "value",
    [True, False, "26", "", None, [26], {"v": 26}, 17.5, 28.5, 26.3, 26.25, -1, 10**400],
)
def test_bad_numbers_change_nothing(client, value):
    before = client.get("/devices", headers=DASHBOARD).json()
    r = call(client, HOME, "input_number/set_value", entity_id=TEMP, value=value)
    assert r.status_code == 400, r.json()
    assert "message" in r.json()
    assert client.get("/devices", headers=DASHBOARD).json() == before


@pytest.mark.parametrize("literal", [b"NaN", b"Infinity", b"-Infinity"])
def test_numbers_must_be_finite(client, literal):
    # Python's JSON parser reads these literals as floats; the Gateway must not take them.
    body = b'{"entity_id": "' + TEMP.encode() + b'", "value": ' + literal + b"}"
    r = client.post("/api/services/input_number/set_value", content=body, headers=HOME)
    assert r.status_code == 400 and "finite" in r.json()["message"]
    assert state_of(client, TEMP) == "24.0"


VOLUME = "input_number.living_volume"


def test_every_target_is_checked_before_any_changes(tmp_path):
    """A second number in a temporary config: one value for both, wrong for one of them."""
    volume = {"entity": VOLUME, "space": "living_room", "owner": "root", "min": 0, "max": 10}
    with TestClient(create_app(config_with(tmp_path, devices=[volume | {"step": 1}]))) as c:
        r = call(c, HOME, "input_number/set_value", entity_id=[TEMP, VOLUME], value=20)
        assert r.status_code == 400 and "outside 0..10" in r.json()["message"]
        assert (state_of(c, TEMP), state_of(c, VOLUME)) == ("24.0", "0.0")
        r = call(c, HOME, "input_number/set_value", entity_id=f"{VOLUME}, {TEMP}", value=9)
        assert r.status_code == 400 and state_of(c, VOLUME) == "0.0"
        r = call(c, HOME, "input_number/set_value", entity_id=[VOLUME], value=9)
        assert r.status_code == 200 and state_of(c, VOLUME) == "9.0"


@pytest.mark.parametrize("content", [b"[]", b"not json", b""])
def test_body_must_be_an_object(client, content):
    r = client.post("/api/services/input_boolean/turn_on", content=content, headers=HOME)
    assert r.status_code == 400


@pytest.mark.parametrize(("headers", "code"), [({}, 401), (bearer("nope"), 401), (DASHBOARD, 403)])
def test_only_agents_command(client, headers, code):
    assert call(client, headers, "input_boolean/turn_on", entity_id=TV).status_code == code
    assert state_of(client, TV) == "off"


def test_anyone_known_reads_home_devices_only(client):
    r = client.get(f"/api/states/{TV}", headers=DASHBOARD)  # reading needs no ownership
    assert r.status_code == 200 and r.json()["state"] == "off"
    assert client.get(f"/api/states/{TV}", headers=HOME).status_code == 200
    assert client.get("/api/states/person.me", headers=HOME).status_code == 404
    assert client.get(f"/api/states/{TV}").status_code == 401


def test_websocket_follows_the_devices(client):
    with client.websocket_connect("/ws?token=t-dashboard") as ws:
        first = ws.receive_json()
        assert first["type"] == "snapshot"
        by_entity = {d["entity"]: d for d in first["devices"]}
        assert by_entity[SCENE]["state"] == "normal"

        call(client, HOME, "input_select/select_option", entity_id=SCENE, option="bright")
        msg = ws.receive_json()
        assert msg["type"] == "device.state_changed"
        assert (msg["device"]["entity"], msg["device"]["state"], msg["previous"]) == (
            SCENE,
            "bright",
            "normal",
        )
        # Commands that change nothing are not announced: the next message is the temperature.
        call(client, HOME, "input_select/select_option", entity_id=SCENE, option="bright")
        call(client, HOME, "input_number/set_value", entity_id=TEMP, value=24)
        call(client, HOME, "input_number/set_value", entity_id=TEMP, value=26)
        msg = ws.receive_json()
        assert (msg["device"]["entity"], msg["device"]["state"], msg["previous"]) == (
            TEMP,
            "26.0",
            "24.0",
        )
        assert msg["device"]["attributes"]["unit_of_measurement"] == "°C"

    assert client.get("/health").json() == {"ok": True, "devices": len(CONFIG.devices)}


@pytest.mark.parametrize("query", ["", "?token=t-root", "?token=nope"])
def test_websocket_is_operator_only(client, query):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/ws{query}") as ws:
            ws.receive_json()
    assert exc.value.code == 1008


def preflight(client: TestClient, origin: str) -> httpx.Response:
    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    }
    return client.options("/devices", headers=headers)


def test_cors_only_for_configured_origins():
    env = {**ENV, "CORS_ORIGINS": "http://localhost:3000"}
    with TestClient(create_app(load_config(env=env))) as c:
        ok = preflight(c, "http://localhost:3000")
        assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
        assert "POST" not in ok.headers["access-control-allow-methods"]  # read only
        assert "access-control-allow-origin" not in preflight(c, "http://evil.test").headers
        r = c.get("/devices", headers={**DASHBOARD, "Origin": "http://localhost:3000"})
        assert r.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_no_cors_by_default(client):
    r = client.get("/devices", headers={**DASHBOARD, "Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in r.headers
