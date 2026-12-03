"""Advice in chat (config.yaml `recommend`): the question the Hub routes to an agent when the person
talks to LG Home Agent ("뭘 먹으면 될까"). Each agent answers it with deterministic rules from its
own records and the labels it holds, only to the person: no LLM, no log line, no other agent."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from partners import chat
from partners.config import DATA_DIR
from partners.feed import Session
from partners.messages import DISCLAIMER
from partners.records import RecordBook

from .support import Port, Stack, rpc, send_params, start_stack, task_result

RUN = "evadvice"
EVENING = datetime(2026, 11, 30, 19, 30)  # the scenario's clock before the first scene
HUNGRY = "안녕 나 밥먹으려고 하는데 뭘 먹으면 될까"


def reply_of(body: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    parts = body["result"]["task"]["artifacts"][0]["parts"]
    return parts[0]["text"], parts[1]["data"]


def bullets(text: str) -> list[str]:
    return [line.removeprefix("• ") for line in text.splitlines() if line.startswith("• ")]


def test_advice_is_understood_with_a_greeting_around_it() -> None:
    for text in (HUNGRY, "저녁 뭐 먹으면 좋을까", "메뉴 추천해 줘", "배고픈데 뭐 먹지"):
        assert chat.understand("diet", text, EVENING).action == "recommend", text
    for text in ("오늘 운동 뭐 할까", "운동 추천해 줘", "지금 운동해도 될까"):
        assert chat.understand("workout", text, EVENING).action == "recommend", text
    glucose = chat.understand("health", "요즘 혈당 어때", EVENING)
    assert (glucose.action, glucose.kind) == ("recommend", "glucose")
    assert chat.understand("health", "내 건강 상태 어때", EVENING).action == "recommend"
    # Records are still records, and a meal said is still a meal written.
    assert chat.understand("diet", "오늘 뭐 먹었는지 보여줘", EVENING).action == "read"
    assert chat.understand("diet", "오늘 뭐 먹었어?", EVENING).action == "read"
    assert chat.understand("health", "내 혈당 기록 보여줘", EVENING).action == "read"
    assert chat.understand("diet", "점심에 비빔밥 먹었어", EVENING, ["비빔밥"]).action == "write"
    assert chat.understand("diet", "점심에 비빔밥 먹었는데 저녁은 뭐 먹지?", EVENING).action == (
        "recommend"
    )
    # Advice another agent gives.
    other = chat.understand("workout", HUNGRY, EVENING)
    assert (other.action, other.kind, other.advice) == ("elsewhere", "meals", True)
    assert chat.understand("diet", "운동 추천해 줘", EVENING).action == "elsewhere"
    assert chat.understand("diet", "안녕하세요", EVENING).action == "help"


def test_a_carb_heavy_day_gets_protein_and_vegetables(tmp_path: Path) -> None:
    book = RecordBook("diet", DATA_DIR, tmp_path / "diet")
    today = book.read("meals", "2026-11-30", 200, EVENING)  # breakfast, lunch, 라면 + 김밥
    text = chat.menu(book.foods, today, EVENING, "rising_fast")
    assert "저녁은 이미 드셨으니 내일 아침" in text
    assert "탄수화물" in text and "혈당이 빠르게" in text and "단백질과 채소" in text
    picks = bullets(text)
    assert 2 <= len(picks) <= 3
    for pick in picks:
        for food in pick.replace("과 ", "|").replace("와 ", "|").split("|"):
            assert food in book.foods, food  # every suggestion is from the food table
            assert float(book.foods[food]["carb_g"]) <= 20, food  # nothing starchy
    assert not any(f in text for f in ("라면", "김밥", "떡볶이", "짜장면"))


def test_a_balanced_day_gets_a_balanced_meal_that_was_not_eaten_today(tmp_path: Path) -> None:
    book = RecordBook("diet", DATA_DIR, tmp_path / "diet")
    noon = datetime(2026, 11, 29, 12, 0)
    today = book.read("meals", "2026-11-29", 200, noon)  # toast and milk
    text = chat.menu(book.foods, today, noon, "stable")
    assert "점심으로 이런 메뉴는 어때요?" in text and "혈당" not in text
    picks = bullets(text)
    assert len(picks) == 3 and all(p.endswith(", 현미밥") for p in picks)
    assert "토스트" not in text and "우유" not in text  # already eaten today
    late = chat.menu(book.foods, today, datetime(2026, 11, 29, 23, 0), None)
    assert "늦은 시간이라 가볍게" in late and len(bullets(late)) == 3
    empty = chat.menu(book.foods, [], datetime(2026, 11, 29, 7, 0), None)
    assert "오늘 기록된 식사가 아직 없어요" in empty and "아침으로" in empty


def test_workout_advice_follows_the_body_state_first() -> None:
    today = Session(19 * 60 + 30, "lower_body_strength", 40)
    spare = Session(24 * 60 + 7 * 60, "lower_body_strength", 30)
    now = 19 * 60 + 20

    def advice(plan: str, state: str, body: str | None) -> str:
        return chat.workout_advice(plan, state, body, today, spare, now, 20, 10)

    caution = advice("strength_40", "idle", "caution")
    assert "걷기 20분" in caution and "스트레칭 10분" in caution and "내일 07:00" in caution
    assert "하체 근력 40분을 해요" in advice("strength_40", "idle", "ok")
    assert "19:30에 시작" in advice("strength_40", "idle", "ok")
    assert "쉬는 게" in advice("walk20_stretch10", "idle", "rest")
    assert "걷기 중" in advice("walk20_stretch10", "walking", "caution")
    assert "끝났어요" in advice("walk20_stretch10", "done", "ok")
    assert "아직 받지 못해서" in advice("strength_40", "idle", None)


def test_the_health_summary_always_ends_with_the_disclaimer() -> None:
    latest = {
        "glucose": {"time": "2026-11-30 19:30", "mg_dl": 211, "source": "cgm"},
        "heart_rate": {"time": "2026-11-30 19:30", "bpm": 76, "source": "watch"},
        "stress": None,
        "sleep": {"night": "2026-11-29", "hours": 5.4},
    }
    labels = {"glucose_trend": "rising_fast", "body_state": "caution", "stress": None}
    one = chat.health_summary("glucose", latest, labels)
    assert "211 mg/dL" in one and "빠르게 오르는 중" in one and "76 bpm" not in one
    assert one.endswith(DISCLAIMER) and "무리하지 않는 게" in one
    every = chat.health_summary(None, latest, labels)
    assert "76 bpm" in every and "5.4시간" in every and every.endswith(DISCLAIMER)
    assert chat.health_summary(None, {}, {}).endswith(DISCLAIMER)


def no_values(trace: list[dict[str, str]]) -> bool:
    """Trace labels name conclusions, never a value (no number at all)."""
    return not any(ch.isdigit() for step in trace for ch in step["label"])


async def test_each_agent_answers_its_advice_through_the_hub(stack: Stack) -> None:
    await stack.reset(RUN)
    stack.cloud.events.clear()
    text, data = reply_of(await stack.chat("diet", HUNGRY))
    assert data and data["accepted"] and data["message"] == "advice" and data["kind"] == "meals"
    assert "내일 아침" in text and len(bullets(text)) >= 2
    # It asked the health agent just now, over A2A, and says so.
    assert "혈당이 빠르게" in text
    assert text.endswith(
        "건강 에이전트에게 혈당 추세를 A2A로 물어보고 오늘 식사 기록과 함께 정리한 추천이에요."
    )
    assert data["trace"] == [
        {"from": "diet", "to": "health", "kind": "a2a", "label": "context.query: 혈당 추세"},
        {"from": "health", "to": "diet", "kind": "a2a", "label": "혈당 추세: 빠르게 오르는 중"},
        {"from": "diet", "to": "diet", "kind": "records", "label": "오늘 식사 기록 확인"},
        {"from": "diet", "to": "diet", "kind": "rule", "label": "음식표에서 규칙으로 메뉴 고름"},
    ]
    await stack.settle()
    query = [e for e in stack.cloud.events if e.get("type") == "context.query"]
    assert query and all(e.get("request_id", "").startswith("chat-") for e in query)

    text, data = reply_of(await stack.chat("workout", "오늘 운동 뭐 할까"))
    assert "무리하지 않는 게" in text and "걷기 20분" in text and "식사하고" in text
    assert "건강 에이전트에게 몸 상태를, 식단 에이전트에게 식사 후 지난 시간을 A2A로" in text
    assert data and [(s["from"], s["to"]) for s in data["trace"][:4]] == [
        ("workout", "health"),
        ("health", "workout"),
        ("workout", "diet"),
        ("diet", "workout"),
    ]
    assert data["trace"][3]["label"] == "식사 후 지난 시간 알려 줌"  # not the number

    text, data = reply_of(await stack.chat("health", "요즘 혈당 어때"))
    assert data and data["kind"] == "glucose"
    assert "mg/dL" in text and text.endswith(DISCLAIMER)
    assert "다른 에이전트에게 묻지 않고" in text
    assert [s["kind"] for s in data["trace"]] == ["records", "rule"]
    assert all(s["from"] == s["to"] == "health" for s in data["trace"])

    text, _ = reply_of(await stack.chat("workout", HUNGRY))
    assert "식단 에이전트" in text  # the diet agent answers that


class FakePeer:
    """A peer's A2A endpoint that answers context.query with `values` (after `delay`)."""

    def __init__(self, values: dict[str, Any], delay: float = 0.0) -> None:
        self.values, self.delay = values, delay
        self.asked: list[dict[str, Any]] = []

    def app(self) -> Starlette:
        async def a2a(request: Request) -> JSONResponse:
            body = await request.json()
            data = body["params"]["message"]["parts"][0]["data"]
            self.asked.append(data)
            await asyncio.sleep(self.delay)
            out = {
                "values": self.values,
                "granted": list(self.values),
                "denied": [],
                "sequence": 1,
                "expires_at": "2099-01-01T00:00:00.000Z",
            }
            task = {
                "id": "t",
                "contextId": "c",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"artifactId": "a", "parts": [{"data": out}]}],
            }
            return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": {"task": task}})

        return Starlette(routes=[Route("/a2a/v1", a2a, methods=["POST"])])


