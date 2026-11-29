import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from support import DASHBOARD, ENV, HOME, RUNTIME, STUDIO, USER

from agenthub.main import create_app
from homeconfig import load_config

CONFIG = load_config(env=ENV)
SLEEP = "input_boolean.bedroom_sleep_mode"
BEDROOM_DEVICES = ["input_boolean.bedroom_light", "input_boolean.bedroom_ac", SLEEP]
BEDROOM_AGENT = "bedroom-sleep-mode-ab12"


def bedroom_agent(**kw) -> dict:
    """What Studio registers for "침실 수면 모드" (studio/main.py `approve_draft`)."""
    return {
        "id": BEDROOM_AGENT,
        "name": "침실 수면 도우미",
        "description": "수면 중에는 침실 에어컨이 꺼지지 않게 지켜요",
        "role": "room",
        "space": "bedroom",
        "url": "http://127.0.0.1:19400/plugins/a2a",
        "skills": ["sleep_mode"],
        "owned_devices": BEDROOM_DEVICES,
        "permissions": [f"device:{e}" for e in BEDROOM_DEVICES],
        "spec_id": "d1",
        **kw,
    }


def card(name: str = "weather", version: str = "1.0", tags=("external", "field:rain_expected")):
    """A standard Agent Card shaped like ../agents/home-a2a-plugin/src/a2a.ts `agentCard`:
    no extensions; role, owned devices and shared fields are skill tags."""
    base = "http://ext.test/plugins/a2a"
    return {
        "name": name,
        "description": f"{name} agent",
        "supportedInterfaces": [
            {"url": f"{base}/a2a/v1", "protocolBinding": "JSONRPC", "protocolVersion": version}
        ],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "skills": [
            {
                "id": "context.query",
                "name": "Context query",
                "description": "Read permitted user-context fields once",
                "tags": list(tags),
            }
        ],
    }


def serve(cards: dict[str, dict]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        found = cards.get(str(request.url))
        return httpx.Response(200, json=found) if found else httpx.Response(404)

    return httpx.MockTransport(handle)


@pytest.fixture
def hub() -> Iterator[TestClient]:
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False)) as c:
        yield c


def connection_of(hub: TestClient, agent_id: str) -> str:
    found = hub.get(f"/connections?agent_id={agent_id}&active=true", headers=USER).json()
    assert len(found) == 1
    return found[0]["id"]


def free_root(hub: TestClient) -> None:
    """Disconnect LG Home Agent, the owner of every device, so another agent can take some."""
    r = hub.delete(f"/connections/{connection_of(hub, 'root')}", headers=USER)
    assert r.status_code == 200 and r.json()["active"] is False


def test_the_platform_agent_is_seeded_connected_with_every_device(hub):
    agents = {a["id"]: a for a in hub.get("/agents", headers=USER).json()}
    assert set(agents) == {"root"}
    root = agents["root"]
    assert root["origin"] == "platform" and root["connected"]
    assert root["space"] is None  # it covers both spaces
    assert root["owned_devices"] == list(CONFIG.devices)
    assert hub.get("/ownership", headers=DASHBOARD).json() == dict.fromkeys(CONFIG.devices, "root")
    spaces = {s["id"]: s for s in hub.get("/spaces", headers=USER).json()}
    assert list(spaces) == ["living_room", "bedroom"]
    kinds = [d["kind"] for d in spaces["bedroom"]["devices"]]
    assert kinds == ["light", "ac", "ac_temperature", "sleep_mode"]
    assert {d["kind"] for d in spaces["living_room"]["devices"]} == {
        "light",
        "light_scene",
        "tv",
        "tv_content",
        "playback_speed",
        "music",
        "announcement",
    }
    assert {d["owner"] for s in spaces.values() for d in s["devices"]} == {"root"}


