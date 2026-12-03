"""LG Home Agent as the home's one door (POST /agents/root/chat, main.py `door_chat`): every message
goes to LG Home Agent first, in a turn; LG Home Agent reads the A2A cards of the agents this person
may use (GET /turns/{id}/cards) and asks the one that fits (POST /turns/{id}/ask). The Hub carries
that A2A call as the person, shows the agent's answer to them, and gives LG Home Agent only whether
it answered and the device changes it asked for."""

import json
import logging
import re
from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from support import HOME, USER, bearer
from test_hub_router import (
    ANSWER,
    HUNGRY,
    QUERY,
    STEPS,
    Agents,
    Llm,
    answer,
    discover,
    hub_with,
    key,
)

PHOTO = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD"
DOOR_REPLY = "LG Home Agent의 마지막 답"


class Door:
    """LG Home Agent in the home runner: on /chat it reads the cards and asks the agents `plan`
    names for the message, through the Hub's turn routes and with its own token, as its door tools
    would (agents/runner orchestrate.ts); then it answers."""

    def __init__(self, plan: Callable[[str], list[tuple[str, str]]] | None = None) -> None:
        self.hub: TestClient | None = None
        self.plan = plan or (lambda message: [])
        self.calls: list[dict] = []
        self.cards: list[dict] = []
        self.asked: list[dict] = []
        self.stages: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        turn = body.get("turn")
        assert self.hub is not None
        for agent, ask, *for_person in self.plan(body["message"]):
            self.cards.append(self.hub.get(f"/turns/{turn}/cards", headers=HOME).json())
            asking = {"agent_id": agent, "request": ask, "for_person": bool(for_person)}
            out = self.hub.post(f"/turns/{turn}/ask", json=asking, headers=HOME)
            self.asked.append(out.json())
            self.stages.append(self.hub.get(f"/turns/{turn}", headers=USER).json())
        return httpx.Response(200, json={"reply": DOOR_REPLY})


def door_hub(agents: Agents, door: Door, llm: Llm | None = None) -> TestClient:
    hub = hub_with(agents, llm, door)
    door.hub = hub
    return hub


def chat(hub: TestClient, message: str, who: dict = USER, **extra) -> httpx.Response:
    return hub.post("/agents/root/chat", json={"message": message, **extra}, headers=who)


def test_lg_home_agent_reads_the_cards_and_asks_the_diet_agent_over_a2a():
    agents, llm = Agents(), Llm(answer("health"))  # the Hub's router is not asked any more
    door = Door(lambda message: [("diet", message)])
    with door_hub(agents, door, llm) as hub:
        discover(hub, "diet", "workout", "health")
        r = chat(hub, HUNGRY, turn="turn-0001")
        assert r.status_code == 200, r.text
        conn = hub.get("/connections?agent_id=diet&active=true", headers=USER).json()[0]
    body = r.json()
    assert body["reply"] == DOOR_REPLY and body["agent_id"] == "root" and body["routed"] is True
    # a cloud agent answers LG Home Agent (conclusions only), which combines the answers
    assert body["consulted"] == []
    assert door.asked[0]["reply"] == "diet의 답"
    assert agents.messages[-1]["metadata"] == {"audience": "home"}
    assert body["connected"] == [
        {"id": "diet", "name": "diet", "permissions": ["context:health.glucose_trend"]}
    ]
    steps = [(s["from"], s["to"], s["kind"], s["label"]) for s in body["trace"]]
    assert steps[:4] == [
        ("hub", "root", "route", "모든 요청은 LG Home Agent가 먼저 받아요"),
        ("root", "hub", "catalog", "A2A 카드 3개 확인"),
        ("hub", "diet", "connect", "우리 집에 연결 (기기 권한 없음)"),
        ("root", "diet", "a2a", "A2A SendMessage로 요청"),
    ]
    assert body["trace"][4] == QUERY and body["trace"][5] == ANSWER
    assert steps[-2:] == [
        ("diet", "root", "a2a", "LG Home Agent에게 결론"),
        ("root", "user", "chat", "LG Home Agent가 결과를 모아 마지막 답"),
    ]
    # LG Home Agent saw the cards (no machine tags) and got no answer text back.
    seen = {a["id"]: a for a in door.cards[0]["agents"]}
    assert set(seen) == {"diet", "workout", "health"}
    assert any("뭘 먹으면 될까" in s["examples"] for s in seen["diet"]["skills"])
    assert "request:" not in json.dumps(door.cards) and "context:" not in json.dumps(door.cards)
    assert door.asked == [
        {
            "agent_id": "diet",
            "agent_name": "diet",
            "answered": True,
            "reason": None,
            "home": [],
            "reply": "diet의 답",
            "note": "이 에이전트의 결론이에요. 다른 답과 합쳐 사람에게 한 번에 알려 주세요.",
        }
    ]
    assert door.stages == [{"stage": "closing"}]
    assert door.calls[0]["turn"] == "turn-0001" and door.calls[0]["message"] == HUNGRY
    assert agents.chats == [("diet", f"Bearer {key(conn['id'])}", HUNGRY)]
    assert llm.requests == []


