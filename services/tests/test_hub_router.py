"""The routed chat of LG Home Agent (POST /agents/root/chat, agenthub/router.py): the Hub picks who
answers each message from the Agent Cards the person can see (Claude Haiku, or keywords), connects
that agent with its context: grants only if it is not connected yet, and passes the message on."""

import hashlib
import hmac
import json
import logging
from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, USER, bearer
from test_hub_chat import Runner

from agenthub.context import Options
from agenthub.main import create_app
from agenthub.options import HubOptions
from agenthub.router import Candidate, Hints, Skill, candidate, keywords
from homeconfig import load_config

CONFIG = load_config(env=ENV)
SECRET = "router-secret"
PARTNER_HOSTS = frozenset({"workout", "diet", "health"})
PORTS = {"workout": 9101, "diet": 9102, "health": 9103}
HUNGRY = "안녕 나 밥먹으려고 하는데 뭘 먹으면 될까"
REASON = "식단 추천 질문이에요"


def base(agent: str) -> str:
    return f"http://{agent}:{PORTS[agent]}" if agent in PORTS else f"http://{agent}.test"


SKILLS = {
    "diet": [
        {
            "id": "diet.meal",
            "name": "Meal balance",
            "description": "Reads the meal log and shares only the meal balance",
            "tags": [
                "external",
                "field:meal_balance",
                "context:health.glucose_trend",
                "request:input_select.living_announcement",
            ],
        },
        {
            "id": "diet.recommend",
            "name": "메뉴 추천",
            "description": "오늘 먹은 식사와 혈당 흐름을 보고 다음 식사 메뉴를 추천합니다",
            "tags": ["recommend", "meals"],
            "examples": ["뭘 먹으면 될까", "저녁 뭐 먹으면 좋을까"],
        },
    ],
    "workout": [
        {
            "id": "workout.plan",
            "name": "Workout plan",
            "description": "Adjusts today's workout from health and meal context",
            "tags": [
                "external",
                "field:session_state",
                "context:health.body_state",
                "request:input_boolean.living_tv",
            ],
        },
        {
            "id": "workout.recommend",
            "name": "운동 추천",
            "description": "오늘 계획과 몸 상태를 보고 할 운동을 추천합니다",
            "tags": ["recommend", "workouts"],
            "examples": ["오늘 운동 뭐 할까", "운동 추천해 줘"],
        },
    ],
    "health": [
        {
            "id": "health.monitor",
            "name": "Health monitor",
            "description": "Watches heart rate, sleep, stress and glucose",
            "tags": [
                "external",
                "field:glucose_trend",
                "field:body_state",
                "context:diet.meal_balance",
                "request:input_boolean.bedroom_light",
            ],
        },
        {
            "id": "health.summary",
            "name": "건강 상태 요약",
            "description": "최근 기록으로 혈당과 몸 상태를 요약합니다",
            "tags": ["recommend", "glucose"],
            "examples": ["요즘 혈당 어때", "내 건강 상태 어때"],
        },
    ],
    "notes": [
        {
            "id": "notes",
            "name": "메모",
            "description": "메모를 남기고 찾아 줍니다",
            "tags": [],
            "examples": ["메모 남겨 줘"],
        }
    ],
}


