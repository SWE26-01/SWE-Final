"""The Hub with the cloud partner agents (spec/home-a2a.md 1 and 6, docs/evening-scenario.md 5.2):
card tags become the permissions people approve, Hub-issued tokens are agent callers, partner agents
get their token from the Hub itself, and the Hub's doors for people stay closed to agents' runtime
routes and the other way round."""

import hashlib
import hmac
from collections.abc import Iterator

import pytest
from fake_partners import SECRET, TAGS, FakePartners, base, card, cards
from fastapi.testclient import TestClient
from sqlalchemy import event
from support import DASHBOARD, ENV, HOME, RUNTIME, STUDIO, USER, bearer
from test_agenthub import serve

import agenthub.main
from agenthub.main import create_app
from agenthub.options import HubOptions, host_in
from homeconfig import load_config

CONFIG = load_config(env=ENV)
OPTIONS = HubOptions(secret=SECRET, partner_hosts=frozenset({"workout", "diet", "health"}))


def hub_with(partners: FakePartners | None = None, **options) -> TestClient:
    opts = HubOptions(**{**OPTIONS.__dict__, "agent_transport": partners, **options})
    app = create_app(
        CONFIG, "sqlite://", sync_cards=False, card_transport=serve(cards()), hub_options=opts
    )
    return TestClient(app)


@pytest.fixture
def partners() -> FakePartners:
    return FakePartners()


@pytest.fixture
def hub(partners: FakePartners) -> Iterator[TestClient]:
    with hub_with(partners) as c:
        yield c


def discover(hub: TestClient, agent: str) -> dict:
    r = hub.post("/agents/discover", json={"card_url": base(agent)}, headers=USER)
    assert r.status_code == 201, r.text
    return r.json()


def discover_all(hub: TestClient) -> None:
    """All three first: each asks to read the others' fields (context: needs a known agent)."""
    for agent in ("workout", "diet", "health"):
        discover(hub, agent)


def connect(hub: TestClient, agent: str, permissions: list[str] | None = None) -> dict:
    body = {"agent_id": agent} | ({"permissions": permissions} if permissions is not None else {})
    r = hub.post("/connections", json=body, headers=USER)
    assert r.status_code == 201, r.text
    return r.json()


def key(connection_id: str) -> str:
    return hmac.new(SECRET.encode(), connection_id.encode(), hashlib.sha256).hexdigest()


def test_card_tags_are_the_permissions_people_approve(hub):
    for agent in ("workout", "diet", "health"):
        found = discover(hub, agent)
        asked = [t for t in TAGS[agent] if t.startswith(("request:", "context:"))]
        assert sorted(found["permissions"]) == sorted(asked)
        assert found["permissions"][0].startswith("request:")  # devices, then fields
        assert found["url"] == base(agent) and found["role"] == "external"
    health = connect(hub, "health")
    assert sorted(health["permissions"]) == sorted(
        t for t in TAGS["health"] if t.startswith(("request:", "context:"))
    )
    # A subset: workout may read the body state but not the heart rate zone.
    subset = ["context:health.body_state", "request:input_boolean.living_tv"]
    assert connect(hub, "workout", subset)["permissions"] == subset
    acl = hub.get("/runtime/acl/health", headers=HOME).json()
    assert acl == {"workout": ["body_state"]}
    extra = hub.post(
        "/connections",
        json={"agent_id": "diet", "permissions": ["request:input_boolean.bedroom_ac"]},
        headers=USER,
    )
    assert extra.status_code == 422 and extra.json()["detail"]["reason_code"] == "NOT_REQUESTED"


def test_a_card_asking_for_an_unknown_device_is_refused():
    bad = card("diet", ["external", "request:input_select.kitchen_coffee", "context:health.x"])
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=serve({f"{base('diet')}/.well-known/agent-card.json": bad}),
    )
    with TestClient(app) as hub:
        r = hub.post("/agents/discover", json={"card_url": base("diet")}, headers=USER)
        assert r.status_code == 422 and r.json()["detail"]["reason_code"] == "INVALID_CARD"
        assert "kitchen_coffee" in r.json()["detail"]["message"]


def test_a_malformed_context_tag_asks_for_nothing(hub):
    odd = card("diet", ["external", "context:health", "context:Health.X", "context:health.ok"])
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=serve({f"{base('diet')}/.well-known/agent-card.json": odd}),
    )
    with TestClient(app) as other:
        r = other.post("/agents/discover", json={"card_url": base("diet")}, headers=USER)
        assert r.json()["permissions"] == ["context:health.ok"]


