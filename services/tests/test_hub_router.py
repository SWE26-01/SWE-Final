"""The router (agenthub/router.py) behind POST /agents/root/route: which agent fits a message, from
the Agent Cards the person can see (Claude Haiku, or keywords). The chat itself goes to LG Home
Agent, which asks the agents (tests/test_hub_door.py); these fakes serve both test files."""

import hashlib
import hmac
import json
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
        self.tokens: dict[str, str] = {}  # agent -> its Hub-issued token
        self.chats: list[tuple[str, str, str]] = []  # (agent, authorization, text)
        self.parts: list[list] = []  # each chat's parts (the photos ride along)
        self.messages: list[dict] = []  # each chat's whole A2A message (its metadata too)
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
                self.tokens[agent] = body["token"]
            return httpx.Response(self.handoff_status if request.method == "POST" else 200)
        if request.url.path == "/a2a/v1":
            text = body["params"]["message"]["parts"][0]["text"]
            self.parts.append(body["params"]["message"]["parts"])
            self.messages.append(body["params"]["message"])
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


def key(connection_id: str) -> str:
    return hmac.new(SECRET.encode(), connection_id.encode(), hashlib.sha256).hexdigest()


def test_keywords_decide_when_the_llm_fails():
    for failure in (httpx.ConnectTimeout("slow"), 500):
        agents, llm = Agents(), Llm(answer("diet"))
        llm.fail = failure
        with hub_with(agents, llm) as hub:
            discover(hub, "diet", "workout", "health")
            assert route(hub, HUNGRY)["agent_id"] == "diet"
        assert len(llm.requests) == 1


def test_an_llm_answer_that_is_not_a_candidate_falls_back_to_keywords():
    for content in ("diet 에이전트요", '{"agent": "ghost"}', '{"agent": 3}', "{oops}"):
        agents = Agents()
        with hub_with(agents, Llm(lambda prompt, c=content: c)) as hub:
            discover(hub, "diet", "workout", "health")
            assert route(hub, "오늘 운동 뭐 할까")["agent_id"] == "workout", content


def test_without_a_key_or_with_hub_router_off_only_keywords_decide():
    llm = Llm(answer("health"))
    with hub_with(Agents(), llm, router=False) as hub:
        discover(hub, "diet", "workout", "health")
        assert route(hub, HUNGRY)["agent_id"] == "diet"
    assert llm.requests == []
    with hub_with(Agents()) as hub:  # no OPENROUTER_API_KEY
        discover(hub, "diet", "workout", "health")
        assert route(hub, "오늘 운동 뭐 할까")["agent_id"] == "workout"


def test_the_hint_lasts_fifteen_minutes():
    now = [1000.0]
    hints = Hints(clock=lambda: now[0])
    hints.set("u", "diet")
    now[0] += 14 * 60
    assert hints.get("u") == "diet"
    now[0] += 2 * 60
    assert hints.get("u") is None


def route(hub: TestClient, message: str, who: dict = USER) -> dict:
    r = hub.post("/agents/root/route", json={"message": message}, headers=who)
    assert r.status_code == 200, r.text
    return r.json()


def test_route_says_which_agent_fits_and_changes_nothing():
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

        llm.pick = answer("root")
        assert route(hub, "거실 조명 켜 줘") == {
            "agent_id": "root",
            "agent_name": "LG Home Agent",
            "reason": None,
            "will_connect": False,
            "needs_setup": False,
        }
        assert hub.post("/agents/root/route", json={"message": "켜 줘"}).status_code == 401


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


def test_route_does_not_move_the_hint():
    with hub_with(Agents()) as hub:  # keywords
        discover(hub, "diet", "workout", "health")
        assert route(hub, HUNGRY)["agent_id"] == "diet"
        assert route(hub, "다른 건 없어?")["agent_id"] == "root"  # nobody answered yet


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
