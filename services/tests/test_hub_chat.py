"""People's chats through the Hub (POST /agents/{id}/chat, agenthub/chat.py): LG Home Agent via
the home runner, Studio agents via their runtime, external agents over A2A v1.0."""

import hashlib
import hmac
import json
import time
from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, STUDIO, USER, bearer
from test_hub_settings import SECRET, coach

from agenthub.context import Options
from agenthub.main import create_app
from homeconfig import load_config

CONFIG = load_config(env=ENV)
TABLE = "오늘 기록\n| 시각 | 혈당 |\n|---|---|\n| 19:10 | 높음 |\n"


class Runner:
    """A runner's control API: answers /chat from a script, records the calls."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[str, str, dict | None]] = []
        self.chat: list[httpx.Response | Exception] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer t-runtime"
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if request.url.path == "/chat":
            answer = self.chat.pop(0) if self.chat else httpx.Response(200, json={"reply": "네"})
            if isinstance(answer, Exception):
                raise answer
            return answer
        return httpx.Response(200, json={"ok": True})


def card(url: str, **extra) -> dict:
    return {
        "name": "notes",
        "description": "Notes agent",
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "skills": [{"id": "notes", "name": "Notes", "description": "notes", "tags": []}],
        **extra,
    }


class Agent:
    """An external A2A v1.0 agent: its card, and JSON-RPC answers from `reply(method, params)`."""

    def __init__(self, card_url: str, card: dict, reply: Callable[[str, dict], dict]) -> None:
        self.card_url, self.card, self.reply = card_url, card, reply
        self.requests: list[tuple[httpx.Request, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            ok = str(request.url) == self.card_url
            return httpx.Response(200, json=self.card) if ok else httpx.Response(404)
        body = json.loads(request.content)
        self.requests.append((request, body))
        assert body["jsonrpc"] == "2.0" and request.headers["a2a-version"] == "1.0"
        answer = self.reply(body["method"], body["params"])
        if "status" in answer:
            return httpx.Response(answer["status"])
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], **answer})


def text_message(text: str, context: str = "ctx-1") -> dict:
    return {
        "result": {
            "message": {
                "messageId": "m1",
                "contextId": context,
                "role": "ROLE_AGENT",
                "parts": [{"text": text}],
            }
        }
    }


def hub_for(
    agent: Agent | None = None, runner: Runner | None = None, home: Runner | None = None, **options
):
    transport = httpx.MockTransport(agent) if agent else None
    opts = Options(
        hub_secret=SECRET,
        a2a_transport=transport,
        home_runner_url="http://home:18700" if home else None,
        home_runner_transport=httpx.MockTransport(home) if home else None,
        **options,
    )
    kw = (
        {"launcher_url": "http://runtime:18700", "launcher_transport": httpx.MockTransport(runner)}
        if runner
        else {}
    )
    app = create_app(
        CONFIG, "sqlite://", sync_cards=False, card_transport=transport, options=opts, **kw
    )
    return TestClient(app)


def discover_and_connect(hub: TestClient, url: str, settings: dict | None = None) -> dict:
    r = hub.post("/agents/discover", json={"card_url": url}, headers=USER)
    assert r.status_code == 201, r.text
    body = {"agent_id": r.json()["id"]} | ({"settings": settings} if settings else {})
    conn = hub.post("/connections", json=body, headers=USER)
    assert conn.status_code == 201, conn.text
    return conn.json()


def direct(reply: str, state: str | None, agent: str = "notes") -> dict:
    """The reply of a chat with one agent (not routed)."""
    return {
        "reply": reply,
        "state": state,
        "agent_id": agent,
        "agent_name": agent,
        "routed": False,
        "reason": None,
        "connected": [],
        "trace": [],  # only the routed chat of LG Home Agent tells how
        "consulted": [],
    }


def say(hub: TestClient, agent_id: str, message: str = "안녕", who: dict = USER) -> httpx.Response:
    return hub.post(f"/agents/{agent_id}/chat", json={"message": message}, headers=who)


def test_lg_home_agent_answers_through_the_home_runner():
    home, runtime = Runner("home"), Runner("runtime")
    home.chat.append(httpx.Response(200, json={"reply": "거실 조명을 켰어요"}))
    with hub_for(runner=runtime, home=home) as hub:
        r = say(hub, "root", "거실 조명 켜 줘")
        assert r.status_code == 200 and r.json() == {
            "reply": "거실 조명을 켰어요",
            "state": None,
            "agent_id": "root",
            "agent_name": "LG Home Agent",
            "routed": False,  # nobody else to ask: LG Home Agent answers as before
            "reason": None,
            "connected": [],
            "trace": [
                {
                    "from": "hub",
                    "to": "root",
                    "kind": "route",
                    "label": "모든 요청은 LG Home Agent가 먼저 받아요",
                }
            ],
            "consulted": [],
        }
    ((method, path, body),) = home.calls
    assert (method, path) == ("POST", "/chat") and len(body.pop("turn")) == 32
    assert body == {
        "id": "root",
        "port": 19040,
        "session": "hub-home_user",
        "message": "거실 조명 켜 줘",
    }
    assert runtime.calls == []  # the cloud runtime runs only Studio's agents


def test_a_studio_agent_answers_through_its_runtime_and_is_relaunched_if_lost():
    runtime = Runner("runtime")
    with hub_for(runner=runtime) as hub:
        hub.post("/agents", json=coach(settings_schema=[]), headers=STUDIO)
        assert say(hub, "coach").json()["detail"]["reason_code"] == "NOT_CONNECTED"
        conn = hub.post("/connections", json={"agent_id": "coach"}, headers=USER).json()
        old = conn["token"]
        r = say(hub, "coach", "오늘 운동 뭐 해?")
        assert r.status_code == 200 and r.json()["reply"] == "네"
        assert runtime.calls[-1] == (
            "POST",
            "/chat",
            {"id": "coach", "session": "hub-home_user", "message": "오늘 운동 뭐 해?"},
        )

        runtime.chat.append(httpx.Response(409, json={"error": "connect it first"}))  # restarted
        r = say(hub, "coach")
        assert r.status_code == 200 and r.json()["reply"] == "네"
        launched = [c for c in runtime.calls if c[1] == "/launch"][-1][2]
        assert launched["token"] != old and launched["connection_id"] == conn["id"]
        verify = hub.post(
            "/tokens/verify", json={"token": launched["token"]}, headers=bearer("t-runtime")
        )
        assert verify.json()["agent_id"] == "coach"
        gone = hub.post("/tokens/verify", json={"token": old}, headers=bearer("t-runtime"))
        assert gone.json()["active"] is False
        assert "relaunch" in [a["action"] for a in hub.get("/audit", headers=USER).json()]

        runtime.chat.append(httpx.ReadTimeout("slow"))
        assert say(hub, "coach").status_code == 504
        runtime.chat.append(httpx.Response(500))
        assert say(hub, "coach").json()["detail"]["reason_code"] == "AGENT_UNREACHABLE"
        audit = hub.get("/audit", headers=USER).text
        assert "오늘 운동" not in audit  # chat text is not recorded


def test_the_hub_reads_a_studio_agents_card_from_the_runtime_inside_the_cloud():
    seen: list[str] = []

    def runtime(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=card("https://d1.cloudfront.example/agents/coach/a2a/v1"))

    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=httpx.MockTransport(runtime),
        launcher_url="http://runtime.swe.internal:18700",
        launcher_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
    )
    with TestClient(app) as hub:
        hub.post("/agents", json=coach(settings_schema=[]), headers=STUDIO)
        assert hub.post("/agents/coach/refresh", headers=USER).status_code == 200
    assert seen == ["http://runtime.swe.internal:18700/agents/coach/.well-known/agent-card.json"]


def test_an_external_agent_continues_the_conversation_with_its_context():
    contexts: list[str | None] = []

    def reply(method: str, params: dict) -> dict:
        contexts.append(params["message"].get("contextId"))
        assert params["message"]["role"] == "ROLE_USER"
        assert params["message"]["parts"] == [{"text": "안녕"}]
        return text_message(TABLE)

    # inference-gateway ADK style: the card at the root, JSON-RPC at POST /a2a
    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a"), reply
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")
        first = say(hub, "notes")
        assert first.status_code == 200 and first.json() == direct(TABLE, None)
        second = say(hub, "notes")
        alice = hub.post(
            "/auth/signup", json={"username": "alice", "name": "앨", "password": "secret1"}
        )
        say(hub, "notes", who=bearer(alice.json()["token"]))  # her own conversation
    assert contexts == [None, "ctx-1", None]
    assert second.json()["reply"] == TABLE  # multi-line text and tables come back as they are
    assert {str(r.url) for r, _ in agent.requests} == {"http://notes.test/a2a"}


def test_a_working_task_is_polled_until_it_is_done():
    asked: list[str] = []

    def reply(method: str, params: dict) -> dict:
        asked.append(method)
        if method == "SendMessage":
            return {
                "result": {
                    "task": {
                        "id": "t1",
                        "contextId": "c1",
                        "status": {"state": "TASK_STATE_WORKING"},
                    }
                }
            }
        assert params == {"id": "t1"}
        if asked.count("GetTask") < 3:
            return {
                "result": {"id": "t1", "contextId": "c1", "status": {"state": "TASK_STATE_WORKING"}}
            }
        return {
            "result": {
                "id": "t1",
                "contextId": "c1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [
                    {"artifactId": "a", "parts": [{"text": "정리했어요"}, {"data": {"x": 1}}]}
                ],
            }
        }

    waits: list[float] = []
    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a/v1"), reply
    )
    with hub_for(agent, sleep=waits.append) as hub:
        discover_and_connect(hub, "http://notes.test")
        r = say(hub, "notes")
    assert r.json() == direct("정리했어요", "TASK_STATE_COMPLETED")
    assert asked == ["SendMessage", "GetTask", "GetTask", "GetTask"]
    assert waits == [1.0, 2.0, 4.0]


def test_a_task_that_never_finishes_times_out():
    def reply(method: str, params: dict) -> dict:
        task = {"id": "t1", "status": {"state": "TASK_STATE_SUBMITTED"}}
        return {"result": {"task": task} if method == "SendMessage" else task}

    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a/v1"), reply
    )
    with hub_for(agent, chat_budget=0.05, poll_every=0.01, sleep=time.sleep) as hub:
        discover_and_connect(hub, "http://notes.test")
        r = say(hub, "notes")
    assert r.status_code == 504 and r.json()["detail"]["reason_code"] == "AGENT_TIMEOUT"


def test_a_question_from_the_agent_is_answered_in_the_same_task():
    sent: list[dict] = []

    def reply(method: str, params: dict) -> dict:
        sent.append(params["message"])
        if len(sent) == 1:
            status = {
                "state": "TASK_STATE_INPUT_REQUIRED",
                "message": {"role": "ROLE_AGENT", "parts": [{"text": "어느 날짜요?"}]},
            }
            return {"result": {"task": {"id": "t9", "contextId": "c9", "status": status}}}
        done = {"state": "TASK_STATE_COMPLETED"}
        artifacts = [{"artifactId": "a", "parts": [{"text": "12월 1일로 잡았어요"}]}]
        return {
            "result": {
                "task": {"id": "t9", "contextId": "c9", "status": done, "artifacts": artifacts}
            }
        }

    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a/v1"), reply
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")
        question = say(hub, "notes", "약속 잡아 줘").json()
        answer = say(hub, "notes", "12월 1일").json()
        after = say(hub, "notes", "고마워").json()
    assert question == direct("어느 날짜요?", "TASK_STATE_INPUT_REQUIRED")
    assert answer["reply"] == "12월 1일로 잡았어요"
    assert (sent[1]["taskId"], sent[1]["contextId"]) == ("t9", "c9")
    assert "taskId" not in sent[2] and sent[2]["contextId"] == "c9"  # that task is over
    assert after["state"] == "TASK_STATE_COMPLETED"


def test_a_forgotten_context_starts_a_new_conversation():
    calls: list[dict] = []

    def reply(method: str, params: dict) -> dict:
        calls.append(params["message"])
        if params["message"].get("contextId") == "ctx-1" and len(calls) == 2:
            return {"error": {"code": -32001, "message": "Task not found"}}
        return text_message("새로 시작했어요")

    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a/v1"), reply
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")
        say(hub, "notes")
        r = say(hub, "notes")
    assert r.status_code == 200 and r.json()["reply"] == "새로 시작했어요"
    assert [m.get("contextId") for m in calls] == [None, "ctx-1", None]


def test_credentials_from_settings_and_the_partner_key():
    schemes = {"ApiKey": {"apiKeySecurityScheme": {"location": "header", "name": "X-API-Key"}}}
    secured = card("http://notes.test/a2a/v1", securitySchemes=schemes)
    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", secured, lambda m, p: text_message("ok")
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test", {"apikey": "k-123"})
        assert say(hub, "notes").status_code == 200
    assert agent.requests[-1][0].headers["x-api-key"] == "k-123"

    health = Agent(
        "http://health:9103/.well-known/agent-card.json",
        card("http://health:9103/a2a/v1"),
        lambda m, p: text_message("혈당은 안정적이에요"),
    )
    with hub_for(health, partner_hosts=frozenset({"health"})) as hub:
        conn = discover_and_connect(hub, "http://health:9103")
        r = say(hub, "notes")
        assert r.status_code == 200, r.text
    key = hmac.new(SECRET.encode(), conn["id"].encode(), hashlib.sha256).hexdigest()
    assert health.requests[-1][0].headers["authorization"] == f"Bearer {key}"


def test_a_required_google_login_must_be_connected_first():
    google = {
        "g": {
            "oauth2SecurityScheme": {
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": "https://accounts.google.com/o/oauth2/v2/auth"
                    }
                }
            }
        }
    }
    secured = card(
        "http://notes.test/a2a/v1",
        securitySchemes=google,
        securityRequirements=[{"schemes": {"g": {"list": []}}}],
    )
    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", secured, lambda m, p: text_message("ok")
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")  # a Google login may follow connecting
        r = say(hub, "notes")
    assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "SETTINGS_MISSING"
    assert agent.requests == []


@pytest.mark.parametrize(
    "answer, status, reason",
    [
        ({"status": 401}, 502, "AGENT_UNAUTHORIZED"),
        ({"status": 500}, 502, "AGENT_UNREACHABLE"),
        ({"error": {"code": -32603, "message": "boom"}}, 502, "AGENT_ERROR"),
        ({"result": {"neither": 1}}, 502, "AGENT_UNREACHABLE"),
    ],
)
def test_failures_are_reported(answer, status, reason):
    agent = Agent(
        "http://notes.test/.well-known/agent-card.json",
        card("http://notes.test/a2a/v1"),
        lambda m, p: answer,
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")
        r = say(hub, "notes")
    assert r.status_code == status and r.json()["detail"]["reason_code"] == reason


def test_an_unreachable_external_agent():
    def down(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=card("http://notes.test/a2a/v1"))
        raise httpx.ConnectError("refused")

    opts = Options(hub_secret=SECRET, a2a_transport=httpx.MockTransport(down))
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=httpx.MockTransport(down),
        options=opts,
    )
    with TestClient(app) as hub:
        discover_and_connect(hub, "http://notes.test")
        r = say(hub, "notes")
    assert r.status_code == 502 and r.json()["detail"]["reason_code"] == "AGENT_UNREACHABLE"


# --- photos ---------------------------------------------------------------------------------------

PHOTO = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD"


def test_a_photo_goes_to_the_agent_that_answers_and_nowhere_else():
    home = Runner("home")
    with hub_for(home=home) as hub:
        r = hub.post(
            "/agents/root/chat",
            json={"message": "이거 뭐야?", "images": [PHOTO]},
            headers=USER,
        )
        assert r.status_code == 200, r.text
        route = hub.post(
            "/agents/root/route", json={"message": "이거 뭐야?", "photos": 1}, headers=USER
        )
        assert route.status_code == 200 and route.json()["agent_id"] == "root"
    assert home.calls[-1][2]["images"] == [PHOTO]  # the runner reads it with the words


def test_an_external_agent_gets_the_photo_as_an_a2a_file_part():
    seen: list[list[dict]] = []

    def reply(method: str, params: dict) -> dict:
        seen.append(params["message"]["parts"])
        return text_message("떡볶이네요")

    agent = Agent(
        "http://notes.test/.well-known/agent-card.json", card("http://notes.test/a2a"), reply
    )
    with hub_for(agent) as hub:
        discover_and_connect(hub, "http://notes.test")
        r = hub.post(
            "/agents/notes/chat", json={"message": "먹어도 돼?", "images": [PHOTO]}, headers=USER
        )
        assert r.status_code == 200 and r.json()["reply"] == "떡볶이네요"
    assert seen == [
        [
            {"text": "먹어도 돼?"},
            {"raw": PHOTO.split(",", 1)[1], "mediaType": "image/jpeg", "filename": "photo-1.jpg"},
        ]
    ]


@pytest.mark.parametrize(
    "images",
    [
        ["https://example.com/a.jpg"],  # only the photo itself, never an address to fetch
        ["data:image/svg+xml;base64,PHN2Zz4="],
        [PHOTO] * 4,
    ],
)
def test_only_up_to_three_photos_of_the_known_kinds(images):
    with hub_for(home=Runner("home")) as hub:
        r = hub.post("/agents/root/chat", json={"message": "봐 줘", "images": images}, headers=USER)
        assert r.status_code == 422