def card(agent: str) -> dict:
    """A partner card (partners/partners/card.py), or a plain agent that asks for an API key."""
    out = {
        "name": agent,
        "description": f"{agent} agent",
        "supportedInterfaces": [
            {"url": f"{base(agent)}/a2a/v1", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "skills": SKILLS[agent],
    }
    if agent == "notes":
        out["securitySchemes"] = {
            "ApiKey": {"apiKeySecurityScheme": {"location": "header", "name": "X-API-Key"}}
        }
        out["securityRequirements"] = [{"schemes": {"ApiKey": {"list": []}}}]
    return out


class Agents(httpx.BaseTransport):
    """The cloud agents as the Hub sees them: cards, the token handoff and chats (TextPart)."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}  # agent -> hub_key it was handed
        self.chats: list[tuple[str, str, str]] = []  # (agent, authorization, text)
        self.handoff_status = 200
        self.home: list = []  # health: the device changes it says it asked LG Home Agent for

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        agent = request.url.host.removesuffix(".test")
        if request.method == "GET" and request.url.path == "/.well-known/agent-card.json":
            return httpx.Response(200, json=card(agent))
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/hub/connection":
            if request.method == "POST" and self.handoff_status == 200:
                self.keys[agent] = body["hub_key"]
            return httpx.Response(self.handoff_status if request.method == "POST" else 200)
        if request.url.path == "/a2a/v1":
            text = body["params"]["message"]["parts"][0]["text"]
            self.chats.append((agent, request.headers.get("authorization", ""), text))
            if agent == "diet":  # like the partners: a Task, its result DataPart with a trace
                data = {"accepted": True, "reason_code": "OK", "message": "advice"}
                task = {
                    "id": "t-diet",
                    "contextId": "ctx-diet",
                    "status": {"state": "TASK_STATE_COMPLETED"},
                    "artifacts": [
                        {
                            "artifactId": "a",
                            "parts": [{"text": "diet의 답"}, {"data": data | {"trace": STEPS}}],
                        }
                    ],
                }
                return httpx.Response(
                    200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"task": task}}
                )
            parts: list[dict] = [{"text": f"{agent}의 답"}]
            if agent == "health" and self.home:
                parts.append({"data": {"accepted": True, "reason_code": "OK", "home": self.home}})
            message = {
                "messageId": "m",
                "contextId": f"ctx-{agent}",
                "role": "ROLE_AGENT",
                "parts": parts,
            }
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"message": message}}
            )
        return httpx.Response(404)


# What the diet agent says it did: two good steps, and some the Hub must not copy.
QUERY = {"from": "diet", "to": "health", "kind": "a2a", "label": "context.query: 혈당 추세"}
ANSWER = {"from": "health", "to": "diet", "kind": "a2a", "label": "혈당 추세: 빠르게 오르는 중"}
STEPS = [
    QUERY,
    ANSWER | {"value": 211},  # an extra field is dropped
    {"from": "evil", "to": "diet", "kind": "a2a", "label": "모르는 에이전트"},
    {"from": "diet", "to": "health", "kind": "BAD KIND", "label": "x"},
    {"from": "diet", "to": "diet", "kind": "rule", "label": ""},
    {"from": "diet", "to": "diet", "kind": "rule", "label": 3},
    "not a step",
    {"from": "diet", "to": "diet", "kind": "rule", "label": "규칙으로\n메뉴를 " + "고름" * 60},
]


class Llm:
    """OpenRouter's chat completions: answers from `pick` (the request's prompt -> content)."""

    def __init__(self, pick: Callable[[str], str] | None = None) -> None:
        self.pick = pick or (lambda prompt: json.dumps({"agent": "root", "reason": "집 일"}))
        self.requests: list[dict] = []
        self.fail: Exception | int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body | {"authorization": request.headers.get("authorization")})
        if isinstance(self.fail, Exception):
            raise self.fail
        if isinstance(self.fail, int):
            return httpx.Response(self.fail)
        content = self.pick(body["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    @property
    def prompt(self) -> str:
        return self.requests[-1]["messages"][1]["content"]


def answer(agent: str, reason: str = REASON) -> Callable[[str], str]:
    return lambda prompt: json.dumps({"agent": agent, "reason": reason}, ensure_ascii=False)


def hub_with(
    agents: Agents, llm: Llm | None = None, home: Runner | None = None, **router
) -> TestClient:
    transport = httpx.MockTransport(agents.handle_request)
    options = Options(
        hub_secret=SECRET,
        partner_hosts=PARTNER_HOSTS,
        a2a_transport=transport,
        home_runner_url="http://home:18700",
        home_runner_transport=httpx.MockTransport(home or Runner("home")),
    )
    hub_options = HubOptions(
        secret=SECRET,
        partner_hosts=PARTNER_HOSTS,
        agent_transport=transport,
        router_key="or-key" if llm is not None else "",
        router_transport=httpx.MockTransport(llm) if llm is not None else None,
        **router,
    )
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        card_transport=transport,
        options=options,
        hub_options=hub_options,
    )
    return TestClient(app)


def discover(hub: TestClient, *agents: str, who: dict = USER) -> None:
    for agent in agents:
        r = hub.post("/agents/discover", json={"card_url": base(agent)}, headers=who)
        assert r.status_code == 201, r.text


def say(hub: TestClient, message: str, who: dict = USER) -> httpx.Response:
    return hub.post("/agents/root/chat", json={"message": message}, headers=who)


def answered(r) -> str:
    """Who answered the person first: the agent the Hub consulted, else LG Home Agent itself
    (a consulted agent's turn is closed by LG Home Agent: `agent_id` is then root)."""
    body = r if isinstance(r, dict) else r.json()
    return (body.get("consulted") or {}).get("agent_id") or body["agent_id"]


CLOSING = [
    {
        "from": "hub",
        "to": "root",
        "kind": "chat",
        "label": "마무리 요청: 요청 문장만 전달 (답 내용 제외)",
    },
    {
        "from": "root",
        "to": "user",
        "kind": "chat",
        "label": "LG Home Agent가 집 상태를 확인하고 마지막 답",
    },
]


def key(connection_id: str) -> str:
    return hmac.new(SECRET.encode(), connection_id.encode(), hashlib.sha256).hexdigest()


def test_routed_to_the_diet_agent_which_is_connected_for_the_person():
    agents, llm, home = Agents(), Llm(answer("diet")), Runner("home")
    with hub_with(agents, llm, home) as hub:
        discover(hub, "diet", "workout", "health")
        r = say(hub, HUNGRY)
        assert r.status_code == 200, r.text
        conn = hub.get("/connections?agent_id=diet&active=true", headers=USER).json()[0]
        audit = hub.get("/audit", headers=USER).json()
    long_label = "규칙으로 메뉴를 " + "고름" * 60
    assert (
        r.json()
        == {
            "reply": "네",  # LG Home Agent closes the turn (the home runner's answer)
            "state": None,
            "agent_id": "root",
            "agent_name": "LG Home Agent",
            "routed": True,
            "reason": REASON,
            "connected": [
                {"id": "diet", "name": "diet", "permissions": ["context:health.glucose_trend"]}
            ],
            "trace": [
                {
                    "from": "hub",
                    "to": "diet",
                    "kind": "catalog",
                    "label": "Agent Card에서 '메뉴 추천' 스킬을 찾음",
                },
                {
                    "from": "hub",
                    "to": "diet",
                    "kind": "connect",
                    "label": "우리 집에 연결 (기기 권한 없음)",
                },
                {
                    "from": "root",
                    "to": "diet",
                    "kind": "a2a",
                    "label": "A2A SendMessage로 질문 전달",
                },
                QUERY,
                ANSWER,  # without its extra field
                {"from": "diet", "to": "diet", "kind": "rule", "label": long_label[:80]},
                {"from": "diet", "to": "root", "kind": "a2a", "label": "답 (TASK_STATE_COMPLETED)"},
                *CLOSING,
            ],
            "consulted": {
                "agent_id": "diet",
                "agent_name": "diet",
                "reply": "diet의 답",
                "state": "TASK_STATE_COMPLETED",
            },
        }
    )
    # The diet agent got the token handed over and the person's words, signed with its hub_key.
    assert agents.keys["diet"] == key(conn["id"])
    assert agents.chats == [("diet", f"Bearer {key(conn['id'])}", HUNGRY)]
    # LG Home Agent closed the turn: it got the person's words, never the diet agent's answer.
    assert len(home.calls) == 1
    brief = home.calls[0][2]["message"]
    assert brief.startswith("[에이전트 답 마무리]") and HUNGRY in brief
    assert "diet의 답" not in brief and "기기 변경을 요청하지 않았어요" in brief
    connect = next(a for a in audit if a["action"] == "connect" and a["agent_id"] == "diet")
    assert connect["detail"] == "auto: chat" and connect["actor"] == "home_user"

    # What the LLM saw: every card's skills and examples, not the machine tags.
    sent = llm.requests[0]
    assert sent["model"] == "anthropic/claude-haiku-5.5" and sent["temperature"] == 0
    assert sent["authorization"] == "Bearer or-key"
    assert "뭘 먹으면 될까" in llm.prompt and "운동 추천" in llm.prompt and HUNGRY in llm.prompt
    assert '"id": "root"' in llm.prompt
    for machine in ("request:", "context:", "field:", '"external"'):
        assert machine not in llm.prompt, machine


def test_an_auto_connect_grants_context_fields_only_never_devices():
    agents = Agents()
    with hub_with(agents, Llm(answer("health"))) as hub:
        discover(hub, "diet", "workout", "health")
        r = say(hub, "요즘 혈당 어때")
        assert answered(r) == "health"
        conn = hub.get("/connections?agent_id=health&active=true", headers=USER).json()[0]
        assert conn["permissions"] == ["context:diet.meal_balance"]
        assert r.json()["connected"][0]["permissions"] == conn["permissions"]
        assert not [p for p in conn["permissions"] if not p.startswith("context:")]
        owners = hub.get("/ownership", headers=bearer("t-runtime")).json()
        assert set(owners.values()) == {"root"}  # no device changed hands
        # Asked again: already connected, nothing more is added.
        again = say(hub, "내 건강 상태 어때")
        assert again.json()["routed"] and again.json()["connected"] == []
        conns = hub.get("/connections?agent_id=health", headers=USER).json()
        assert len(conns) == 1


def test_a_grant_on_an_agent_the_hub_does_not_know_is_left_out():
    with hub_with(Agents(), Llm(answer("diet"))) as hub:
        discover(hub, "diet")  # health is not registered
        r = say(hub, HUNGRY)
        assert r.status_code == 200 and r.json()["connected"][0]["permissions"] == []


def test_keywords_decide_when_the_llm_fails():
    for failure in (httpx.ConnectTimeout("slow"), 500):
        agents, llm = Agents(), Llm(answer("diet"))
        llm.fail = failure
        with hub_with(agents, llm) as hub:
            discover(hub, "diet", "workout", "health")
            r = say(hub, HUNGRY)
        assert r.status_code == 200, r.text
        assert answered(r) == "diet" and r.json()["routed"] is True
        assert len(llm.requests) == 1 and agents.chats[0][0] == "diet"


def test_an_llm_answer_that_is_not_a_candidate_falls_back_to_keywords():
    for content in ("diet 에이전트요", '{"agent": "ghost"}', '{"agent": 3}', "{oops}"):
        agents = Agents()
        with hub_with(agents, Llm(lambda prompt, c=content: c)) as hub:
            discover(hub, "diet", "workout", "health")
            r = say(hub, "오늘 운동 뭐 할까")
        assert answered(r) == "workout", content


def test_without_a_key_or_with_hub_router_off_only_keywords_decide():
    llm = Llm(answer("health"))
    with hub_with(Agents(), llm, router=False) as hub:
        discover(hub, "diet", "workout", "health")
        assert answered(say(hub, HUNGRY)) == "diet"
    assert llm.requests == []
    with hub_with(Agents()) as hub:  # no OPENROUTER_API_KEY
        discover(hub, "diet", "workout", "health")
        assert answered(say(hub, "오늘 운동 뭐 할까")) == "workout"


def test_an_agent_that_needs_settings_is_not_connected():
    agents, home = Agents(), Runner("home")
    with hub_with(agents, Llm(answer("notes", "메모 요청이에요")), home) as hub:
        discover(hub, "notes")
        r = say(hub, "메모 남겨 줘")
        assert r.status_code == 200, r.text
        assert hub.get("/connections?agent_id=notes", headers=USER).json() == []
    assert r.json()["agent_id"] == "root" and r.json()["routed"] is False
    assert r.json()["connected"] == [] and r.json()["reason"] == "메모 요청이에요"
    assert "notes 에이전트" in r.json()["reply"] and "설정" in r.json()["reply"]
    assert agents.chats == [] and home.calls == []
    assert [s["kind"] for s in r.json()["trace"]] == ["catalog", "connect"]
    assert r.json()["trace"][1]["label"] == "설정이 필요해 연결하지 않음"


def test_a_failed_handoff_leaves_nothing_connected():
    agents = Agents()
    agents.handoff_status = 503
    with hub_with(agents, Llm(answer("diet"))) as hub:
        discover(hub, "diet")
        r = say(hub, HUNGRY)
        conns = hub.get("/connections?agent_id=diet", headers=USER).json()
    assert r.json()["agent_id"] == "root" and "설정" in r.json()["reply"]
    assert [c["active"] for c in conns] == [False] and agents.chats == []


def test_a_device_request_still_goes_to_lg_home_agent_as_before():
    home = Runner("home")
    home.chat.append(httpx.Response(200, json={"reply": "거실 조명을 켰어요"}))
    llm = Llm()  # answers root
    with hub_with(Agents(), llm, home) as hub:
        discover(hub, "diet", "workout", "health")
        r = say(hub, "거실 조명 켜 줘")
        assert hub.get("/connections?agent_id=diet", headers=USER).json() == []
    assert r.json() == {
        "reply": "거실 조명을 켰어요",
        "state": None,
        "agent_id": "root",
        "agent_name": "LG Home Agent",
        "routed": False,
        "reason": None,
        "connected": [],
        "trace": [
            {
                "from": "hub",
                "to": "root",
                "kind": "route",
                "label": "집 기기와 일상 대화는 LG Home Agent가 직접 답해요",
            }
        ],
        "consulted": None,  # LG Home Agent answered itself
    }
    assert home.calls == [
        (
            "POST",
            "/chat",
            {"id": "root", "port": 19040, "session": "hub-home_user", "message": "거실 조명 켜 줘"},
        )
    ]
    with hub_with(Agents(), None, Runner("home")) as hub:  # keywords: the same
        discover(hub, "diet", "workout", "health")
        assert say(hub, "거실 조명 켜 줘").json()["agent_id"] == "root"
        assert say(hub, "안녕").json()["agent_id"] == "root"


def test_a_follow_up_stays_with_the_same_agent():
    agents = Agents()
    with hub_with(agents) as hub:  # keywords
        discover(hub, "diet", "workout", "health")
        assert answered(say(hub, HUNGRY)) == "diet"
        follow = say(hub, "다른 건 없어?").json()
        assert answered(follow) == "diet" and follow["reason"] == "앞의 대화를 이어 가요"
        assert say(hub, "거실 조명 꺼 줘").json()["agent_id"] == "root"  # clearly for the home
        assert say(hub, "다른 건 없어?").json()["agent_id"] == "root"  # the last was LG Home
        r = hub.post("/auth/signup", json={"username": "alice", "name": "앨", "password": "pw1234"})
        alice = bearer(r.json()["token"])
        assert say(hub, "다른 건 없어?", alice).json()["agent_id"] == "root"  # her own hint

    llm = Llm(answer("diet"))
    with hub_with(Agents(), llm) as hub:
        discover(hub, "diet", "workout", "health")
        say(hub, HUNGRY)
        assert "Conversation:" not in llm.prompt
        say(hub, "다른 건 없어?")
        assert (
            "answered by diet" in llm.prompt
            and "another agent's topic goes to that agent" in llm.prompt
        )


def test_the_hint_lasts_fifteen_minutes():
    now = [1000.0]
    hints = Hints(clock=lambda: now[0])
    hints.set("u", "diet")
    now[0] += 14 * 60
    assert hints.get("u") == "diet"
    now[0] += 2 * 60
    assert hints.get("u") is None


def test_agents_the_person_may_not_see_are_never_picked():
    agents, llm, home = Agents(), Llm(answer("notes")), Runner("home")
    with hub_with(agents, llm, home) as hub:
        r = hub.post("/auth/signup", json={"username": "alice", "name": "앨", "password": "pw1234"})
        alice = bearer(r.json()["token"])
        r = hub.post("/auth/signup", json={"username": "bob", "name": "밥", "password": "pw1234"})
        bob = bearer(r.json()["token"])
        discover(hub, "notes", who=alice)  # alice's own, not shared
        r = say(hub, "메모 남겨 줘", bob)
        assert r.status_code == 200 and r.json()["agent_id"] == "root"
        assert llm.requests == []  # bob sees no agent but LG Home Agent: nothing to choose
        discover(hub, "diet")
        conn = {"agent_id": "diet", "permissions": []}
        assert hub.post("/connections", json=conn, headers=USER).status_code == 201
        r = say(hub, "메모 남겨 줘", bob)  # the LLM names notes: not his to pick
        assert r.status_code == 200 and r.json()["agent_id"] == "root"
        assert '"id": "diet"' in llm.prompt and '"notes"' not in llm.prompt
        assert hub.get("/connections?agent_id=notes", headers=USER).json() == []
        assert say(hub, "메모 남겨 줘", alice).json()["reply"].startswith("이 질문은 notes")


def test_no_chat_text_reaches_a_log(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    agents = Agents()
    with hub_with(agents, Llm(answer("diet"))) as hub:
        discover(hub, "diet", "workout", "health")
        assert hub.post("/agents/root/route", json={"message": HUNGRY}, headers=USER).json()
        assert say(hub, HUNGRY).json()["reason"] == REASON
    with hub_with(Agents()) as hub:  # keywords, and a follow-up on the hint
        discover(hub, "diet", "workout", "health")
        say(hub, HUNGRY)
        say(hub, "다른 건 없어?")
    lines = [r.getMessage() for r in caplog.records]
    assert any("route: diet (llm)" in line for line in lines)
    assert any("diet answers (llm)" in line for line in lines)
    assert any("diet answers (keywords)" in line for line in lines)
    assert any("diet answers (hint)" in line for line in lines)
    for line in lines:
        for secret in (HUNGRY, "밥먹으려고", REASON, "diet의 답", "다른 건 없어", "혈당 추세"):
            assert secret not in line, line


def route(hub: TestClient, message: str, who: dict = USER) -> dict:
    r = hub.post("/agents/root/route", json={"message": message}, headers=who)
    assert r.status_code == 200, r.text
    return r.json()


def test_route_says_who_will_answer_before_the_chat_and_the_chat_follows_it():
    agents, llm = Agents(), Llm(answer("diet"))
    with hub_with(agents, llm) as hub:
        discover(hub, "diet", "workout", "health")
        assert route(hub, HUNGRY) == {
            "agent_id": "diet",
            "agent_name": "diet",
            "reason": REASON,
            "will_connect": True,
            "needs_setup": False,
        }
        # Nothing was connected, sent or remembered.
        assert hub.get("/connections?agent_id=diet", headers=USER).json() == []
        assert agents.chats == [] and len(llm.requests) == 1

        body = {"message": HUNGRY, "agent_id": "diet"}  # what the screen got from /route
        r = hub.post("/agents/root/chat", json=body, headers=USER)
        assert r.status_code == 200 and answered(r) == "diet"
        assert r.json()["trace"][0]["kind"] == "catalog" and r.json()["connected"]
        assert len(llm.requests) == 1  # the chat did not route again
        assert route(hub, HUNGRY)["will_connect"] is False  # connected now

        llm.pick = answer("root")
        assert route(hub, "거실 조명 켜 줘") == {
            "agent_id": "root",
            "agent_name": "LG Home Agent",
            "reason": None,
            "will_connect": False,
            "needs_setup": False,
        }
        home = hub.post("/agents/root/chat", json={"message": "켜 줘", "agent_id": "root"})
        assert home.status_code == 401  # a person only
        asked = len(llm.requests)
        r = hub.post(
            "/agents/root/chat",
            json={"message": "거실 조명 켜 줘", "agent_id": "root"},
            headers=USER,
        )
        assert r.json()["agent_id"] == "root" and len(llm.requests) == asked


def test_route_tells_when_the_agent_needs_setup_and_never_names_a_hidden_one():
    llm = Llm(answer("notes", "메모 요청이에요"))
    with hub_with(Agents(), llm) as hub:
        r = hub.post("/auth/signup", json={"username": "alice", "name": "앨", "password": "pw1234"})
        alice = bearer(r.json()["token"])
        r = hub.post("/auth/signup", json={"username": "bob", "name": "밥", "password": "pw1234"})
        bob = bearer(r.json()["token"])
        discover(hub, "notes", who=alice)
        found = route(hub, "메모 남겨 줘", alice)
        assert found["agent_id"] == "notes" and found["needs_setup"] is True
        assert found["will_connect"] is False
        assert route(hub, "메모 남겨 줘", bob)["agent_id"] == "root"  # not his to see
        # bob names it anyway: the Hub routes as if he had not.
        body = {"message": "메모 남겨 줘", "agent_id": "notes"}
        r = hub.post("/agents/root/chat", json=body, headers=bob)
        assert r.status_code == 200 and r.json()["agent_id"] == "root"
        ghost = {"message": "메모 남겨 줘", "agent_id": "BAD ID"}
        assert hub.post("/agents/root/chat", json=ghost, headers=bob).status_code == 422


def test_route_does_not_move_the_hint():
    with hub_with(Agents()) as hub:  # keywords
        discover(hub, "diet", "workout", "health")
        assert route(hub, HUNGRY)["agent_id"] == "diet"
        assert route(hub, "다른 건 없어?")["agent_id"] == "root"  # nobody answered yet
        say(hub, HUNGRY)
        assert route(hub, "다른 건 없어?")["agent_id"] == "diet"


def test_keywords_read_cards_the_korean_way():
    diet = candidate("diet", "diet", "Diet agent", card("diet"))
    workout = candidate("workout", "workout", "Workout agent", card("workout"))
    health = candidate("health", "health", "Health agent", card("health"))
    every = [diet, workout, health]
    assert keywords(HUNGRY, every).agent == "diet"
    assert keywords("저녁 뭐 먹지?", every).agent == "diet"
    assert keywords("운동 추천해 줘", every).agent == "workout"
    assert keywords("요즘 혈당 어때", every).agent == "health"
    assert keywords("수면 모드 켜 줘", every).agent == "root"  # a device of the home
    assert keywords("좋은 아침이야", every).agent == "root"  # small talk
    assert keywords("고마워", every, hint="diet").agent == "root"
    assert keywords("날씨 어때", every).agent == "root"
    # A Studio agent without a card: its built-in skills' names.
    calendar = candidate("planner", "내 비서", "", None, [("Calendar", "일정 요약")])
    assert keywords("내일 일정 알려줘", [*every, calendar]).agent == "planner"
    # A plain card word (a particle after it does not matter).
    notes = Candidate("notes", "notes", "", (Skill("메모", examples=("메모 남겨 줘",)),))
    assert keywords("메모를 남기고 싶어", [*every, notes]).agent == "notes"


def test_router_settings_come_from_the_environment():
    options = HubOptions.from_env(
        {"OPENROUTER_API_KEY": "or-1", "HUB_ROUTER_MODEL": "x/y", "HUB_ROUTER": "off"}
    )
    assert options.router is False and options.router_key == "or-1"
    assert options.router_model == "x/y" and "or-1" not in repr(options)
    default = HubOptions.from_env({})
    assert default.router is True and default.router_model == "anthropic/claude-haiku-5.5"
    assert default.router_base_url == "https://openrouter.ai/api/v1"


def test_an_answer_cut_off_after_the_agent_still_routes():
    """Production 2026-11-29: Korean reasons hit max_tokens and the JSON was cut off mid-reason,
    so every route fell back to the keywords."""
    from agenthub.router import RouterError, parse

    assert parse('{"agent": "health", "reason": "몸 상태를 묻는', {"root", "health"}) == (
        "health",
        None,
    )
    with pytest.raises(RouterError):
        parse('{"agent": "nobody", "reason": "', {"root", "health"})


def test_keywords_send_a_body_question_to_health_even_after_diet():
    agents = [
        Candidate(
            id="diet",
            name="diet",
            description="식사 기록과 메뉴 추천",
            skills=(Skill("Meal balance"),),
        ),
        Candidate(
            id="health",
            name="health",
            description="혈당 심박 수면 스트레스",
            skills=(Skill("Health summary"),),
        ),
    ]
    assert keywords("요즘 내 몸 상태 어때?", agents, hint="diet").agent == "health"
    assert keywords("그럼 내일은?", agents, hint="diet").agent == "diet"


def test_lg_home_agent_closes_with_the_changes_the_agent_asked_for_never_its_answer():
    agents, home = Agents(), Runner("home")
    agents.home = [
        {
            "device": "input_number.bedroom_ac_temperature",
            "command": "SET",
            "value": 26,
            "accepted": True,
            "reason_code": "OK",
        },
        {
            "device": "input_boolean.bedroom_sleep_mode",
            "command": "TURN_ON",
            "accepted": True,
            "reason_code": "OK",
        },
        {
            "device": "input_select.living_music",
            "command": "SET",
            "value": "upbeat",
            "accepted": False,
            "reason_code": "SAFETY_POLICY",
        },
        {"device": "climate.bedroom", "command": "SET", "value": 20, "accepted": True},  # dropped
        {"device": "input_boolean.bedroom_light", "command": "TURN_OFF", "value": "a b"},  # dropped
    ]
    home.chat.append(httpx.Response(200, json={"reply": "침실을 26도, 수면 모드로 맞췄어요."}))
    with hub_with(agents, Llm(answer("health")), home) as hub:
        discover(hub, "diet", "workout", "health")
        r = say(hub, "수면 환경 설정해 줘")
    body = r.json()
    assert body["reply"] == "침실을 26도, 수면 모드로 맞췄어요." and body["agent_id"] == "root"
    assert body["consulted"] == {
        "agent_id": "health",
        "agent_name": "health",
        "reply": "health의 답",
        "state": None,
    }
    brief = home.calls[-1][2]["message"]
    assert "사람의 말: 수면 환경 설정해 줘" in brief
    assert "- 침실 에어컨 온도 26: 처리됨" in brief and "- 침실 수면 모드 켜기: 처리됨" in brief
    assert "- 거실 음악 upbeat: 거절됨 (SAFETY_POLICY)" in brief
    assert "climate" not in brief and "health의 답" not in brief  # never the agent's answer
    assert (
        body["trace"][-2]["label"]
        == "마무리 요청: 요청 문장과 기기 결과 2/3건만 전달 (답 내용 제외)"
    )


def test_when_lg_home_agent_cannot_close_the_agents_answer_stands():
    agents, home = Agents(), Runner("home")
    home.chat.append(httpx.Response(500))
    with hub_with(agents, Llm(answer("health")), home) as hub:
        discover(hub, "diet", "workout", "health")
        r = say(hub, "요즘 혈당 어때")
    body = r.json()
    assert body["reply"] == "health의 답" and body["agent_id"] == "health"
    assert body["consulted"] is None