def test_every_route_needs_a_known_token(hub):
    assert hub.get("/agents").status_code == 401
    assert hub.get("/agents", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert hub.get("/agents", headers=DASHBOARD).status_code == 200


def test_there_is_no_skill_marketplace(hub):
    assert hub.get("/skills", headers=USER).status_code == 404


def test_only_studio_registers_agents(hub):
    assert hub.post("/agents", json=bedroom_agent(), headers=USER).status_code == 403
    r = hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    assert r.status_code == 201 and r.json()["origin"] == "studio" and not r.json()["connected"]
    again = hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    assert again.status_code == 409 and again.json()["detail"]["reason_code"] == "AGENT_EXISTS"


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"skills": ["nope"]}, "unknown skill"),
        ({"skills": ["meeting_mode"]}, "unknown skill"),  # removed with the desktop agent
        ({"space": "my_room"}, "unknown space"),
        ({"owned_devices": ["input_boolean.living_tv"]}, "is in living_room"),
        ({"permissions": []}, "does not ask for device:"),
    ],
)
def test_registrations_are_checked_against_the_home(hub, change, problem):
    r = hub.post("/agents", json=bedroom_agent(**change), headers=STUDIO)
    assert r.status_code == 422 and problem in r.json()["detail"]["message"]


def test_search_by_skill_space_and_text(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)

    def ids(query: str) -> set[str]:
        return {a["id"] for a in hub.get(f"/agents?{query}", headers=USER).json()}

    assert ids("skill=sleep_mode") == {BEDROOM_AGENT}
    assert ids("space=bedroom") == {BEDROOM_AGENT}  # root has no single space
    assert ids("q=수면") == {BEDROOM_AGENT}
    assert ids("origin=studio&connected=false") == {BEDROOM_AGENT}
    assert ids("origin=platform") == {"root"}


