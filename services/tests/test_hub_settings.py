"""Per-install settings in the Agent Hub (docs/evening-scenario.md §7): the schema an agent
declares, the values a person gives when connecting it (sealed, reported only as saved), and their
way to the runtime of a Studio agent or onto the calls to an external agent."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from support import ENV, STUDIO, USER, bearer

from agenthub.context import Options
from agenthub.main import create_app
from agenthub.settings import Sealer, card_credentials, schema_from_card
from homeconfig import load_config

CONFIG = load_config(env=ENV)
SECRET = "hub-secret-for-tests"
NOTION = "SECRET-NOTION-KEY-42"
SCHEMA = [
    {"name": "city", "label": "사는 도시", "type": "text", "required": False},
    {"name": "notion_key", "label": "Notion 키", "type": "secret", "required": True},
    {
        "name": "google",
        "label": "Google 계정",
        "type": "oauth",
        "provider": "google",
        "required": True,
        "help": "일정을 읽기 전용으로 보려면 Google 계정을 연결해 주세요",
    },
]
FILES = {"agent.json": '{"id": "coach"}', "AGENTS.md": "# coach"}


def coach(**kw) -> dict:
    """What Studio registers for an assistant with settings (studio/main.py `approve_draft`)."""
    return {
        "id": "coach",
        "name": "운동 코치",
        "description": "일정에 맞춰 운동을 추천해요",
        "role": "external",
        "url": "https://d1.cloudfront.example/agents/coach",
        "settings_schema": SCHEMA,
        "spec_id": "d9",
        "created_by": "home_user",
        **kw,
    }


class FakeRuntime:
    """The runner's control API (agents/runner/src/control.ts)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.missing: set[str] = set()  # agent ids it does not know (a restart)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer t-runtime"
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if request.url.path == "/deploy" and body:
            self.missing.discard(body["id"])
        if request.url.path == "/launch" and body and body["id"] in self.missing:
            return httpx.Response(404, json={"error": "no Studio agent"})
        return httpx.Response(200, json={"ok": True})


def hub_with(runtime: FakeRuntime | None = None, **options) -> TestClient:
    kw = {}
    if runtime is not None:
        kw = {
            "launcher_url": "http://runtime:18700",
            "launcher_transport": httpx.MockTransport(runtime),
        }
    opts = Options(hub_secret=SECRET, **options)
    return TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts, **kw))


@pytest.fixture
def runtime() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture
def hub(runtime) -> Iterator[TestClient]:
    with hub_with(runtime) as c:
        yield c


def signup(hub: TestClient, username: str) -> dict[str, str]:
    r = hub.post("/auth/signup", json={"username": username, "name": "이름", "password": "secret1"})
    assert r.status_code == 201, r.text
    return bearer(r.json()["token"])


def test_studio_registers_the_schema_and_the_hub_deploys_the_files(hub, runtime):
    r = hub.post("/agents", json=coach(files=FILES), headers=STUDIO)
    assert r.status_code == 201, r.text
    agent = r.json()
    assert agent["deploy"] == "deployed"
    assert runtime.calls == [("POST", "/deploy", {"id": "coach", "files": FILES})]
    assert agent["settings_schema"] == SCHEMA
    assert (
        agent["card_url"]
        == "https://d1.cloudfront.example/agents/coach/.well-known/agent-card.json"
    )
    assert agent["a2a_url"] == "https://d1.cloudfront.example/agents/coach/a2a/v1"
    listed = {a["id"]: a for a in hub.get("/agents", headers=USER).json()}
    assert listed["coach"]["settings_schema"] == SCHEMA
    assert listed["coach"]["settings_status"] == {
        "city": {"saved": False, "email": None},
        "notion_key": {"saved": False, "email": None},
        "google": {"saved": False, "email": None},
    }
    assert listed["root"]["settings_status"] is None  # asks for nothing
    bad = coach(id="coach2", files={"run.sh": "rm -rf /"})
    assert hub.post("/agents", json=bad, headers=STUDIO).status_code == 422
    odd = coach(id="coach3", settings_schema=[{**SCHEMA[2], "provider": None}])
    assert hub.post("/agents", json=odd, headers=STUDIO).status_code == 422