class DirectDoor(Door):
    """LG Home Agent sending a cloud agent the person's question itself (orchestrate.ts askDirect):
    a pass from the Hub, the agent checking it with the Hub, then what came of it to the Hub."""

    def __init__(self, agents: Agents, agent: str = "diet") -> None:
        super().__init__()
        self.agents, self.agent = agents, agent
        self.passes: list[dict] = []
        self.checks: list[dict] = []
        self.told: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        turn, hub = body.get("turn"), self.hub
        assert hub is not None
        given = hub.post(f"/turns/{turn}/pass", json={"agent_id": self.agent}, headers=HOME).json()
        self.passes.append(given)
        own = bearer(self.agents.tokens[self.agent])  # the agent asks the Hub with its own token
        for token in (given["token"], "turn.forged", self.agents.tokens["workout"]):
            self.checks.append(hub.post("/turns/verify", json={"token": token}, headers=own).json())
        other = bearer(self.agents.tokens["workout"])
        self.checks.append(
            hub.post("/turns/verify", json={"token": given["token"]}, headers=other).json()
        )
        home = [
            {
                "device": "input_select.living_announcement",
                "command": "SET",
                "value": "meal_warning",
                "accepted": True,
                "reason_code": "OK",
            }
        ]
        done = {"agent_id": self.agent, "answered": True, "trace": STEPS, "home": home}
        self.told.append(hub.post(f"/turns/{turn}/answered", json=done, headers=HOME).json())
        self.stages.append(hub.get(f"/turns/{turn}", headers=USER).json())
        return httpx.Response(200, json={"reply": DOOR_REPLY})


def test_lg_home_agent_sends_a_cloud_agent_its_message_itself_with_a_turn_pass(
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.INFO)
    agents = Agents()
    door = DirectDoor(agents)
    with door_hub(agents, door) as hub:
        discover(hub, "diet", "workout", "health")
        hub.post("/connections", json={"agent_id": "workout"}, headers=USER)
        r = chat(hub, HUNGRY, turn="turn-0002")
        assert r.status_code == 200, r.text
        token = door.passes[0]["token"]
        diet = bearer(agents.tokens["diet"])
        after = hub.post("/turns/verify", json={"token": token}, headers=diet).json()
        gateway = hub.post("/tokens/verify", json={"token": token}, headers=diet).json()
        late = hub.post(
            "/turns/turn-0002/answered", json={"agent_id": "diet", "answered": True}, headers=HOME
        )
        foreign = hub.post("/turns/verify", json={"token": token}, headers=USER)
    given = door.passes[0]
    assert given["direct"] is True and given["url"] == "http://diet:9102/a2a/v1"
    assert token.startswith("turn.") and given["agent_name"] == "diet"
    assert door.checks[0] == {
        "active": True,
        "agent_id": "root",
        "turn_id": "turn-0002",
        "wire_text": False,
    }
    assert [c["active"] for c in door.checks[1:]] == [False, False, False]  # forged, token, other
    assert after["active"] is False and gateway["active"] is False  # the turn is over; no token
    assert late.status_code == 404 and foreign.status_code == 403
    assert door.told[0]["home"] == [
        {"change": "거실 안내 방송 meal_warning", "done": True, "reason_code": "OK"}
    ]
    assert agents.chats == []  # the Hub sent the agent nothing: LG Home Agent did
    body = r.json()
    steps = [(s["from"], s["to"], s["kind"], s["label"]) for s in body["trace"]]
    assert ("root", "diet", "a2a", "A2A SendMessage로 직접 요청") in steps
    assert (
        body["trace"][steps.index(("root", "diet", "a2a", "A2A SendMessage로 직접 요청")) + 1]
        == QUERY
    )
    assert ("diet", "root", "a2a", "LG Home Agent에게 결론") in steps and body["consulted"] == []
    assert door.stages == [{"stage": "closing"}]
    assert not any(token in rec.getMessage() for rec in caplog.records)  # never logged