def test_each_device_keeps_one_owner(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    other = bedroom_agent(id="bedroom-other-cd34", owned_devices=[SLEEP], permissions=[])
    other["permissions"] = [f"device:{SLEEP}"]
    hub.post("/agents", json=other, headers=STUDIO)
    body = {"agent_id": BEDROOM_AGENT}

    # LG Home Agent hands just those devices over and stays connected (evening-scenario.md 5.2).
    r = hub.post("/connections", json=body, headers=USER)
    assert r.status_code == 201
    conn = r.json()
    assert conn["token"] and not conn["platform"]
    assert conn["token_env"] == "AGENT_TOKEN_BEDROOM_SLEEP_MODE_AB12"
    owners = hub.get("/ownership", headers=USER).json()
    assert {e for e, o in owners.items() if o == BEDROOM_AGENT} == set(BEDROOM_DEVICES)
    assert {o for e, o in owners.items() if e not in BEDROOM_DEVICES} == {"root"}
    root = hub.get("/connections?agent_id=root&active=true", headers=USER).json()[0]
    assert len(root["permissions"]) == len(CONFIG.devices) - len(BEDROOM_DEVICES)
    handover = [a for a in hub.get("/audit", headers=USER).json() if a["action"] == "handover"]
    assert handover[0]["agent_id"] == "root" and BEDROOM_AGENT in handover[0]["detail"]

    # Another Studio agent does not take a device from it.
    assert hub.post("/connections", json=body, headers=USER).status_code == 409  # already
    taken = hub.post("/connections", json={"agent_id": other["id"]}, headers=USER)
    assert taken.status_code == 409
    detail = taken.json()["detail"]
    assert detail["reason_code"] == "OWNERSHIP_CONFLICT"
    assert detail["owners"][SLEEP] == BEDROOM_AGENT

    # Root reconnecting asks for all its devices: the Studio agent holds some.
    free_root(hub)
    back = hub.post("/connections", json={"agent_id": "root"}, headers=USER)
    assert back.json()["detail"]["owners"][SLEEP] == BEDROOM_AGENT


def test_devices_go_back_to_lg_home_agent_when_the_studio_agent_leaves(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    conn = hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER).json()
    assert hub.get("/ownership", headers=USER).json()[SLEEP] == BEDROOM_AGENT
    hub.delete(f"/connections/{conn['id']}", headers=USER)
    assert hub.get("/ownership", headers=USER).json() == dict.fromkeys(CONFIG.devices, "root")
    actions = [a["action"] for a in hub.get("/audit", headers=USER).json()]
    assert actions[:2] == ["disconnect", "handback"]

    hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
    hub.delete(f"/agents/{BEDROOM_AGENT}", headers=USER)  # removing it gives them back too
    assert hub.get("/ownership", headers=USER).json() == dict.fromkeys(CONFIG.devices, "root")

    # A check that fails after the handover changes nothing.
    reads = bedroom_agent(id="bedroom-reads-ef56")
    reads["permissions"] = [*reads["permissions"], "context:nobody.stress"]
    assert hub.post("/agents", json=reads, headers=STUDIO).status_code == 201
    r = hub.post("/connections", json={"agent_id": reads["id"]}, headers=USER)
    assert r.status_code == 422 and r.json()["detail"]["reason_code"] == "UNKNOWN_AGENT"
    assert hub.get("/ownership", headers=USER).json() == dict.fromkeys(CONFIG.devices, "root")


def test_only_the_user_connects_and_disconnects(hub):
    root = connection_of(hub, "root")
    assert hub.delete(f"/connections/{root}", headers=DASHBOARD).status_code == 403
    assert hub.delete(f"/connections/{root}", headers=STUDIO).status_code == 403
    assert hub.delete(f"/connections/{root}", headers=HOME).status_code == 403
    assert hub.post("/connections", json={"agent_id": "root"}, headers=HOME).status_code == 403


def test_a_token_works_only_while_connected(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    free_root(hub)
    conn = hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
    token = conn.json()["token"]
    ok = hub.post("/tokens/verify", json={"token": token}, headers=HOME).json()
    assert ok["active"] and ok["agent_id"] == BEDROOM_AGENT
    assert ok["permissions"] == bedroom_agent()["permissions"]
    assert hub.post("/tokens/verify", json={"token": token}, headers=USER).status_code == 403
    listed = hub.get(f"/connections?agent_id={BEDROOM_AGENT}", headers=USER).text
    assert token not in listed and token not in hub.get("/audit", headers=USER).text

    hub.delete(f"/connections/{conn.json()['id']}", headers=USER)
    gone = hub.post("/tokens/verify", json={"token": token}, headers=STUDIO).json()
    assert gone == {"active": False, "agent_id": None, "connection_id": None, "permissions": []}
    assert hub.get("/ownership", headers=USER).json()[SLEEP] is None


def test_the_user_approves_a_subset_of_what_the_agent_asks(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    free_root(hub)
    extra = {"agent_id": BEDROOM_AGENT, "permissions": ["device:input_boolean.living_tv"]}
    r = hub.post("/connections", json=extra, headers=USER)
    assert r.status_code == 422 and r.json()["detail"]["reason_code"] == "NOT_REQUESTED"
    subset = {"agent_id": BEDROOM_AGENT, "permissions": [f"device:{SLEEP}"]}
    r = hub.post("/connections", json=subset, headers=USER)
    assert r.status_code == 201 and r.json()["permissions"] == [f"device:{SLEEP}"]
    assert hub.get("/ownership", headers=USER).json()["input_boolean.bedroom_light"] is None


def test_platform_agents_reconnect_with_their_env_token(hub):
    free_root(hub)
    r = hub.post("/connections", json={"agent_id": "root"}, headers=USER)
    assert r.status_code == 201
    assert r.json()["token"] is None and r.json()["platform"]
    assert r.json()["token_env"] == "AGENT_TOKEN_ROOT"
    assert hub.delete("/agents/root", headers=USER).status_code == 400


def test_removing_an_agent_revokes_it(hub):
    hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
    free_root(hub)
    hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
    r = hub.delete(f"/agents/{BEDROOM_AGENT}", headers=USER)
    assert r.status_code == 200 and r.json()["removed"]
    assert hub.get("/ownership", headers=USER).json()[SLEEP] is None
    assert BEDROOM_AGENT not in {a["id"] for a in hub.get("/agents", headers=USER).json()}
    assert hub.post("/agents", json=bedroom_agent(), headers=STUDIO).status_code == 201  # again


HEALTH_CARD = "http://partners.test:9103/.well-known/agent-card.json"


def test_runtime_views_for_the_agents():
    health = card("health", tags=("external", "field:body_state", "field:stress"))
    app = create_app(
        CONFIG, "sqlite://", sync_cards=False, card_transport=serve({HEALTH_CARD: health})
    )
    with TestClient(app) as hub:
        found = hub.post("/agents/discover", json={"card_url": HEALTH_CARD}, headers=USER)
        assert found.status_code == 201
        assert found.json()["provided_fields"] == ["body_state", "stress"]
        reads = bedroom_agent(
            permissions=[*bedroom_agent()["permissions"], "context:health.body_state"]
        )
        hub.post("/agents", json=reads, headers=STUDIO)
        free_root(hub)
        hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
        peers = hub.get("/runtime/peers", headers=HOME).json()
        assert peers == {BEDROOM_AGENT: "http://127.0.0.1:19400/plugins/a2a"}  # root is off
        acl = hub.get("/runtime/acl/health", headers=HOME).json()
        assert acl == {BEDROOM_AGENT: ["body_state"]}


def test_external_agents_sign_up_with_their_card():
    url = "http://ext.test/plugins/a2a/.well-known/agent-card.json"
    transport = serve(
        {url: card(), "http://old.test/.well-known/agent-card.json": card("old", "0.3")}
    )
    app = create_app(CONFIG, "sqlite://", sync_cards=False, card_transport=transport)
    with TestClient(app) as hub:
        r = hub.post(
            "/agents/discover", json={"card_url": "http://ext.test/plugins/a2a"}, headers=USER
        )
        assert r.status_code == 201
        agent = r.json()
        assert agent["id"] == "weather" and agent["origin"] == "external" and not agent["connected"]
        assert agent["url"] == "http://ext.test/plugins/a2a"
        assert agent["provided_fields"] == ["rain_expected"] and agent["permissions"] == []
        old = hub.post("/agents/discover", json={"card_url": "http://old.test"}, headers=USER)
        assert old.status_code == 422 and "1.0" in old.json()["detail"]["message"]
        missing = hub.post("/agents/discover", json={"card_url": "http://none.test"}, headers=USER)
        assert missing.status_code == 422
        bad = hub.post("/agents/discover", json={"card_url": "file:///etc/passwd"}, headers=USER)
        assert bad.status_code == 422


def test_platform_details_come_from_their_running_cards():
    running: dict[str, dict] = {}  # nothing answers yet
    app = create_app(CONFIG, "sqlite://", sync_cards=False, card_transport=serve(running))
    with TestClient(app) as hub:
        assert hub.post("/agents/root/refresh", headers=USER).status_code == 502  # not running
        tags = ("home", *(f"device:{e}" for e in CONFIG.devices))
        url = "http://127.0.0.1:19040/plugins/a2a/.well-known/agent-card.json"
        running[url] = card("LG Home Agent", tags=tags)
        r = hub.post("/agents/root/refresh", headers=USER)
        assert r.status_code == 200
        assert r.json()["role"] == "home" and r.json()["description"] == "LG Home Agent agent"


def test_a_restart_keeps_what_the_user_decided(tmp_path: Path):
    db = f"sqlite:///{tmp_path / 'hub.sqlite'}"
    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:
        free_root(hub)
    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:
        root = hub.get("/agents/root", headers=USER).json()
        assert not root["connected"]
        actions = [a["action"] for a in hub.get("/audit", headers=USER).json()]
        assert actions[0] == "disconnect" and actions.count("register") == 1


# Collector flow summaries (contracts/collector/flow.schema.json) of an evening run.
FLOWS = [
    {"flow": "evc0ffee-1930", "agents": ["diet", "root"], "accepted": True},
    {"flow": "evc0ffee-1935", "agents": ["workout", "health", "diet"], "accepted": True},
    {"flow": "evc0ffee-1950", "agents": ["workout", "root"], "accepted": True},
]


def collector_with(flows: list[dict], seen: list[httpx.Request]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=flows)

    return httpx.MockTransport(handle)


def test_agent_activity_joins_the_hub_record_and_the_collector_flows():
    seen: list[httpx.Request] = []
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        collector_url="http://collector.test",
        collector_transport=collector_with(FLOWS, seen),
    )
    with TestClient(app) as hub:
        free_root(hub)
        r = hub.get("/agents/root/activity", headers=USER)
        assert r.status_code == 200
        activity = r.json()
        assert activity["collector"] == "ok"
        assert [f["flow"] for f in activity["flows"]] == ["evc0ffee-1930", "evc0ffee-1950"]
        assert [e["action"] for e in activity["hub"]] == ["disconnect", "register"]
        assert seen[0].headers["Authorization"] == "Bearer t-dashboard"  # read-only token
        assert seen[0].url.params["limit"] == "100"
        assert hub.get("/agents/nope/activity", headers=USER).status_code == 404


def test_agent_activity_without_the_collector(hub):
    assert (
        hub.get("/agents/root/activity", headers=USER)
        .json()["collector"]
        .startswith("not configured")
    )

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        collector_url="http://collector.test",
        collector_transport=httpx.MockTransport(down),
    )
    with TestClient(app) as other:
        activity = other.get("/agents/root/activity", headers=USER).json()
        assert activity["collector"] == "unreachable: ConnectError" and activity["flows"] == []
        assert activity["hub"][0]["action"] == "register"


def test_the_runtime_service_cannot_register_agents(hub):
    assert hub.post("/agents", json=bedroom_agent(), headers=RUNTIME).status_code == 403
    token = {"token": "whatever"}
    assert hub.post("/tokens/verify", json=token, headers=RUNTIME).json()["active"] is False


class FakeLauncher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        assert request.headers["authorization"] == "Bearer t-runtime"
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"ok": True})


