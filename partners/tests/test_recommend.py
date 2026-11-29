"""Advice in chat (config.yaml `recommend`): the question the Hub routes to an agent when the person
talks to LG Home Agent ("뭘 먹으면 될까"). Each agent answers it with deterministic rules from its
own records and the labels it holds, only to the person: no LLM, no log line, no other agent."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from partners import chat
from partners.config import DATA_DIR
from partners.feed import Session
from partners.messages import DISCLAIMER
from partners.records import RecordBook

from .support import Stack, start_stack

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


async def test_each_agent_answers_its_advice_through_the_hub(stack: Stack) -> None:
    await stack.reset(RUN)
    text, data = reply_of(await stack.chat("diet", HUNGRY))
    assert data == {"accepted": True, "reason_code": "OK", "message": "advice", "kind": "meals"}
    assert "내일 아침" in text and len(bullets(text)) >= 2

    await stack.scene(RUN, "meal")  # health answers diet with glucose_trend=rising_fast
    await stack.settle()
    text, _ = reply_of(await stack.chat("diet", "메뉴 추천해 줘"))
    assert "혈당이 빠르게" in text

    text, _ = reply_of(await stack.chat("workout", "오늘 운동 뭐 할까"))
    assert "하체 근력" in text or "걷기" in text
    await stack.scene(RUN, "plan")  # workout asks health: body_state=caution
    await stack.settle()
    text, _ = reply_of(await stack.chat("workout", "운동 추천해 줘"))
    assert "무리하지 않는 게" in text and "걷기 20분" in text

    text, data = reply_of(await stack.chat("health", "요즘 혈당 어때"))
    assert data and data["kind"] == "glucose"
    assert "mg/dL" in text and text.endswith(DISCLAIMER)

    text, _ = reply_of(await stack.chat("workout", HUNGRY))
    assert "식단 에이전트" in text  # the diet agent answers that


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
    assert "뭘 먹으면 될까" in diet["examples"] and diet["name"] == "메뉴 추천"


async def test_advice_never_reaches_the_llm_or_a_log(caplog: pytest.LogCaptureFixture) -> None:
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
    assert asked == []  # deterministic, from records: never worded by the LLM
    lines = [r.getMessage() for r in caplog.records if not r.name.startswith("httpcore")]
    for text in texts:
        for piece in [p for p in text.splitlines() if len(p) > 6]:
            assert not any(piece in line for line in lines), piece
    assert not any(HUNGRY in line for line in lines)