def test_only_lg_home_agent_gets_a_pass_and_only_in_an_open_turn():
    with door_hub(Agents(), Door()) as hub:
        discover(hub, "diet")
        outside = hub.post("/turns/turn-9999/pass", json={"agent_id": "diet"}, headers=HOME)
        person = hub.post("/turns/turn-9999/pass", json={"agent_id": "diet"}, headers=USER)
    assert outside.status_code == 404 and person.status_code == 403


def test_the_agent_gets_the_photos_and_lg_home_agent_only_the_device_results():
    agents = Agents()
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
        {"device": "climate.bedroom", "command": "SET", "value": 20, "accepted": True},  # dropped
    ]
    door = Door(lambda message: [("health", "수면 환경 맞춰 줘")])
    with door_hub(agents, door) as hub:
        discover(hub, "diet", "workout", "health")
        r = chat(hub, "내 상태 보고 수면 환경 설정해 줘", images=[PHOTO])
    body = r.json()
    assert body["consulted"] == [] and door.asked[0]["reply"] == "health의 답"
    assert door.asked[0]["home"] == [
        {"change": "침실 에어컨 온도 26", "done": True, "reason_code": "OK"},
        {"change": "침실 수면 모드 켜기", "done": True, "reason_code": "OK"},
    ]
    assert door.calls[0]["images"] == [PHOTO]
    assert agents.parts[-1][1] == {
        "raw": PHOTO.split(",", 1)[1],
        "mediaType": "image/jpeg",
        "filename": "photo-1.jpg",
    }
    assert any(s["label"] == "A2A SendMessage로 요청 (사진 1장)" for s in body["trace"])


def test_lg_home_agent_answers_the_home_itself():
    door = Door()
    with door_hub(Agents(), door) as hub:
        discover(hub, "diet", "workout", "health")
        r = chat(hub, "거실 조명 켜 줘")
        assert hub.get("/connections?agent_id=diet", headers=USER).json() == []
    assert r.json() == {
        "reply": DOOR_REPLY,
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
                "label": "모든 요청은 LG Home Agent가 먼저 받아요",
            }
        ],
        "consulted": [],
    }
    call = door.calls[0]
    assert {k: call[k] for k in ("id", "port", "session", "message")} == {
        "id": "root",
        "port": 19040,
        "session": "hub-home_user",
        "message": "거실 조명 켜 줘",
    }
    assert len(call["turn"]) == 32  # the Hub's own id when the screen gave none


def test_a_turn_is_lg_home_agents_and_ends_with_the_chat():
    door = Door(lambda message: [])
    with door_hub(Agents(), door) as hub:
        chat(hub, "안녕", turn="turn-0002")
        assert hub.get("/turns/turn-0002/cards", headers=HOME).status_code == 404  # over
        assert hub.get("/turns/turn-0002", headers=USER).status_code == 404
        assert hub.get("/turns/turn-0002/cards", headers=USER).status_code == 403  # people
        ask = {"agent_id": "diet", "request": "x"}
        assert hub.post("/turns/turn-0002/ask", json=ask, headers=HOME).status_code == 404


def test_an_agent_that_needs_settings_is_not_connected():
    agents = Agents()
    door = Door(lambda message: [("notes", message)])
    with door_hub(agents, door) as hub:
        discover(hub, "notes")
        r = chat(hub, "메모 남겨 줘")
        assert hub.get("/connections?agent_id=notes", headers=USER).json() == []
    assert door.asked[0]["answered"] is False and "설정" in door.asked[0]["reason"]
    assert r.json()["consulted"] == [] and agents.chats == []
    assert ("hub", "notes", "connect", "설정이 필요해 연결하지 않음") in [
        (s["from"], s["to"], s["kind"], s["label"]) for s in r.json()["trace"]
    ]


