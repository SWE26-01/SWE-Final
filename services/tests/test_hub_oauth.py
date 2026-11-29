"""Google login for agents with a Google setting (agenthub/oauth.py). Google is a mock: no real
call ever leaves the tests."""

import base64
import json
import logging
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, STUDIO, USER, bearer
from test_hub_settings import SECRET, FakeRuntime, coach

from agenthub.context import GoogleClient, Options
from agenthub.main import create_app
from agenthub.oauth import CALENDAR_SCOPE, GMAIL_SCOPE, TOKEN_URL
from homeconfig import load_config

CONFIG = load_config(env=ENV)
CLIENT = GoogleClient(
    "client-123.apps.example",
    "client-secret-xyz",
    "https://cloud.example/api/oauth/google/callback",
)
GOOGLE_SCHEMA = [coach()["settings_schema"][2]]  # {name: google, type: oauth, provider: google}
EMAIL = "minsu@example.com"
REFRESH = "1//refresh-token-secret"


def id_token(**claims) -> str:
    body = {"iss": "https://accounts.google.com", "aud": CLIENT.client_id, "email": EMAIL} | claims
    part = base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{part}.signature"


class FakeGoogle:
    """oauth2.googleapis.com/token: trades codes and refresh tokens."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []
        self.scope = f"openid {CALENDAR_SCOPE} https://www.googleapis.com/auth/userinfo.email"
        self.revoked = False
        self.issued = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == TOKEN_URL
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append(form)
        assert (form["client_id"], form["client_secret"]) == (
            CLIENT.client_id,
            CLIENT.client_secret,
        )
        if form["grant_type"] == "authorization_code":
            if form["code"] != "good-code" or form["redirect_uri"] != CLIENT.redirect_uri:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.first",
                    "expires_in": 3599,
                    "refresh_token": REFRESH,
                    "scope": self.scope,
                    "id_token": id_token(),
                },
            )
        assert (form["grant_type"], form["refresh_token"]) == ("refresh_token", REFRESH)
        if self.revoked:
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.issued += 1
        return httpx.Response(
            200, json={"access_token": f"ya29.n{self.issued}", "expires_in": 3599}
        )


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def runtime() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture
def hub(google, runtime):
    opts = Options(hub_secret=SECRET, google=CLIENT, google_transport=httpx.MockTransport(google))
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        launcher_url="http://runtime:18700",
        launcher_transport=httpx.MockTransport(runtime),
        options=opts,
    )
    with TestClient(app) as c:
        c.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        c.post("/agents/coach/share", json={"shared": True}, headers=USER)  # in every catalog
        yield c


def with_clock(google: FakeGoogle, clock: Clock) -> TestClient:
    opts = Options(
        hub_secret=SECRET, google=CLIENT, google_transport=httpx.MockTransport(google), clock=clock
    )
    return TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts))


def signup(hub: TestClient, username: str) -> dict[str, str]:
    r = hub.post("/auth/signup", json={"username": username, "name": "이름", "password": "secret1"})
    return bearer(r.json()["token"])


def start(hub: TestClient, who: dict, **body) -> dict[str, str]:
    r = hub.post("/oauth/google/start", json=body, headers=who)
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def callback(hub: TestClient, state: str, code: str = "good-code", who: dict | None = None):
    return hub.post("/oauth/google/callback", json={"code": code, "state": state}, headers=who)


def connected_with_google(hub: TestClient) -> dict:
    hub.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=USER).json()
    r = callback(hub, start(hub, USER, connection_id=conn["id"])["state"])
    assert r.status_code == 200, r.text
    return conn


def test_connecting_google_after_connecting_the_agent(hub, google, runtime):
    alice = signup(hub, "alice")
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=alice).json()
    assert conn["settings_status"] == {"google": {"saved": False, "email": None}}
    query = start(hub, alice, connection_id=conn["id"])
    assert query["client_id"] == CLIENT.client_id and query["redirect_uri"] == CLIENT.redirect_uri
    assert query["scope"] == f"openid email {CALENDAR_SCOPE}"
    assert (query["access_type"], query["prompt"]) == ("offline", "consent")
    assert query["response_type"] == "code"

    r = callback(hub, query["state"], who=alice)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["agent_id"], out["connection_id"]) == ("coach", conn["id"])
    assert out["settings_status"] == {"google": {"saved": True, "email": EMAIL}}
    assert out["delivered"] == "delivered"  # the runtime heard that its settings changed
    assert runtime.calls[-1] == ("PUT", "/agents/coach/settings", {"settings": {}})
    mine = {c["id"]: c for c in hub.get("/connections", headers=alice).json()}[conn["id"]]
    assert mine["settings_status"] == {"google": {"saved": True, "email": EMAIL}}
    others = {c["id"]: c for c in hub.get("/connections", headers=signup(hub, "bob")).json()}
    assert others[conn["id"]]["settings_status"] == {"google": {"saved": True, "email": None}}
    assert REFRESH not in hub.get("/audit", headers=USER).text

    again = callback(hub, query["state"])
    assert again.status_code == 400 and again.json()["detail"]["reason_code"] == "BAD_STATE"


def test_signing_in_before_connecting_is_kept_for_the_connection(hub, runtime):
    alice = signup(hub, "alice")
    query = start(hub, alice, agent_id="coach")
    # Google may bring the person back to a browser without the app's session: the state says who.
    r = callback(hub, query["state"])
    assert r.status_code == 200, r.text
    assert (r.json()["agent_id"], r.json()["connection_id"]) == ("coach", None)
    agent = hub.get("/agents/coach", headers=alice).json()
    assert agent["settings_status"] == {"google": {"saved": True, "email": EMAIL}}
    other = hub.get("/agents/coach", headers=USER).json()["settings_status"]
    assert other == {"google": {"saved": False, "email": None}}  # only alice signed in

    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=alice).json()
    assert conn["settings_status"] == {"google": {"saved": True, "email": EMAIL}}
    assert runtime.calls[-1][2]["connection_id"] == conn["id"]
    got = hub.get(f"/connections/{conn['id']}/oauth/google/token", headers=bearer(conn["token"]))
    assert got.status_code == 200 and got.json()["access_token"] == "ya29.n1"


def test_the_agent_borrows_short_lived_access_tokens(google):
    clock = Clock()
    with with_clock(google, clock) as hub:
        hub.post("/agents", json=coach(id="other", settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        other = hub.post("/connections", json={"agent_id": "other"}, headers=USER).json()
        not_yet = hub.get(
            f"/connections/{other['id']}/oauth/google/token", headers=bearer(other["token"])
        )
        assert not_yet.status_code == 409
        assert not_yet.json()["detail"]["reason_code"] == "GOOGLE_NOT_CONNECTED"

        conn = connected_with_google(hub)
        path, agent = f"/connections/{conn['id']}/oauth/google/token", bearer(conn["token"])
        first = hub.get(path, headers=agent).json()
        clock.now += 1000
        second = hub.get(path, headers=agent).json()
        assert first["access_token"] == second["access_token"] == "ya29.n1"  # cached
        assert second["expires_in"] == 2599 and google.issued == 1
        clock.now += 2560  # less than a minute left: a fresh one
        fresh = hub.get(path, headers=agent).json()
        assert fresh == {"access_token": "ya29.n2", "expires_in": 3599}
        assert hub.get(path, headers=USER).status_code == 401  # only the agent itself
        assert hub.get(path).status_code == 401
        assert hub.get(path, headers=bearer(other["token"])).status_code == 401  # another agent
        hub.delete(f"/connections/{conn['id']}", headers=USER)
        assert hub.get(path, headers=agent).status_code == 401  # disconnected


def test_a_revoked_login_is_forgotten(google):
    with with_clock(google, Clock()) as hub:
        conn = connected_with_google(hub)
        google.revoked = True  # the person removed the access at Google
        path = f"/connections/{conn['id']}/oauth/google/token"
        r = hub.get(path, headers=bearer(conn["token"]))
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "GOOGLE_NOT_CONNECTED"
        status = {c["id"]: c for c in hub.get("/connections", headers=USER).json()}[conn["id"]]
        assert status["settings_status"] == {"google": {"saved": False, "email": None}}


def test_clearing_the_google_setting_disconnects_the_account(google):
    with with_clock(google, Clock()) as hub:
        conn = connected_with_google(hub)
        path = f"/connections/{conn['id']}/settings"
        r = hub.put(path, json={"settings": {"google": None}}, headers=USER)
        assert r.json()["settings_status"] == {"google": {"saved": False, "email": None}}
        token = f"/connections/{conn['id']}/oauth/google/token"
        assert hub.get(token, headers=bearer(conn["token"])).status_code == 409


def test_the_state_is_checked(hub, google):
    alice, bob = signup(hub, "alice"), signup(hub, "bob")
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=alice).json()
    started = hub.post("/oauth/google/start", json={"connection_id": conn["id"]}, headers=bob)
    assert started.status_code == 403  # alice's connection
    state = start(hub, alice, connection_id=conn["id"])["state"]
    body, mac = state.split(".")
    forged = json.loads(base64.urlsafe_b64decode(body + "=="))
    forged["u"] = "bob"
    fake = base64.urlsafe_b64encode(json.dumps(forged).encode()).decode().rstrip("=")
    r = callback(hub, f"{fake}.{mac}")
    assert r.status_code == 400 and r.json()["detail"]["reason_code"] == "BAD_STATE"
    assert callback(hub, state, who=bob).status_code == 403  # another person's session
    assert google.calls == []  # no code was traded
    wrong = callback(hub, state, code="bad-code", who=alice)
    assert (
        wrong.status_code == 409 and wrong.json()["detail"]["reason_code"] == "GOOGLE_NOT_CONNECTED"
    )
    root = hub.post("/oauth/google/start", json={"agent_id": "root"}, headers=alice)
    assert root.status_code == 422  # asks for no Google account
    both = {"agent_id": "coach", "connection_id": conn["id"]}
    assert hub.post("/oauth/google/start", json=both, headers=alice).status_code == 422


def test_an_expired_state_is_refused(google):
    clock = Clock()
    with with_clock(google, clock) as hub:
        hub.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        state = start(hub, USER, agent_id="coach")["state"]
        payload = json.loads(base64.urlsafe_b64decode(state.split(".")[0] + "=="))
        assert set(payload) == {"u", "n", "e", "a", "d"} and payload["u"] == "home_user"
        assert payload["d"] == CLIENT.redirect_uri  # the redirect address the code is traded with
        clock.now += 601  # 10 minutes
        r = callback(hub, state)
        assert r.status_code == 400 and r.json()["detail"]["reason_code"] == "BAD_STATE"
        assert google.calls == []


def test_the_calendar_scope_must_be_granted(hub, google):
    google.scope = "openid https://www.googleapis.com/auth/userinfo.email"  # unticked at Google
    r = callback(hub, start(hub, USER, agent_id="coach")["state"], who=USER)
    assert r.status_code == 422 and r.json()["detail"]["reason_code"] == "GOOGLE_SCOPE_MISSING"


def test_without_a_google_client_the_screens_are_asked_for_one():
    app = create_app(CONFIG, "sqlite://", sync_cards=False, options=Options(hub_secret=SECRET))
    with TestClient(app) as hub:
        hub.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        r = hub.post("/oauth/google/start", json={"agent_id": "coach"}, headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "GOOGLE_NOT_SET_UP"
        assert callback(hub, "s.t", who=USER).status_code == 409
        setup = hub.get("/oauth/google/setup", headers=USER).json()
        assert setup["configured"] is False and setup["source"] is None
        assert setup["redirect_uri"].endswith("/api/oauth/google/callback")
        assert CALENDAR_SCOPE in setup["scopes"] and GMAIL_SCOPE in setup["scopes"]
    no_secret = create_app(CONFIG, "sqlite://", sync_cards=False, options=Options())
    with TestClient(no_secret) as hub:
        hub.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        r = hub.post("/oauth/google/start", json={"agent_id": "coach"}, headers=USER)
        assert r.status_code == 503 and r.json()["detail"]["reason_code"] == "GOOGLE_NOT_CONFIGURED"
    assert Options.from_env({"GOOGLE_OAUTH_CLIENT_ID": "x"}).google is None  # needs the secret
    env = {"GOOGLE_OAUTH_CLIENT_ID": "x", "GOOGLE_OAUTH_CLIENT_SECRET": "y", "HUB_SECRET": "s"}
    opts = Options.from_env(env)
    assert opts.google is not None and opts.google.redirect_uri.endswith(
        "/api/oauth/google/callback"
    )
    assert (
        Options.from_env({"GOOGLE_OAUTH_REDIRECT_URI": "https://x.example/cb"}).google_redirect_uri
        == "https://x.example/cb"
    )


STORED = GoogleClient(
    "1234567890-abcdefg.apps.googleusercontent.com",
    "stored-secret-123456",
    "https://cloud.example/api/oauth/google/callback",
)


class StoredGoogle:
    """The token endpoint for the client set through the Hub; `scope` is what Google grants."""

    def __init__(self, scope: str) -> None:
        self.scope = scope
        self.seen: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.seen.append(form)
        assert (form["client_id"], form["client_secret"]) == (
            STORED.client_id,
            STORED.client_secret,
        )
        claims = {"iss": "https://accounts.google.com", "aud": STORED.client_id, "email": EMAIL}
        part = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return httpx.Response(
            200,
            json={
                "access_token": "ya29.stored",
                "expires_in": 3599,
                "refresh_token": REFRESH,
                "scope": self.scope,
                "id_token": f"h.{part}.s",
            },
        )


def test_the_client_is_set_once_through_the_hub_and_asks_for_the_agents_scopes(caplog):
    caplog.set_level(logging.DEBUG)
    fake = StoredGoogle(f"openid email {GMAIL_SCOPE}")
    opts = Options(
        hub_secret=SECRET,
        google_transport=httpx.MockTransport(fake),
        google_redirect_uri=STORED.redirect_uri,
    )
    gmail = [{**GOOGLE_SCHEMA[0], "label": "Google 계정 (Gmail 읽기)", "scopes": [GMAIL_SCOPE]}]
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts)) as hub:
        assert (
            hub.post("/agents", json=coach(settings_schema=gmail), headers=STUDIO).status_code
            == 201
        )
        bad = hub.put(
            "/oauth/google/setup", json={"client_id": "x", "client_secret": "y"}, headers=USER
        )
        assert bad.status_code == 422 and bad.json()["detail"]["reason_code"] == "BAD_CLIENT"
        alice = signup(hub, "alice")
        body = {"client_id": STORED.client_id, "client_secret": STORED.client_secret}
        r = hub.put("/oauth/google/setup", json=body, headers=alice)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["configured"] is True and out["source"] == "hub" and out["set_by"] == "alice"
        assert STORED.client_secret not in r.text and STORED.client_id not in r.text
        bob = signup(hub, "bob")
        taken = hub.put("/oauth/google/setup", json=body, headers=bob)
        assert taken.status_code == 403 and taken.json()["detail"]["reason_code"] == "NOT_SETTER"
        assert hub.put("/oauth/google/setup", json=body, headers=USER).status_code == 200  # config
        query = start(hub, USER, agent_id="coach", return_to="home")
        assert query["client_id"] == STORED.client_id and GMAIL_SCOPE in query["scope"].split()
        assert CALENDAR_SCOPE not in query["scope"].split()  # only what the agent asks for
        r = callback(hub, query["state"])
        assert r.status_code == 200, r.text
        assert r.json()["return_to"] == "home" and r.json()["connection_id"] is None
        # Google let the person untick Gmail: the login is refused, saying which permission.
        fake.scope = f"openid email {CALENDAR_SCOPE}"
        r = callback(hub, start(hub, USER, agent_id="coach")["state"])
        assert r.status_code == 422 and "Gmail 읽기" in r.json()["detail"]["message"]
        r = hub.post(
            "/agents",
            json=coach(
                id="odd",
                settings_schema=[{**GOOGLE_SCHEMA[0], "scopes": ["https://mail.google.com/"]}],
            ),
            headers=STUDIO,
        )
        assert r.status_code == 422  # only the read-only scopes the Hub knows
    lines = [rec.getMessage() for rec in caplog.records]
    assert not any(STORED.client_secret in line or REFRESH in line for line in lines)
    env_opts = Options(hub_secret=SECRET, google=CLIENT)
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=env_opts)) as hub:
        r = hub.put("/oauth/google/setup", json=body, headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "CONFIGURED_BY_ENV"
        assert hub.get("/oauth/google/setup", headers=USER).json()["source"] == "env"


def test_codes_tokens_and_addresses_never_reach_the_logs(hub, caplog):
    caplog.set_level(logging.DEBUG)
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=USER).json()
    callback(hub, start(hub, USER, connection_id=conn["id"])["state"], code="bad-code")
    callback(hub, start(hub, USER, connection_id=conn["id"])["state"])
    hub.get(f"/connections/{conn['id']}/oauth/google/token", headers=bearer(conn["token"]))
    logged = caplog.text
    for secret in ("good-code", "bad-code", REFRESH, "ya29", EMAIL, CLIENT.client_secret):
        assert secret not in logged
    assert conn["token"] not in logged


def test_a_sign_in_comes_back_to_the_site_it_started_from():
    cloud = "https://cloud.example/api/oauth/google/callback"
    phone = "https://phone.example/home/api/oauth/google/callback"
    fake = StoredGoogle(f"openid email {CALENDAR_SCOPE}")
    two = GoogleClient(STORED.client_id, STORED.client_secret, f"{cloud}, {phone}")
    opts = Options(hub_secret=SECRET, google=two, google_transport=httpx.MockTransport(fake))
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts)) as hub:
        hub.post("/agents", json=coach(settings_schema=GOOGLE_SCHEMA), headers=STUDIO)
        setup = hub.get("/oauth/google/setup", headers=USER).json()
        assert setup["redirect_uris"] == [cloud, phone] and setup["redirect_uri"] == cloud
        q = start(hub, USER, agent_id="coach", origin="https://phone.example")
        assert q["redirect_uri"] == phone
        assert callback(hub, q["state"]).status_code == 200
        assert fake.seen[-1]["redirect_uri"] == phone  # traded with the same address
        assert (
            start(hub, USER, agent_id="coach", origin="https://elsewhere.example")["redirect_uri"]
            == cloud
        )


def test_an_agent_that_makes_events_asks_for_calendar_events():
    from agenthub.settings import CALENDAR_EVENTS_SCOPE

    fake = StoredGoogle(f"openid email {CALENDAR_EVENTS_SCOPE}")
    opts = Options(hub_secret=SECRET, google=STORED, google_transport=httpx.MockTransport(fake))
    events = [
        {
            **GOOGLE_SCHEMA[0],
            "label": "Google 계정 (캘린더 일정 만들기)",
            "scopes": [CALENDAR_EVENTS_SCOPE],
        }
    ]
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts)) as hub:
        assert (
            hub.post("/agents", json=coach(settings_schema=events), headers=STUDIO).status_code
            == 201
        )
        q = start(hub, USER, agent_id="coach")
        assert q["scope"].split() == ["openid", "email", CALENDAR_EVENTS_SCOPE]
        assert callback(hub, q["state"]).status_code == 200
        fake.scope = f"openid email {CALENDAR_SCOPE}"  # only read was granted
        r = callback(hub, start(hub, USER, agent_id="coach")["state"])
        assert r.status_code == 422 and "캘린더 일정 만들기" in r.json()["detail"]["message"]