def test_partner_agents_get_their_token_from_the_hub(hub, partners):
    discover_all(hub)
    conn = connect(hub, "diet")
    assert conn["token"] is None and conn["launch"] == "handed_over"
    method, url, body = partners.calls[-1]
    assert (method, url) == ("POST", f"{base('diet')}/hub/connection")
    assert body["agent_id"] == "diet" and body["hub_key"] == key(conn["id"])
    token = body["token"]
    assert token not in hub.get("/audit", headers=USER).text

    # The agent checks the token it was handed with that same token.
    found = hub.post("/tokens/verify", json={"token": token}, headers=bearer(token)).json()
    assert found == {
        "active": True,
        "agent_id": "diet",
        "connection_id": conn["id"],
        "permissions": conn["permissions"],
    }

    hub.delete(f"/connections/{conn['id']}", headers=USER)
    method, url, _ = partners.calls[-1]
    assert (method, url) == ("DELETE", f"{base('diet')}/hub/connection")
    assert "diet" not in partners.tokens  # the fake checked Bearer <hub_key>
    gone = hub.post("/tokens/verify", json={"token": token}, headers=RUNTIME).json()
    assert gone["active"] is False


def test_a_failed_handoff_keeps_the_connection(hub, partners):
    discover_all(hub)
    partners.handoff_status = 403
    conn = connect(hub, "health")
    assert conn["active"] and conn["token"] is None
    assert conn["launch"] == "handover_failed: HTTP 403"
    hub.delete(f"/connections/{conn['id']}", headers=USER)
    partners.handoff_status, partners.down = 200, True
    again = connect(hub, "health")
    assert again["launch"] == "handover_failed: ConnectError"
    partners.down = False
    hub.delete("/agents/health", headers=USER)  # removing it takes the token back too
    assert partners.calls[-1][0] == "DELETE"


def test_a_partner_cards_bearer_scheme_is_not_a_setting(partners):
    """The real partner card says callers send a Bearer token: the one the Hub hands the agent.
    On a partner host that is not something a person types in when connecting."""
    secured = card("diet") | {
        "securitySchemes": {
            "bearer": {"httpAuthSecurityScheme": {"scheme": "Bearer", "description": "Hub token"}}
        },
        "securityRequirements": [{"schemes": {"bearer": {"list": []}}}],
    }
    served = cards() | {f"{base('diet')}/.well-known/agent-card.json": secured}
    opts = HubOptions(**{**OPTIONS.__dict__, "agent_transport": partners})
    app = create_app(
        CONFIG, "sqlite://", sync_cards=False, card_transport=serve(served), hub_options=opts
    )
    with TestClient(app) as hub:
        discover_all(hub)
        assert not hub.get("/agents/diet", headers=USER).json().get("settings_schema")
        assert hub.post("/agents/diet/refresh", headers=USER).status_code == 200
        assert not hub.get("/agents/diet", headers=USER).json().get("settings_schema")
        conn = connect(hub, "diet")
        assert conn["token"] is None and conn["launch"] == "handed_over"


def test_other_agents_see_their_token_once(partners):
    with hub_with(partners, partner_hosts=frozenset({"partners.internal"})) as hub:
        discover_all(hub)
        conn = connect(hub, "workout")
        assert conn["token"] and conn["launch"] is None
        assert partners.calls == []
    with hub_with(partners, secret="") as hub:  # no HUB_SECRET: no hub_key, no handoff
        discover_all(hub)
        assert connect(hub, "workout")["token"]


def test_hub_issued_tokens_are_agent_callers(hub, partners):
    discover_all(hub)
    for agent in ("workout", "health"):
        connect(hub, agent)
    workout, health = bearer(partners.tokens["workout"]), bearer(partners.tokens["health"])
    # health checks a caller's token with its own
    who = hub.post("/tokens/verify", json={"token": partners.tokens["workout"]}, headers=health)
    assert who.json()["agent_id"] == "workout"
    peers = hub.get("/runtime/peers", headers=workout).json()
    assert peers == {
        "root": "http://127.0.0.1:19040/plugins/a2a",
        **{a: base(a) for a in ("workout", "health")},
    }
    acl = hub.get("/runtime/acl/health", headers=health)
    assert acl.status_code == 200 and acl.json() == {"workout": ["body_state", "heart_rate_zone"]}
    assert hub.get("/runtime/acl/workout", headers=health).status_code == 403  # not its own
    assert hub.get("/ownership", headers=workout).status_code == 200
    item = {"text": "식후 걷기를 추천해요", "run": "evc0ffee", "clock": "19:35"}
    assert hub.post("/inbox", json=item, headers=workout).status_code == 201
    # but they are not people
    assert hub.get("/agents", headers=workout).status_code == 401
    assert hub.post("/connections", json={"agent_id": "diet"}, headers=workout).status_code == 401