async def test_the_live_query_asks_the_peer_and_falls_back(stack: Stack) -> None:
    await stack.reset(RUN)
    diet = stack.partners["diet"]
    peer, port = FakePeer({"glucose_trend": "stable"}), Port()
    await port.serve(peer.app())
    diet.settings.peers["health"] = port.url
    try:
        text, data = reply_of(await stack.chat("diet", "메뉴 추천해 줘"))
        assert peer.asked == [
            {
                "type": "context.query",
                "requester": "diet",
                "subject": "user1",
                "fields": ["glucose_trend"],
                "request_id": peer.asked[0]["request_id"],
            }
        ]
        assert peer.asked[0]["request_id"].startswith("chat-")
        assert "혈당이 빠르게" not in text and "A2A로 물어보고" in text
        assert data and data["trace"][1]["label"] == "혈당 추세: 안정적"

        # The peer is too slow: what it shared before, or nothing.
        peer.delay, diet.ADVICE_TIMEOUT = 1.0, 0.2
        diet.store.put("health", {"glucose_trend": "rising_fast"}, "2099-01-01T00:00:00.000Z")
        text, data = reply_of(await stack.chat("diet", "메뉴 추천해 줘"))
        assert "혈당이 빠르게" in text
        assert "건강 에이전트가 지금은 답하지 않아 앞서 받은 혈당 추세를 썼어요." in text
        assert data and [s["label"] for s in data["trace"][:3]] == [
            "context.query: 혈당 추세",
            "혈당 추세: 답 없음",
            "앞서 받은 혈당 추세 사용",
        ]
        diet.store.clear()
        text, data = reply_of(await stack.chat("diet", "메뉴 추천해 줘"))
        assert "건강 에이전트에게 혈당 추세를 물었지만 답을 받지 못했어요." in text
        assert data and no_values(data["trace"])
    finally:
        await port.stop()