def test_a_failed_handoff_leaves_nothing_connected():
    agents = Agents()
    agents.handoff_status = 503
    door = Door(lambda message: [("diet", message)])
    with door_hub(agents, door) as hub:
        discover(hub, "diet")
        r = chat(hub, HUNGRY)
        conns = hub.get("/connections?agent_id=diet", headers=USER).json()
    assert door.asked[0]["answered"] is False and r.json()["consulted"] == []
    assert [c["active"] for c in conns] == [False] and agents.chats == []


def test_an_auto_connect_grants_context_fields_only_and_happens_once():
    door = Door(lambda message: [("health", message)])
    with door_hub(Agents(), door) as hub:
        discover(hub, "diet", "workout", "health")
        r = chat(hub, "요즘 혈당 어때")
        conn = hub.get("/connections?agent_id=health&active=true", headers=USER).json()[0]
        assert conn["permissions"] == ["context:diet.meal_balance"]
        assert r.json()["connected"][0]["permissions"] == conn["permissions"]
        owners = hub.get("/ownership", headers=bearer("t-runtime")).json()
        assert set(owners.values()) == {"root"}  # no device changed hands
        again = chat(hub, "내 건강 상태 어때")
        assert again.json()["routed"] and again.json()["connected"] == []
        assert len(hub.get("/connections?agent_id=health", headers=USER).json()) == 1


def test_agents_the_person_may_not_see_are_never_asked():
    door = Door(lambda message: [("notes", message)])
    with door_hub(Agents(), door) as hub:
        r = hub.post("/auth/signup", json={"username": "alice", "name": "앨", "password": "pw1234"})
        alice = bearer(r.json()["token"])
        r = hub.post("/auth/signup", json={"username": "bob", "name": "밥", "password": "pw1234"})
        bob = bearer(r.json()["token"])
        discover(hub, "notes", who=alice)  # alice's own, not shared
        chat(hub, "메모 남겨 줘", bob)
        assert door.cards[0] == {"agents": []}  # bob's cards: none of alice's
        assert door.asked[0] == {
            "agent_id": "notes",
            "agent_name": None,
            "answered": False,
            "reason": "이 사람이 쓸 수 없는 에이전트예요",
            "home": [],
            "reply": None,
            "note": None,
        }
        assert hub.get("/connections?agent_id=notes", headers=USER).json() == []