def test_connecting_checks_seals_and_hands_the_settings_to_the_runtime(hub, runtime, tmp_path):
    hub.post("/agents", json=coach(), headers=STUDIO)

    def connect(settings: dict | None) -> httpx.Response:
        body = {"agent_id": "coach"} | ({"settings": settings} if settings is not None else {})
        return hub.post("/connections", json=body, headers=USER)

    missing = connect({"city": "서울"})
    assert missing.status_code == 422
    assert missing.json()["detail"]["reason_code"] == "MISSING_SETTINGS"
    assert missing.json()["detail"]["names"] == ["notion_key"]  # Google may follow later
    unknown = connect({"notion_key": NOTION, "home_address": "서울"})
    assert unknown.json()["detail"]["reason_code"] == "UNKNOWN_SETTING"
    typed = connect({"notion_key": NOTION, "google": "me@gmail.com"})
    assert typed.json()["detail"]["reason_code"] == "NOT_TYPED"
    assert runtime.calls == []  # nothing happened

    r = connect({"city": "서울", "notion_key": NOTION})
    assert r.status_code == 201, r.text
    conn = r.json()
    assert conn["launch"] == "started" and NOTION not in r.text
    assert conn["settings_status"] == {
        "city": {"saved": True, "email": None},
        "notion_key": {"saved": True, "email": None},
        "google": {"saved": False, "email": None},
    }
    assert runtime.calls[-1] == (
        "POST",
        "/launch",
        {
            "id": "coach",
            "token": conn["token"],
            "settings": {"city": "서울", "notion_key": NOTION},  # never the Google login
            "connection_id": conn["id"],
        },
    )
    listed = hub.get("/connections?agent_id=coach", headers=USER).text
    assert NOTION not in listed and "서울" not in listed
    assert NOTION not in hub.get("/audit", headers=USER).text


def test_settings_are_sealed_in_the_database(tmp_path: Path):
    db = tmp_path / "hub.sqlite"
    opts = Options(hub_secret=SECRET)
    app = create_app(CONFIG, f"sqlite:///{db}", sync_cards=False, options=opts)
    with TestClient(app) as hub:
        hub.post("/agents", json=coach(), headers=STUDIO)
        body = {"agent_id": "coach", "settings": {"notion_key": NOTION}}
        conn = hub.post("/connections", json=body, headers=USER).json()
    with create_engine(f"sqlite:///{db}").connect() as c:
        sealed = c.execute(
            text("SELECT settings_blob FROM connections WHERE id = :id"), {"id": conn["id"]}
        ).scalar()
    assert sealed.startswith("v1.") and NOTION not in sealed
    assert Sealer(SECRET).open(f"connection:{conn['id']}", sealed) == {"notion_key": NOTION}
    assert Sealer(SECRET).open("connection:other", sealed) == {}  # bound to its connection
    assert Sealer("another secret").open(f"connection:{conn['id']}", sealed) == {}


def test_without_hub_secret_no_value_is_kept():
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False)) as hub:
        hub.post("/agents", json=coach(), headers=STUDIO)
        body = {"agent_id": "coach", "settings": {"notion_key": NOTION}}
        r = hub.post("/connections", json=body, headers=USER)
        assert r.status_code == 503 and r.json()["detail"]["reason_code"] == "SETTINGS_UNAVAILABLE"