async def test_card_offers_the_advice_skill(stack: Stack) -> None:
    for agent, skill_id in (
        ("diet", "diet.recommend"),
        ("workout", "workout.recommend"),
        ("health", "health.summary"),
    ):
        res = await stack.http.get(f"{stack.urls[agent]}/.well-known/agent-card.json")
        skills = {s["id"]: s for s in res.json()["skills"]}
        assert skill_id in skills and skills[skill_id]["examples"]
        assert "recommend" in skills[skill_id]["tags"]
        assert not [t for t in skills[skill_id]["tags"] if ":" in t]  # no grant tags here
    res = await stack.http.get(f"{stack.urls['diet']}/.well-known/agent-card.json")
    diet = {s["id"]: s for s in res.json()["skills"]}["diet.recommend"]
    assert "뭘 먹으면 될까" in diet["examples"] and diet["name"] == "오늘 먹을 음식 추천"


async def test_when_the_llm_fails_the_rules_answer_and_no_text_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asked: list[str] = []

    async def llm(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(500)

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        texts = [
            reply_of(await stack.chat(agent, words))[0]
            for agent, words in (
                ("diet", HUNGRY),
                ("workout", "오늘 운동 뭐 할까"),
                ("health", "내 건강 상태 어때"),
            )
        ]
        await stack.settle()
    finally:
        await stack.close()
    assert HUNGRY in asked  # the LLM was asked first (assistant.py) and failed: the rules answered
    assert "내일 아침" in texts[0] and "걷기 20분" in texts[1] and texts[2].endswith(DISCLAIMER)
    lines = [r.getMessage() for r in caplog.records if not r.name.startswith("httpcore")]
    for text in texts:
        for piece in [p for p in text.splitlines() if len(p) > 6]:
            assert not any(piece in line for line in lines), piece
    assert not any(HUNGRY in line for line in lines)


def test_questions_and_may_i_eat_are_understood() -> None:
    """What people actually typed in the app (2026-11-29)."""
    asked = chat.understand("diet", "오늘 나 뭐먹었어", EVENING)
    assert (asked.action, asked.kind, asked.since_label) == ("read", "meals", "오늘")
    assert chat.understand("diet", "오늘 뭐 먹었지?", EVENING).action == "read"
    check = chat.understand("diet", "배고프다 엽기떡볶이 먹어도 될까?", EVENING, ["떡볶이"])
    assert (check.action, check.foods) == ("check", ["엽기떡볶이"])
    assert chat.understand("diet", "치킨 먹어도 돼", EVENING).foods == ["치킨"]
    # What already worked stays the same.
    assert (
        chat.understand("diet", "저녁에 라면이랑 김밥 먹었어", EVENING, ["라면", "김밥"]).action
        == "write"
    )
    assert chat.understand("diet", HUNGRY, EVENING).action == "recommend"
    assert chat.understand("workout", "오늘 30분 걸었어", EVENING).action == "write"
    assert chat.understand("health", "혈당 150 쟀어", EVENING).action == "write"


def test_a_heavy_food_on_a_heavy_day_gets_a_lighter_suggestion(tmp_path: Path) -> None:
    book = RecordBook("diet", DATA_DIR, tmp_path / "diet")
    today = book.read("meals", "2026-11-30", 200, EVENING)
    text = chat.verdict(["엽기떡볶이"], book.foods, today, EVENING, "rising_fast")
    assert text.startswith("오늘은 엽기떡볶이보다 가벼운 메뉴를 권해요")
    assert "탄수화물" in text and "혈당이 빠르게" in text and "반 인분" in text and "대신" in text
    calm = chat.verdict(["엽기떡볶이"], book.foods, [], datetime(2026, 11, 30, 12, 0), "stable")
    assert calm.startswith("엽기떡볶이는 드셔도 괜찮아요") or calm.startswith(
        "엽기떡볶이 드셔도 괜찮아요"
    )
    light = chat.verdict(
        ["닭가슴살 샐러드"], book.foods, [], datetime(2026, 11, 30, 12, 0), "stable"
    )
    assert light.startswith("닭가슴살 샐러드 드셔도 좋아요")


async def test_may_i_eat_asks_the_health_agent_through_the_hub(stack: Stack) -> None:
    await stack.reset(RUN)
    text, data = reply_of(await stack.chat("diet", "배고프다 엽기떡볶이 먹어도 될까?"))
    assert data and data["accepted"] and data["kind"] == "meals"
    assert "엽기떡볶이" in text and "가벼운 메뉴" in text
    assert text.endswith(
        "건강 에이전트에게 혈당 추세를 A2A로 물어보고 오늘 식사 기록과 함께 정리한 추천이에요."
    )
    assert [(s["from"], s["to"], s["kind"]) for s in data["trace"][:2]] == [
        ("diet", "health", "a2a"),
        ("health", "diet", "a2a"),
    ]
    assert no_values(data["trace"])
    text, data = reply_of(await stack.chat("diet", "오늘 나 뭐먹었어"))
    assert data and data["kind"] == "meals" and text.startswith("오늘 식사 기록이에요")


async def test_the_llm_answers_with_its_tools(caplog: pytest.LogCaptureFixture) -> None:
    """With the LLM on, it reads the records and asks the health agent over A2A itself; the trace
    shows those steps, the person's records go only into this agent's own LLM call."""
    caplog.set_level(logging.DEBUG)
    requests: list[dict[str, Any]] = []
    final = (
        "오늘은 탄수화물이 많았어요. 닭가슴살 샐러드를 권해요. "
        "건강 에이전트에게 혈당 추세를 A2A로 물어보고 정리했어요."
    )

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):  # a scene's sentence (llm.py): the fixed sentence is fine
            return httpx.Response(500)
        requests.append(body)
        done = [m for m in body["messages"] if m["role"] == "tool"]
        if not done:
            calls = [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "ask_agent",
                        "arguments": json.dumps({"agent": "health", "field": "glucose_trend"}),
                    },
                },
                {
                    "id": "c2",
                    "type": "function",
                    "function": {
                        "name": "read_records",
                        "arguments": json.dumps({"kind": "meals", "since": "2026-11-30"}),
                    },
                },
            ]
            message = {"role": "assistant", "content": None, "tool_calls": calls}
        else:
            message = {"role": "assistant", "content": final}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        text, data = reply_of(await stack.chat("diet", "배고프다 엽기떡볶이 먹어도 될까?"))
        health_text, _ = reply_of(await stack.chat("health", "요즘 어때"))
        await stack.settle()
    finally:
        await stack.close()
    assert text == final
    assert data and data["message"] == "chat"
    steps = [(s["from"], s["to"], s["kind"]) for s in data["trace"]]
    assert steps[:3] == [
        ("diet", "health", "a2a"),
        ("health", "diet", "a2a"),
        ("diet", "diet", "records"),
    ]
    assert steps[-1] == ("diet", "diet", "llm") and no_values(data["trace"])
    # The system prompt names the clock and the peers; the tool results carry the records.
    first, second = requests[0], requests[1]
    assert (
        "2026-11-30" in first["messages"][0]["content"]
        and "glucose_trend" in first["messages"][0]["content"]
    )
    tool_out = [m["content"] for m in second["messages"] if m["role"] == "tool"]
    assert any("rising_fast" in out for out in tool_out) and any("라면" in out for out in tool_out)
    assert health_text.endswith(DISCLAIMER)  # health always ends with it, whatever the LLM says
    lines = [r.getMessage() for r in caplog.records if not r.name.startswith("httpcore")]
    assert not any(final[:20] in line or "엽기떡볶이" in line for line in lines)