def test_no_chat_text_reaches_a_log(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    door = Door(lambda message: [("diet", message)])
    with door_hub(Agents(), door) as hub:
        discover(hub, "diet", "workout", "health")
        chat(hub, HUNGRY, images=[PHOTO])
    lines = [r.getMessage() for r in caplog.records]
    assert any("chat: root asked 1 agent(s)" in line for line in lines)
    # the A2A steps for scripts/a2a_log.sh: who to whom, the asked conclusion's name, no value
    assert any("from=diet to=health kind=a2a | context.query: 혈당 추세" in line for line in lines)
    assert any("from=health to=diet kind=a2a | 혈당 추세 답함" in line for line in lines)
    # the wire log (scripts/a2a_log.sh): the JSON that went over the wire, words and photos masked
    wire = [
        json.loads(line.removeprefix("A2A-WIRE ")) for line in lines if line.startswith("A2A-WIRE ")
    ]
    sent = next(w for w in wire if w["dir"] == "request" and w["to"] == "diet")
    assert sent["body"]["method"] == "SendMessage"
    assert sent["body"]["params"]["message"]["metadata"] == {"audience": "home"}
    assert sent["body"]["params"]["message"]["parts"][0] == {"text": f"‹텍스트 {len(HUNGRY)}자›"}
    assert sent["body"]["params"]["message"]["parts"][1]["raw"].startswith("‹파일 ")
    got = next(w for w in wire if w["dir"] == "response" and w["from"] == "diet")
    steps = got["body"]["result"]["task"]["artifacts"][0]["parts"][1]["data"]["trace"]
    assert steps[1] == {
        "from": "health",
        "to": "diet",
        "kind": "a2a",
        "label": "혈당 추세: 빠르게 오르는 중",
    }
    assert any(w["url"].endswith("/cards") and w["dir"] == "response" for w in wire)
    for line in lines:
        for secret in (HUNGRY, "밥먹으려고", "diet의 답", PHOTO[30:]):
            assert secret not in line, line
        assert re.search(r"[:=]\s*211\b", line) is None, line  # the dropped value, not an id
        if not line.startswith("A2A-WIRE "):  # a conclusion's label only in the wire log
            assert "빠르게 오르는 중" not in line, line


def test_the_wire_log_writes_the_words_only_of_listed_accounts(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("A2A_WIRE_TEXT", "someone, home_user")
    caplog.set_level(logging.DEBUG)
    door = Door(lambda message: [("diet", message)])
    with door_hub(Agents(), door) as hub:
        discover(hub, "diet", "workout", "health")
        chat(hub, HUNGRY, images=[PHOTO])
    lines = [r.getMessage() for r in caplog.records]
    wire = [
        json.loads(line.removeprefix("A2A-WIRE ")) for line in lines if line.startswith("A2A-WIRE ")
    ]
    sent = next(w for w in wire if w["dir"] == "request" and w["to"] == "diet")
    assert sent["body"]["params"]["message"]["parts"][0] == {"text": HUNGRY}
    assert sent["body"]["params"]["message"]["parts"][1]["raw"].startswith("‹파일 ")  # photos never
    opened = next(w for w in wire if w["dir"] == "request" and w["url"].endswith("/chat"))
    assert opened["body"]["message"] == HUNGRY
    for line in lines:
        assert PHOTO[30:] not in line, line
        if not line.startswith("A2A-WIRE "):  # the words only in the wire log
            assert HUNGRY not in line, line
    caplog.clear()
    monkeypatch.setenv("A2A_WIRE_TEXT", "someone")
    with door_hub(Agents(), Door(lambda message: [("diet", message)])) as hub:
        discover(hub, "diet", "workout", "health")
        chat(hub, HUNGRY)
    assert all(HUNGRY not in r.getMessage() for r in caplog.records)
    caplog.clear()
    monkeypatch.setenv("A2A_WIRE_TEXT", "*")  # every account
    with door_hub(Agents(), Door(lambda message: [("diet", message)])) as hub:
        discover(hub, "diet", "workout", "health")
        chat(hub, HUNGRY)
    assert any(HUNGRY in r.getMessage() for r in caplog.records if "A2A-WIRE" in r.getMessage())


def test_the_routers_hint_follows_the_agent_lg_home_agent_asked():
    door = Door(lambda message: [("diet", message)] if "밥" in message else [])
    with door_hub(Agents(), door) as hub:  # keywords router
        discover(hub, "diet", "workout", "health")
        chat(hub, HUNGRY)
        r = hub.post("/agents/root/route", json={"message": "다른 건 없어?"}, headers=USER)
        assert r.json()["agent_id"] == "diet" and r.json()["reason"] == "앞의 대화를 이어 가요"


def test_an_agents_abilities_are_its_card_skills_without_machine_tags():
    with door_hub(Agents(), Door()) as hub:
        discover(hub, "diet")
        agent = hub.get("/agents/diet", headers=USER).json()
    abilities = agent["abilities"]
    assert abilities and all(
        set(a) == {"name", "description", "examples", "photos"} for a in abilities
    )
    assert any("뭘 먹으면 될까" in a["examples"] for a in abilities)
    assert "request:" not in json.dumps(abilities) and "field:" not in json.dumps(abilities)


def test_the_persons_own_records_go_to_them_and_not_to_lg_home_agent():
    """'내 혈당 기록 보여줘': LG Home Agent asks for the person (`for_person`): the agent's answer
    (it holds their records) is shown to them as it is and never comes back to LG Home Agent."""
    agents = Agents()
    door = Door(lambda message: [("health", message, True)])
    with door_hub(agents, door) as hub:
        discover(hub, "diet", "workout", "health")
        body = chat(hub, "내 혈당 기록 보여줘").json()
    assert body["consulted"][0]["agent_id"] == "health"
    assert body["consulted"][0]["reply"] == "health의 답"
    assert door.asked[0]["reply"] is None
    assert "health의 답" not in json.dumps(door.asked, ensure_ascii=False)
    assert "metadata" not in agents.messages[-1]