def test_runtime_routes_are_for_agents_and_services_not_people(hub):
    r = hub.post(
        "/auth/signup", json={"username": "alice", "name": "앨리스", "password": "secret1"}
    )
    alice = bearer(r.json()["token"])
    for path in ("/ownership", "/runtime/peers", "/runtime/acl/root"):
        assert hub.get(path, headers=alice).status_code == 403, path
        assert hub.get(path, headers=RUNTIME).status_code == 200, path
        assert hub.get(path, headers=HOME).status_code == 200, path
        assert hub.get(path, headers=DASHBOARD).status_code == 200, path
    assert hub.post("/tokens/verify", json={"token": "x"}, headers=alice).status_code == 403
    assert hub.post("/tokens/verify", json={"token": "x"}, headers=STUDIO).status_code == 200
    assert hub.post("/inbox", json={"text": "hi"}, headers=alice).status_code == 403
    assert hub.post("/inbox", json={"text": "hi"}, headers=USER).status_code == 403
    assert hub.post("/inbox", json={"text": "hi"}, headers=HOME).status_code == 201


def test_signup_may_need_a_code():
    with hub_with(None, signup_code="lg-2026") as hub:
        body = {"username": "lg01", "name": "체험", "password": "secret1"}
        no = hub.post("/auth/signup", json=body)
        assert no.status_code == 403 and no.json()["detail"]["reason_code"] == "BAD_SIGNUP_CODE"
        assert hub.post("/auth/signup", json=body | {"code": "nope"}).status_code == 403
        assert hub.post("/auth/signup", json=body | {"code": "lg-2026"}).status_code == 201


def test_discover_reads_cards_only_from_known_hosts_when_listed():
    with hub_with(None, discover_hosts=frozenset({"diet", "health:9103"})) as hub:
        assert discover(hub, "diet")["id"] == "diet"
        assert discover(hub, "health")["id"] == "health"
        r = hub.post("/agents/discover", json={"card_url": base("workout")}, headers=USER)
        assert r.status_code == 422 and r.json()["detail"]["reason_code"] == "HOST_NOT_ALLOWED"
    assert host_in("http://Diet:9102/x", frozenset({"diet"}))
    assert not host_in("file:///etc/passwd", frozenset({"diet"}))
    assert not host_in("http://evil.test/?h=diet", frozenset({"diet"}))


def test_an_agent_added_again_after_removal_reuses_its_row(monkeypatch, partners):
    """PostgreSQL enforces the connections -> agents foreign key; SQLite does with the pragma."""
    made = agenthub.main.make_engine

    def with_foreign_keys(url):
        engine = made(url)
        event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
        return engine

    monkeypatch.setattr(agenthub.main, "make_engine", with_foreign_keys)
    with hub_with(partners) as hub:
        discover_all(hub)
        connect(hub, "diet")
        r = hub.post("/auth/signup", json={"username": "bob", "name": "밥", "password": "secret1"})
        bob = bearer(r.json()["token"])
        starred = hub.post("/agents/diet/star", json={"starred": True}, headers=bob)
        assert starred.json()["stars"] == 1
        assert hub.delete("/agents/diet", headers=USER).status_code == 200
        again = hub.post("/agents/discover", json={"card_url": base("diet")}, headers=USER)
        assert again.status_code == 201, again.text
        assert again.json()["removed"] is False and not again.json()["connected"]
        assert connect(hub, "diet")["launch"] == "handed_over"
        history = hub.get("/connections?agent_id=diet", headers=USER).json()
        assert [c["active"] for c in history] == [False, True]
        assert hub.get("/agents/diet", headers=bob).json()["stars"] == 0  # a new registration


def test_hub_key_needs_the_secret():
    with pytest.raises(ValueError):
        HubOptions().hub_key("abc")
    assert HubOptions(secret=SECRET).hub_key("abc") == key("abc")
    env = {"HUB_PARTNER_HOSTS": " workout, Diet ,", "HUB_SECRET": "x", "SCENARIO_TOKEN": "y"}
    options = HubOptions.from_env(env)
    assert options.partner_hosts == {"workout", "diet"} and options.scenario_token == "y"
    assert options.is_partner("http://diet:9102") and not options.is_partner("http://x:1")