async def test_a_photo_with_the_words_goes_to_the_llm_on_the_vision_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The Hub relays a photo as an A2A file part: the agent's LLM sees it after the words, on the
    vision model; it is never logged or stored, and the trace says only that a photo was seen."""
    caplog.set_level(logging.DEBUG)
    photo = "/9j/4CB0dGVva2Jva2tpIHBob3Rv"  # base64 of a JPEG's first bytes and some more
    asked: list[dict[str, Any]] = []

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):
            return httpx.Response(500)
        asked.append(body)
        message = {"role": "assistant", "content": "떡볶이네요. 오늘은 반만 드세요."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        part = {"raw": photo, "mediaType": "image/jpeg", "filename": "photo-1.jpg"}
        text, data = reply_of(await stack.chat("diet", "이거 먹어도 돼?", photos=[part]))
        await stack.settle()
    finally:
        await stack.close()
    assert text == "떡볶이네요. 오늘은 반만 드세요."
    body = asked[0]
    assert body["model"] == "anthropic/claude-haiku-5.5"
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "이거 먹어도 돼?"},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{photo}"}},
    ]
    assert data and ("diet", "diet", "llm") in [
        (s["from"], s["to"], s["kind"]) for s in data["trace"]
    ]
    lines = [r.getMessage() for r in caplog.records if not r.name.startswith("httpcore")]
    assert not any(photo[:12] in line for line in lines)


async def test_the_health_agent_asks_lg_home_agent_to_set_up_the_bedroom() -> None:
    """'수면 환경 설정해 줘': the LLM calls ask_home, the agent sends one device.control per device
    to LG Home Agent over A2A (same request id), and the result DataPart tells the Hub what was
    asked and how it ended, with no record in it."""
    changes = [
        {"device": "bedroom_light", "command": "TURN_OFF"},
        {"device": "bedroom_ac", "command": "TURN_ON"},
        {"device": "bedroom_ac_temperature", "command": "SET", "value": 26},
        {"device": "bedroom_sleep_mode", "command": "TURN_ON"},
    ]
    outputs: list[str] = []

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):
            return httpx.Response(500)
        assert "ask_home" in [t["function"]["name"] for t in body["tools"]]
        done = [m for m in body["messages"] if m["role"] == "tool"]
        if not done:
            call = {
                "id": "h1",
                "type": "function",
                "function": {"name": "ask_home", "arguments": json.dumps({"changes": changes})},
            }
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
        else:
            outputs.append(done[0]["content"])
            message = {"role": "assistant", "content": "침실을 잘 준비로 맞춰 달라고 했어요."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        stack.root.requests.clear()
        text, data = reply_of(await stack.chat("health", "수면 환경 설정해 줘"))
        await stack.settle()
        asked = list(stack.root.requests)
        state = dict(stack.root.state)
    finally:
        await stack.close()
    assert text.startswith("침실을 잘 준비로 맞춰 달라고 했어요.")
    assert [r["action"]["device"] for r in asked] == [
        "input_boolean.bedroom_light",
        "input_boolean.bedroom_ac",
        "input_number.bedroom_ac_temperature",
        "input_boolean.bedroom_sleep_mode",
    ]
    assert len({r["request_id"] for r in asked}) == 1 and asked[0]["request_id"].startswith("chat-")
    assert state["input_boolean.bedroom_sleep_mode"] == "on"
    assert state["input_number.bedroom_ac_temperature"] == 26
    assert data and [c["accepted"] for c in data["home"]] == [True] * 4
    assert data["home"][2] == {
        "device": "input_number.bedroom_ac_temperature",
        "command": "SET",
        "value": 26,
        "accepted": True,
        "reason_code": "OK",
    }
    labels = [s["label"] for s in data["trace"]]
    assert "LG Home Agent에게 기기 4개 변경 요청" in labels and "기기 4/4개 처리" in labels
    assert '"name": "침실 에어컨 온도"' in outputs[0]  # the LLM reads the results in plain words


def test_a_change_outside_the_grants_or_the_values_is_refused_before_anything_is_sent() -> None:
    from partners.assistant import home_change
    from partners.config import Settings

    class Fake:
        settings = Settings.from_env("health", {})
        conf = settings.config.agents["health"]

    p = Fake()
    assert home_change(p, {"device": "living_tv", "command": "TURN_ON"}).startswith("'living_tv'")
    assert "18 to 28" in home_change(
        p, {"device": "bedroom_ac_temperature", "command": "SET", "value": 40}
    )
    assert "steps of 0.5" in home_change(
        p, {"device": "bedroom_ac_temperature", "command": "SET", "value": 26.3}
    )
    assert "SET one of" in home_change(
        p, {"device": "living_music", "command": "SET", "value": "x"}
    )
    ok = home_change(p, {"device": "bedroom_ac_temperature", "command": "SET", "value": 25.5})
    assert not isinstance(ok, str) and ok.value == 25.5


async def test_the_diet_agent_keeps_goals_and_counts_calories() -> None:
    """set_goal saves the person's daily goals (only in this agent's working folder); a meal is
    recorded with its calories (4/4/9 kcal per gram); today_summary sets the day against them."""
    outputs: list[str] = []
    script = [
        ("set_goal", {"kcal": 1700, "protein_g": 100}),
        (
            "write_record",
            {
                "kind": "meals",
                "record": {
                    "meal": "점심",
                    "food": "비빔밥",
                    "carb_g": 80,
                    "protein_g": 15,
                    "fat_g": 12,
                },
            },
        ),
        ("today_summary", {}),
    ]

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):
            return httpx.Response(500)
        names = [t["function"]["name"] for t in body["tools"]]
        assert "set_goal" in names and "today_summary" in names
        done = [m for m in body["messages"] if m["role"] == "tool"]
        outputs[:] = [m["content"] for m in done]
        if len(done) < len(script):
            name, args = script[len(done)]
            call = {
                "id": f"c{len(done)}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
        else:
            message = {"role": "assistant", "content": "기록했어요."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        text, data = reply_of(
            await stack.chat("diet", "목표 1700kcal로 하고 점심 비빔밥 기록해 줘")
        )
        await stack.settle()
    finally:
        await stack.close()
    assert text == "기록했어요."
    goals = json.loads(outputs[0])["goals"]
    assert goals["kcal"] == 1700 and goals["protein_g"] == 100 and goals["fat_g"] == 60
    assert json.loads(outputs[1])["saved"]["kcal"] == 4 * 80 + 4 * 15 + 9 * 12
    summary = json.loads(outputs[2])
    assert summary["goals"]["kcal"] == 1700
    assert summary["left"]["kcal"] == 1700 - summary["total"]["kcal"]
    labels = [s["label"] for s in data["trace"]]
    assert "하루 목표 저장" in labels and "오늘 먹은 양과 목표 확인" in labels


def test_the_diet_card_shows_what_it_can_do() -> None:
    from partners.card import build_card
    from partners.config import Settings

    skills = {s.id: s for s in build_card(Settings.from_env("diet", {})).skills}
    assert skills["diet.goal"].name == "목표 칼로리·영양소 설정"
    write = skills["diet.records.write"]
    assert write.name == "사진·대화로 칼로리 계산하고 기록" and "image/jpeg" in write.input_modes
    assert skills["diet.recommend"].name == "오늘 먹을 음식 추천"


def test_an_answer_for_lg_home_agent_keeps_no_record_value() -> None:
    from partners.assistant import without_records

    said = (
        "몸 상태는 무리하지 않기예요. 혈당은 19:30에 194 mg/dL였어요.\n• 걷기 20분으로 줄여요\n"
        "• 어제 5.4시간 잤어요. 3,284kcal 먹었어요. 단백질 109g이에요. 침실을 26도로 맞췄어요."
    )
    assert (
        without_records(said)
        == "몸 상태는 무리하지 않기예요. 걷기 20분으로 줄여요. 침실을 26도로 맞췄어요."
    )


async def test_lg_home_agent_gets_conclusions_and_the_person_gets_nothing_raw() -> None:
    """LG Home Agent asks (metadata.audience "home"): the agent is told its answer goes to LG Home
    Agent, and a sentence with a record's value is dropped even when the LLM writes one."""
    asked: list[dict[str, Any]] = []

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):
            return httpx.Response(500)
        asked.append(body)
        message = {
            "role": "assistant",
            "content": "혈당이 빠르게 오르고 있어요. 오늘 19:30에 194 mg/dL였어요. "
            "식후에 가볍게 걸어요.",
        }
        return httpx.Response(200, json={"choices": [{"message": message}]})

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        text, data = reply_of(await stack.chat("health", "내 혈당 어때?", audience="home"))
        person, _ = reply_of(await stack.chat("health", "내 혈당 어때?", context_id="ctx-2"))
    finally:
        await stack.close()
    assert text == "혈당이 빠르게 오르고 있어요. 식후에 가볍게 걸어요."
    assert DISCLAIMER not in text  # LG Home Agent tells the person, the app keeps the note on top
    assert data and data["accepted"]
    system = asked[0]["messages"][0]["content"]
    assert "LG Home Agent에게 가고" in system and "기록의 값은 쓰지 않는다" in system
    assert "194 mg/dL" in person  # the person's own chat with the agent still shows their records