def test_put_settings_changes_values_and_pushes_them_to_the_runtime(hub, runtime):
    alice, bob = signup(hub, "alice"), signup(hub, "bob")
    hub.post("/agents", json=coach(created_by="alice"), headers=STUDIO)
    conn = hub.post(
        "/connections",
        json={"agent_id": "coach", "settings": {"notion_key": NOTION}},
        headers=alice,
    ).json()
    path = f"/connections/{conn['id']}/settings"
    assert hub.put(path, json={"settings": {"city": "부산"}}, headers=bob).status_code == 403
    r = hub.put(path, json={"settings": {"city": "부산"}}, headers=alice)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["delivered"] == "delivered"
    assert out["settings_status"]["city"] == {"saved": True, "email": None}
    assert runtime.calls[-1] == (
        "PUT",
        "/agents/coach/settings",
        {"settings": {"notion_key": NOTION, "city": "부산"}},
    )
    cleared = hub.put(path, json={"settings": {"city": None}}, headers=USER)  # config user: any
    assert cleared.json()["settings_status"]["city"]["saved"] is False
    required = hub.put(path, json={"settings": {"notion_key": ""}}, headers=alice)
    assert (
        required.status_code == 422
        and required.json()["detail"]["reason_code"] == "REQUIRED_SETTING"
    )
    google = hub.put(path, json={"settings": {"google": "token"}}, headers=alice)
    assert google.json()["detail"]["reason_code"] == "NOT_TYPED"
    unknown = hub.put(path, json={"settings": {"nope": "x"}}, headers=alice)
    assert unknown.status_code == 422
    hub.delete(f"/connections/{conn['id']}", headers=alice)
    assert hub.put(path, json={"settings": {"city": "x"}}, headers=alice).status_code == 409


def test_a_runtime_that_lost_the_agent_gets_its_files_again_from_studio(runtime):
    files = {"agent.json": '{"id": "coach"}', "AGENTS.md": "# again"}
    seen: list[httpx.Request] = []

    def studio(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"draft_id": "d9", "agent_id": "coach", "files": files})

    runtime.missing.add("coach")
    with hub_with(
        runtime, studio_url="http://studio:8500", studio_transport=httpx.MockTransport(studio)
    ) as hub:
        hub.post("/agents", json=coach(settings_schema=[]), headers=STUDIO)
        runtime.missing.add("coach")  # deployed at registration, then the runtime restarted
        conn = hub.post("/connections", json={"agent_id": "coach"}, headers=USER).json()
    assert conn["launch"] == "started"
    assert seen[0].url.path == "/drafts/d9/files"
    assert seen[0].headers["authorization"] == "Bearer t-runtime"
    assert [c[1] for c in runtime.calls[-3:]] == ["/launch", "/deploy", "/launch"]
    assert runtime.calls[-2][2] == {"id": "coach", "files": files}


def test_a_removed_agents_id_can_be_registered_again(hub):
    """Its old connection rows still point at the id: the row is revived, never deleted."""
    hub.post("/agents", json=coach(), headers=STUDIO)
    body = {"agent_id": "coach", "settings": {"notion_key": NOTION}}
    old = hub.post("/connections", json=body, headers=USER).json()
    hub.post("/agents/coach/star", json={"starred": True}, headers=signup(hub, "carol"))
    assert hub.delete("/agents/coach", headers=USER).json()["removed"]
    again = hub.post("/agents", json=coach(name="새 코치", settings_schema=[]), headers=STUDIO)
    assert again.status_code == 201, again.text
    agent = again.json()
    assert (agent["name"], agent["removed"], agent["stars"]) == ("새 코치", False, 0)
    assert agent["settings_schema"] == [] and not agent["connected"]
    history = hub.get("/connections?agent_id=coach", headers=USER).json()
    assert [c["id"] for c in history] == [old["id"]] and not history[0]["active"]


CARD = {
    "name": "notes",
    "description": "Notes agent",
    "supportedInterfaces": [
        {"url": "http://notes.test/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ],
    "securitySchemes": {
        "ApiKey": {"apiKeySecurityScheme": {"location": "header", "name": "X-API-Key"}},
        "bearerAuth": {"httpAuthSecurityScheme": {"scheme": "Bearer", "description": "토큰"}},
        "google": {
            "oauth2SecurityScheme": {
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": "https://accounts.google.com/o/oauth2/v2/auth",
                        "tokenUrl": "https://oauth2.googleapis.com/token",
                    }
                }
            }
        },
        "corp": {
            "openIdConnectSecurityScheme": {"openIdConnectUrl": "https://sso.corp.test/.well-known"}
        },
    },
    "securityRequirements": [{"schemes": {"ApiKey": {"list": []}}}],
    "skills": [{"id": "notes", "name": "Notes", "description": "notes", "tags": []}],
}


