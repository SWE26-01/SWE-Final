"""Chat text: Haiku words a sentence from labels; the guard, the cache and the fallbacks."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from partners.llm import Composer, allowed_numbers, guard, tidy
from partners.messages import PURPOSES, TEMPLATES

PLAN = {
    "body_state": "caution",
    "minutes_since_meal": 25,
    "plan_today": "walk20_stretch10",
    "walk_min": 20,
    "stretch_min": 10,
    "strength_at": "07:00",
    "strength_min": 30,
}
EXAMPLES: dict[str, list[dict[str, Any]]] = {
    "meal.notice": [
        {"meal_balance": "carb_heavy", "glucose_trend": "rising_fast", "announcement": "played"},
        {"meal_balance": "carb_heavy", "glucose_trend": None, "announcement": "refused"},
        {"meal_balance": "balanced", "glucose_trend": "stable", "announcement": "none"},
    ],
    "plan.proposal": [PLAN, {**PLAN, "minutes_since_meal": None}],
    "plan.keep": [{"plan_today": "strength_40", "minutes": 40}],
    "walk.result": [{"reason_code": c} for c in ("OK", "PARTIAL", "UNAUTHORIZED")],
    "pace.notice": [{"heart_rate_zone": z} for z in ("above_target", "below", "in_target")],
    "relax.proposal": [{"stress": "high", "session_state": "done", "guide_min": 10}],
    "relax.result": [{"reason_code": c} for c in ("OK", "PARTIAL", "PEER_UNREACHABLE")],
    "bedtime.notice": [{"reason_code": c, "ac_temperature": 26} for c in ("OK", "PARTIAL")],
    "morning.diet": [
        {"breakfast": "protein_rich", "announcement": a} for a in ("played", "refused")
    ],
    "morning.workout": [
        {"body_state": b, "plan": "lower_body_strength", "minutes": 30, "at": "07:00"}
        for b in ("ok", "caution", None)
    ],
    "chat.help": [
        {
            "agent": "식단 에이전트",
            "kinds": "식사",
            "read_example": "최근 식사 기록",
            "write_example": "점심에 비빔밥 먹었어",
        },
        {
            "agent": "운동 에이전트",
            "kinds": "운동·인바디",
            "read_example": "이번 주 운동 기록",
            "write_example": "오늘 걸었어",
            "ask_example": "오늘 운동 뭐 할까",
        },
    ],
    "decision.declined": [{}],
    "decision.expired": [{}],
}


def test_every_fixed_sentence_passes_the_guard() -> None:
    assert set(EXAMPLES) == set(TEMPLATES) == set(PURPOSES)
    for key, cases in EXAMPLES.items():
        for labels in cases:
            text = TEMPLATES[key](labels)
            assert guard(text, allowed_numbers(labels, text)), (key, text)


@pytest.mark.parametrize(
    "text",
    [
        "혈당이 211 mg/dL까지 올랐어요.",
        "심박이 137bpm이에요.",
        "방금 855 kcal를 드셨어요.",
        "탄수화물을 142g 드셨어요.",
        "체지방이 28.9%예요.",
        "인슐린을 챙기세요.",
        "당뇨 관리를 위해 걸어요.",
        "약을 드실 시간이에요.",
        "약 먹고 쉬세요.",
        "진단을 받아 보세요.",
        "Take your medication.",
        "식후 47분이 지났어요.",  # a number that is not in the labels
        "",
        "가" * 201,
    ],
)
def test_the_guard_refuses(text: str) -> None:
    assert not guard(text, {"25", "20", "10"})


def test_the_guard_allows_label_numbers_and_ordinary_words() -> None:
    assert guard("식후 25분이 지났어요. 20분 걸어요.", {"25", "20"})
    assert guard("예약해 둔 운동은 내일로 옮겨요.", set())  # 약 inside a word is fine
    assert guard("에어컨을 26도로 맞췄어요.", {"26"})


def test_tidy() -> None:
    assert tidy('메시지: "오늘은 걸어요."\n') == "오늘은 걸어요."
    assert tidy("  두 줄\n  메시지  ") == "두 줄 메시지"


def make(handler, **kw) -> Composer:  # noqa: ANN001 - an httpx handler
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    defaults = {
        "enabled": True,
        "api_key": "k",
        "model": "anthropic/claude-haiku-5.5",
        "base_url": "http://llm.test/api/v1",
        "timeout": 4.0,
    }
    return Composer(http=http, **{**defaults, **kw})


def answer(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def test_haiku_words_the_message_from_labels_only() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer k"
        assert request.url == "http://llm.test/api/v1/chat/completions"
        return answer("식후 25분이 지났어요. 오늘은 걷기 20분과 스트레칭 10분을 추천해요.")

    llm = make(handler)
    text = await llm.compose("plan.proposal", PLAN, "운동 에이전트")
    assert text == "식후 25분이 지났어요. 오늘은 걷기 20분과 스트레칭 10분을 추천해요."
    [body] = seen
    assert (body["model"], body["temperature"]) == ("anthropic/claude-haiku-5.5", 0)
    system, user = body["messages"]
    assert "운동 에이전트" in system["content"]
    assert json.dumps(PLAN, ensure_ascii=False, sort_keys=True) in user["content"]


async def test_answers_are_cached_per_message_and_labels() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return answer("심박이 높아서 속도를 늦추도록 했어요.")

    llm = make(handler)
    labels = {"heart_rate_zone": "above_target"}
    first = await llm.compose("pace.notice", labels, "건강 에이전트")
    assert await llm.compose("pace.notice", dict(labels), "건강 에이전트") == first
    assert calls == 1
    await llm.compose("pace.notice", {"heart_rate_zone": "below"}, "건강 에이전트")
    assert calls == 2


async def test_refused_failed_or_slow_answers_fall_back(caplog: pytest.LogCaptureFixture) -> None:
    labels = {"heart_rate_zone": "above_target"}
    fixed = TEMPLATES["pace.notice"](labels)

    unsafe = make(lambda r: answer("심박이 137 bpm이라 위험해요."))
    assert await unsafe.compose("pace.notice", labels, "건강 에이전트") == fixed
    assert await unsafe.compose("pace.notice", labels, "건강 에이전트") == fixed
    assert unsafe.calls == 2  # a refused answer is not cached

    broken = make(lambda r: httpx.Response(500))
    assert await broken.compose("pace.notice", labels, "건강 에이전트") == fixed

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return answer("늦은 답")

    assert await make(slow, timeout=0.05).compose("pace.notice", labels, "건강 에이전트") == fixed
    assert all("137" not in r.getMessage() for r in caplog.records)  # texts are never logged


async def test_off_uses_the_fixed_sentences_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no LLM call when PARTNER_LLM=off")

    labels = {"heart_rate_zone": "below"}
    for llm in (make(handler, enabled=False), make(handler, api_key=None)):
        assert await llm.compose("pace.notice", labels, "x") == TEMPLATES["pace.notice"](labels)
        assert llm.calls == 0