async def test_without_the_llm_lg_home_agent_gets_one_line_and_no_record() -> None:
    async def llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        text, data = reply_of(await stack.chat("diet", "오늘 뭐 먹었는지 알려 줘", audience="home"))
    finally:
        await stack.close()
    assert text.startswith("식단 에이전트가 지금 답을 정리하지 못했어요")
    assert data and data["accepted"] and "records" not in data


async def test_lg_home_agent_asks_with_its_turn_pass_and_gets_conclusions_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """LG Home Agent sends the person's question itself, with the Hub's pass for this agent and
    chat turn: the answer is for LG Home Agent (conclusions, no record value) whatever the message
    says, the pass carries nothing but that question, and it works for its own agent only."""

    async def llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools"):
            return httpx.Response(500)
        message = {
            "role": "assistant",
            "content": "혈당이 빠르게 오르고 있어요. 오늘 19:30에 194 mg/dL였어요. 걸어요.",
        }
        return httpx.Response(200, json={"choices": [{"message": message}]})

    caplog.set_level(logging.INFO, logger="partners.wire")
    stack = await start_stack(llm=llm)
    try:
        await stack.reset(RUN)
        token = stack.cloud.grant("health", wire_text=True)
        message = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": "내 혈당 어때?"}]}
        text, data = reply_of(await stack.a2a("health", token, {"message": message}))
        records = await stack.a2a(
            "health", token, send_params({"type": "records.read", "kind": "glucose"})
        )
        query = send_params({"type": "context.query", "fields": ["glucose_trend"]})
        refused = await stack.a2a("health", token, query)
        other = await stack.http.post(
            f"{stack.urls['diet']}/a2a/v1",
            json=rpc("SendMessage", {"message": message}),
            headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"},
        )
    finally:
        await stack.close()
    assert text == "혈당이 빠르게 오르고 있어요. 걸어요."
    assert data and data["accepted"]
    assert task_result(records)[1]["reason_code"] == "UNAUTHORIZED"
    assert task_result(refused)[1]["reason_code"] == "UNAUTHORIZED"
    assert other.status_code == 401  # the pass is health's, not diet's
    lines = [
        json.loads(r.getMessage().removeprefix("A2A-WIRE "))
        for r in caplog.records
        if r.name == "partners.wire" and r.getMessage().startswith("A2A-WIRE ")
    ]
    sent = [w for w in lines if w["from"] == "root" and w["dir"] == "request"]
    answered = [w for w in lines if w["to"] == "root" and w.get("turn")]
    assert sent and answered and sent[0]["turn"] == "turn-1234"
    assert sent[0]["body"]["params"]["message"]["parts"][0]["text"] == "내 혈당 어때?"
    reply = answered[0]["body"]["result"]["task"]["artifacts"][0]["parts"][0]["text"]
    assert reply == "혈당이 빠르게 오르고 있어요. 걸어요."
    leaked = [r for r in caplog.records if token in r.getMessage() or "mg/dL" in r.getMessage()]
    assert not leaked, [(r.name, r.getMessage()[:300]) for r in leaked]


async def test_the_wire_log_masks_lg_home_agents_words_unless_the_hub_shows_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    caplog.set_level(logging.INFO, logger="partners.wire")
    stack = await start_stack(llm=llm)
    try:
        token = stack.cloud.grant("diet")
        message = {"messageId": "m-2", "role": "ROLE_USER", "parts": [{"text": "저녁 추천해 줘"}]}
        await stack.a2a("diet", token, {"message": message})
    finally:
        await stack.close()
    said = [r.getMessage() for r in caplog.records if r.name == "partners.wire"]
    assert any("‹텍스트 8자›" in line for line in said)
    assert not any("저녁 추천해 줘" in line for line in said)