def test_an_external_cards_security_schemes_become_its_settings():
    assert schema_from_card(CARD) == [
        {"name": "apikey", "label": "apikey API 키", "type": "secret", "required": True},
        {
            "name": "bearerauth",
            "label": "bearerauth 토큰",
            "type": "secret",
            "required": False,
            "help": "토큰",
        },
        {
            "name": "google",
            "label": "Google 계정",
            "type": "oauth",
            "provider": "google",
            "required": False,
        },
        {
            "name": "corp",
            "label": "corp 로그인",
            "type": "oauth",
            "required": False,
            "unsupported": True,
        },
    ]
    headers, params = card_credentials(CARD, {"apikey": "k1", "bearerauth": "b2"})
    assert headers == {"X-API-Key": "k1", "Authorization": "Bearer b2"} and params == {}
    query = {
        "securitySchemes": {"k": {"apiKeySecurityScheme": {"location": "query", "name": "key"}}}
    }
    assert card_credentials(query, {"k": "v"}) == ({}, {"key": "v"})
    basic = {"securitySchemes": {"b": {"httpAuthSecurityScheme": {"scheme": "basic"}}}}
    assert card_credentials(basic, {"b": "me:pw"})[0] == {"Authorization": "Basic bWU6cHc="}
    google_only = {"securitySchemes": {"g": CARD["securitySchemes"]["google"]}}
    login = {"g": {"refresh_token": "r"}}
    assert card_credentials(google_only, login, lambda: "ya29")[0] == {
        "Authorization": "Bearer ya29"
    }


def test_discovering_an_external_agent_reads_its_links_and_settings():
    url = "http://notes.test/.well-known/agent-card.json"

    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=CARD) if str(request.url) == url else httpx.Response(404)

    opts = Options(hub_secret=SECRET)
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=httpx.MockTransport(serve),
        options=opts,
    )
    with TestClient(app) as hub:
        r = hub.post("/agents/discover", json={"card_url": "http://notes.test"}, headers=USER)
        assert r.status_code == 201, r.text
        agent = r.json()
        assert agent["card_url"] == url and agent["a2a_url"] == "http://notes.test/a2a"
        assert [s["name"] for s in agent["settings_schema"]] == [
            "apikey",
            "bearerauth",
            "google",
            "corp",
        ]
        refreshed = hub.post("/agents/notes/refresh", headers=USER)  # from card_url, not url
        assert (
            refreshed.status_code == 200 and refreshed.json()["a2a_url"] == "http://notes.test/a2a"
        )
        body = {"agent_id": "notes", "settings": {"corp": "x", "apikey": "k"}}
        r = hub.post("/connections", json=body, headers=USER)
        assert r.json()["detail"]["reason_code"] == "NOT_TYPED"  # an unsupported login
        r = hub.post("/connections", json={"agent_id": "notes"}, headers=USER)
        assert r.json()["detail"]["names"] == ["apikey"]  # required by securityRequirements


def test_an_older_database_gets_the_new_columns(tmp_path: Path):
    from agenthub.store import Base
    from common.db import add_missing_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'hub.sqlite'}")
    with engine.begin() as db:
        db.execute(text("CREATE TABLE agents (id VARCHAR(64) PRIMARY KEY, name VARCHAR(80))"))
        db.execute(text("CREATE TABLE connections (id VARCHAR(32) PRIMARY KEY)"))
    added = set(add_missing_columns(engine, Base.metadata))
    assert {"agents.settings_schema", "agents.card_url", "agents.a2a_url"} <= added
    assert "connections.settings_blob" in added