def test_connecting_a_studio_agent_starts_it_and_disconnecting_stops_it():
    launcher = FakeLauncher()
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        launcher_url="http://agents:18700",
        launcher_transport=httpx.MockTransport(launcher),
    )
    with TestClient(app) as hub:
        hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
        free_root(hub)  # a platform agent: the launcher is not involved
        assert launcher.calls == []

        conn = hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
        token = conn.json()["token"]
        assert conn.json()["launch"] == "started"
        launched = {"id": BEDROOM_AGENT, "token": token, "settings": {}}
        launched["connection_id"] = conn.json()["id"]  # the runner asks Google tokens with it
        assert launcher.calls == [("POST", "/launch", launched)]
        off = hub.delete(f"/connections/{conn.json()['id']}", headers=USER)
        assert off.json()["launch"] == "stopped"
        assert launcher.calls[-1] == ("DELETE", f"/launch/{BEDROOM_AGENT}", None)

        launcher.down = True  # the connection stands; the screen shows why it is not running
        again = hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
        assert again.status_code == 201 and again.json()["launch"] == "failed: ConnectError"
        launcher.down = False
        hub.delete(f"/agents/{BEDROOM_AGENT}", headers=USER)  # stops it and removes its card
        assert launcher.calls[-1] == ("DELETE", f"/deploy/{BEDROOM_AGENT}", None)


