"""The whole evening (docs/evening-scenario.md §4) against a fake Hub and a fake LG Home Agent."""

from __future__ import annotations

from collections import defaultdict

from .conftest import RUN
from .support import INITIAL, Stack, task_result

LIVING = "input_boolean.living_"
SELECT = "input_select."


def device_calls(stack: Stack, request_id: str) -> list[tuple[str, str, object]]:
    return [
        (r["action"]["device"], r["action"]["command"], r["action"].get("value"))
        for r in stack.root.requests
        if r["request_id"] == request_id
    ]


async def test_reset_puts_every_device_back_and_subscribes(stack: Stack) -> None:
    stack.root.state.update(
        {
            "input_boolean.living_tv": "on",
            "input_select.living_music": "calm",
            "input_boolean.bedroom_sleep_mode": "on",
            "input_number.bedroom_ac_temperature": 26.0,
        }
    )
    answers = await stack.reset(RUN)
    assert {a["request_id"] for a in answers.values()} == {f"{RUN}-reset"}
    assert all(a["ok"] for a in answers.values())
    expected = dict(INITIAL, **{"input_boolean.bedroom_light": "off"})
    assert stack.root.state == expected
    # Each agent resets only what it may request, one device.control each.
    assert len(device_calls(stack, f"{RUN}-reset/workout")) == 6
    assert device_calls(stack, f"{RUN}-reset/diet") == [
        ("input_select.living_announcement", "SET", "none")
    ]
    assert ("input_number.bedroom_ac_temperature", "SET", 24) in device_calls(
        stack, f"{RUN}-reset/health"
    )
    # Subscriptions follow the person's grants.
    subs = {a: p.publisher.subscribers for a, p in stack.partners.items()}
    assert subs["health"] == {
        "diet": ["glucose_trend"],
        "workout": ["body_state", "heart_rate_zone"],
    }
    assert subs["diet"] == {"health": ["meal_balance"], "workout": ["minutes_since_meal"]}
    assert subs["workout"] == {"health": ["session_state"]}


