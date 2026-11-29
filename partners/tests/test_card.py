"""The Agent Cards: standard A2A v1.0 fields only, read the way the Hub reads them."""

from __future__ import annotations

from typing import Any

import httpx
from a2a.client.card_resolver import A2ACardResolver
from a2a.types.a2a_pb2 import AgentCard
from google.protobuf.json_format import ParseDict

from .support import CONFIG, Stack

ROLES = ("room", "home", "external")


def card_tags(card: dict[str, Any]) -> dict[str, Any]:
    """services/common/agentcard.py `card_tags`, plus the request:/context: tags of the spec."""
    tags: list[str] = []
    for skill in card.get("skills") or []:
        if isinstance(skill, dict) and isinstance(skill.get("tags"), list):
            tags += [t for t in skill["tags"] if isinstance(t, str) and t not in tags]

    def after(prefix: str) -> list[str]:
        return [t.removeprefix(prefix) for t in tags if t.startswith(prefix) and t != prefix]

    return {
        "role": next((r for r in ROLES if r in tags), None),
        "space": (after("space:") or [None])[0],
        "owned_devices": after("device:"),
        "provided_fields": after("field:"),
        "requests": after("request:"),
        "contexts": after("context:"),
    }


async def test_cards_are_plain_a2a_v1(stack: Stack) -> None:
    for agent in ("workout", "diet", "health"):
        res = await stack.http.get(f"{stack.urls[agent]}/.well-known/agent-card.json")
        card = res.json()
        ParseDict(card, AgentCard())  # strict: an unknown field would raise
        assert card["name"] == agent
        assert card["supportedInterfaces"] == [
            {
                "url": f"{stack.urls[agent]}/a2a/v1",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }
        ]
        assert "extensions" not in card.get("capabilities", {})
        assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"]["scheme"] == "Bearer"
        assert card["securityRequirements"] == [{"schemes": {"bearer": {}}}]
        assert "url" not in card and "protocolVersion" not in card  # no v0.3 fields


async def test_card_tags_say_what_the_agent_shares_and_asks_for(stack: Stack) -> None:
    async with httpx.AsyncClient() as http:
        card = await A2ACardResolver(http, stack.urls["workout"]).get_agent_card()
    assert card.skills[-1].id == "workout.plan"  # sharing with agents comes after the person's
    tags = {
        a: card_tags((await stack.http.get(f"{u}/.well-known/agent-card.json")).json())
        for a, u in stack.urls.items()
        if a in CONFIG.agents
    }
    assert tags["diet"] == {
        "role": "external",
        "space": None,
        "owned_devices": [],
        "provided_fields": ["meal_balance", "minutes_since_meal"],
        "requests": ["input_select.living_announcement"],
        "contexts": ["health.glucose_trend"],
    }
    assert tags["health"]["provided_fields"] == [
        "glucose_trend",
        "heart_rate_zone",
        "body_state",
        "stress",
    ]
    assert tags["health"]["contexts"] == ["diet.meal_balance", "workout.session_state"]
    assert "input_number.bedroom_ac_temperature" in tags["health"]["requests"]
    assert tags["workout"]["provided_fields"] == ["plan_today", "session_state"]
    assert tags["workout"]["requests"] == [
        "input_boolean.living_tv",
        "input_select.living_tv_content",
        "input_select.living_tv_speed",
        "input_boolean.living_light",
        "input_select.living_light_scene",
        "input_select.living_music",
    ]
    # Every context: tag names a field another agent shares.
    shared = {f"{a}.{f}" for a, t in tags.items() for f in t["provided_fields"]}
    assert {c for t in tags.values() for c in t["contexts"]} <= shared


async def test_the_person_reads_what_they_can_do_first(stack: Stack) -> None:
    """The 기능 tab lists the card's skills in order: the diet agent's demo goes goal, logging by
    words or photo, today's food; reading records and sharing with other agents come after."""
    card = (await stack.http.get(f"{stack.urls['diet']}/.well-known/agent-card.json")).json()
    assert [s["name"] for s in card["skills"]] == [
        "목표 칼로리·영양소 설정",
        "사진·대화로 칼로리 계산하고 기록",
        "오늘 먹을 음식 추천",
        "오늘 먹은 것 보기 (목표 대비)",
        "식사 균형 공유",
    ]
    assert any(m.startswith("image/") for m in card["skills"][1]["inputModes"])