class ChatLauncher(FakeLauncher):
    def __call__(self, request: httpx.Request) -> httpx.Response:
        super().__call__(request)
        if request.url.path == "/chat":
            return httpx.Response(200, json={"reply": "안녕하세요"})
        return httpx.Response(200, json={"ok": True})


def test_chat_goes_to_a_connected_agent_through_the_launcher():
    launcher = ChatLauncher()
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        launcher_url="http://agents:18700",
        launcher_transport=httpx.MockTransport(launcher),
    )
    with TestClient(app) as hub:
        hub.post("/agents", json=bedroom_agent(), headers=STUDIO)
        r = hub.post(f"/agents/{BEDROOM_AGENT}/chat", json={"message": "안녕"}, headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "NOT_CONNECTED"
        free_root(hub)
        connected = hub.post("/connections", json={"agent_id": BEDROOM_AGENT}, headers=USER)
        assert connected.status_code == 201
        r = hub.post(f"/agents/{BEDROOM_AGENT}/chat", json={"message": "안녕"}, headers=USER)
        assert r.status_code == 200
        assert r.json()["reply"] == "안녕하세요" and r.json()["state"] is None
        assert r.json()["agent_id"] == BEDROOM_AGENT and r.json()["routed"] is False
        _, path, body = launcher.calls[-1]
        assert path == "/chat"
        assert body == {
            "id": BEDROOM_AGENT,
            "port": 19400,
            "session": "hub-home_user",
            "message": "안녕",
        }
        launcher.down = True
        r = hub.post(f"/agents/{BEDROOM_AGENT}/chat", json={"message": "안녕"}, headers=USER)
        assert r.status_code == 502 and r.json()["detail"]["reason_code"] == "AGENT_UNREACHABLE"
        audit = hub.get("/audit", headers=USER).json()
        assert all("안녕" not in a["detail"] for a in audit)  # chat is not recorded