async def test_the_whole_evening(evening: Stack) -> None:
    s = evening
    # 19:30 meal: diet shares, health answers with glucose_trend, diet asks for the announcement.
    out = await s.scene(RUN, "meal")
    assert out == {
        "diet": {"ok": True, "request_id": f"{RUN}-1930", "reason_code": "OK", "led": True}
    }
    assert s.root.state["input_select.living_announcement"] == "meal_warning"
    assert device_calls(s, f"{RUN}-1930/announce") == [
        ("input_select.living_announcement", "SET", "meal_warning")
    ]
    assert s.partners["diet"].store.get("health.glucose_trend") == "rising_fast"
    assert s.partners["health"].store.get("diet.meal_balance") == "carb_heavy"
    assert s.partners["workout"].store.get("diet.minutes_since_meal") == 20
    assert s.partners["workout"].store.get("health.body_state") == "caution"
    meal = s.cloud.inbox[-1]
    assert (meal["from"], meal["request_id"], meal["clock"], meal["run"]) == (
        "diet",
        f"{RUN}-1930",
        "19:30",
        RUN,
    )
    assert "proposal" not in meal and "탄수화물" in meal["text"]

    # 19:35 plan: workout asks health and diet, proposes, and waits.
    out = await s.scene(RUN, "plan")
    assert out["workout"]["request_id"] == f"{RUN}-1935"
    [plan] = s.cloud.proposals("workout")
    assert plan["proposal"]["title"] == "식후 걷기 20분 + 스트레칭 10분"
    assert "25분" in plan["text"]  # minutes_since_meal asked at 19:35
    assert s.partners["workout"].plan == "walk20_stretch10"
    assert device_calls(s, f"{RUN}-1935/accept") == []

    # 19:50 the person accepts: the proposal Task continues and the room is set up.
    state, answer = task_result(await s.decide(plan, "accept"))
    assert state == "TASK_STATE_COMPLETED"
    assert answer["accepted"] is True and answer["reason_code"] == "OK"
    assert len(answer["results"]) == 5
    assert device_calls(s, f"{RUN}-1935/accept") == [
        ("input_boolean.living_tv", "TURN_ON", None),
        ("input_select.living_tv_content", "SET", "walking"),
        ("input_boolean.living_light", "TURN_ON", None),
        ("input_select.living_light_scene", "SET", "bright"),
        ("input_select.living_music", "SET", "upbeat"),
    ]
    assert s.partners["health"].store.get("workout.session_state") == "walking"

    # 20:00 pace: health shares heart_rate_zone, workout slows the video and the music.
    await s.scene(RUN, "pace")
    assert device_calls(s, f"{RUN}-2000/pace") == [
        ("input_select.living_tv_speed", "SET", "slow"),
        ("input_select.living_music", "SET", "moderate"),
    ]
    assert s.cloud.inbox[-1]["from"] == "health" and "심박" in s.cloud.inbox[-1]["text"]

    # 20:10 stretch: workout switches the room, no chat message.
    before = len(s.cloud.inbox)
    await s.scene(RUN, "stretch")
    assert device_calls(s, f"{RUN}-2010/stretch") == [
        ("input_select.living_tv_content", "SET", "stretching"),
        ("input_select.living_light_scene", "SET", "soft"),
    ]
    assert len(s.cloud.inbox) == before

    # 21:30 relax: health asks workout (done stretching) and proposes a breathing guide.
    await s.scene(RUN, "relax")
    [relax] = s.cloud.proposals("health")
    assert relax["request_id"] == f"{RUN}-2130" and relax["proposal"]["title"] == "호흡 가이드 10분"
    state, answer = task_result(await s.decide(relax, "accept"))
    assert (state, answer["reason_code"]) == ("TASK_STATE_COMPLETED", "OK")
    assert device_calls(s, f"{RUN}-2130/accept") == [
        ("input_select.living_light_scene", "SET", "indirect"),
        ("input_select.living_music", "SET", "calm"),
        ("input_select.living_tv_content", "SET", "breathing"),
    ]

    # 22:30 bedtime.
    out = await s.scene(RUN, "bedtime")
    assert out["health"]["reason_code"] == "OK"
    assert device_calls(s, f"{RUN}-2230/bedtime") == [
        ("input_boolean.bedroom_light", "TURN_OFF", None),
        ("input_boolean.bedroom_ac", "TURN_ON", None),
        ("input_number.bedroom_ac_temperature", "SET", 26),
        ("input_boolean.bedroom_sleep_mode", "TURN_ON", None),
    ]
    assert "26도" in s.cloud.inbox[-1]["text"]

    # Next day 07:00: the LG Home Agent refuses the announcement (sleep mode); diet writes instead.
    before = len(s.cloud.inbox)
    out = await s.scene(RUN, "morning")
    assert out["diet"]["reason_code"] == "SAFETY_POLICY" and out["diet"]["ok"] is True
    assert out["workout"]["request_id"] == f"{RUN}-0700"
    assert s.root.state["input_select.living_announcement"] == "meal_warning"
    morning = s.cloud.inbox[before:]
    assert [m["from"] for m in morning] == ["diet", "workout"]
    assert all(m["request_id"] == f"{RUN}-0700" and m["clock"] == "07:00" for m in morning)
    assert "단백질" in morning[0]["text"] and "30분" in morning[1]["text"]

    assert s.root.state == {
        **INITIAL,
        "input_boolean.living_light": "on",
        "input_select.living_light_scene": "indirect",
        "input_boolean.living_tv": "on",
        "input_select.living_tv_content": "breathing",
        "input_select.living_tv_speed": "slow",
        "input_select.living_music": "calm",
        "input_select.living_announcement": "meal_warning",
        "input_boolean.bedroom_light": "off",
        "input_boolean.bedroom_ac": "on",
        "input_number.bedroom_ac_temperature": 26.0,
        "input_boolean.bedroom_sleep_mode": "on",
    }

    # Every device request of a step shares the step's request id; all ids follow the rule.
    by_id = defaultdict(set)
    for r in s.root.requests:
        by_id[r["request_id"]].add(r["requester"])
        assert r["request_id"].startswith(f"{RUN}-")
    assert all(len(requesters) == 1 for requesters in by_id.values())


async def test_collector_events_name_fields_and_the_user(evening: Stack) -> None:
    s = evening
    await s.scene(RUN, "meal")
    await s.scene(RUN, "plan")
    await s.decide(s.cloud.proposals("workout")[0], "accept")
    await s.settle()
    events = s.cloud.events
    allowed = {
        "ts", "agent", "dir", "to", "from", "type", "request_id", "on_behalf_of", "action",
        "fields", "accepted", "reason_code", "rule",
    }  # fmt: skip
    assert all(set(e) <= allowed for e in events)  # never `message`, never a value
    share = [e for e in events if e.get("type") == "context.update" and e["dir"] == "out"]
    assert {"agent": "diet", "to": "health", "fields": ["meal_balance"]}.items() <= share[0].items()
    assert any(e["dir"] == "rule" and e["rule"] == "scene=meal" for e in events)
    to_user = [(e["agent"], e["type"]) for e in events if e.get("to") == "user"]
    assert to_user == [("diet", "user.message"), ("workout", "user.proposal")]
    [decision] = [e for e in events if e.get("from") == "user"]
    assert decision == {
        **decision,
        "agent": "workout",
        "dir": "in",
        "type": "user.decision",
        "request_id": f"{RUN}-1935/accept",
        "accepted": True,
        "reason_code": "OK",
    }
    controls = [e for e in events if e.get("type") == "device.control" and e["dir"] == "out"]
    assert controls[0]["action"] == {
        "device": "input_select.living_announcement",
        "command": "SET",
        "value": "meal_warning",
    }
