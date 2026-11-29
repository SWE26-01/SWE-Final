"""The HTTP surface besides A2A: the Hub's token handoff, /health and the scenario runner's /sim."""

from __future__ import annotations

from .conftest import RUN
from .support import SCENARIO_TOKEN, Stack


async def test_health_tells_whether_the_agent_has_a_hub_token(stack: Stack) -> None:
    for agent in ("workout", "diet", "health"):
        res = await stack.http.get(f"{stack.urls[agent]}/health")
        assert res.json() == {"ok": True, "ready": True, "agent": agent}


async def test_the_handoff_is_checked_with_the_hub(stack: Stack) -> None:
    url = f"{stack.urls['diet']}/hub/connection"
    diet = stack.cloud.connections["diet"]
    # Someone else's token, a token the Hub does not know, a wrong agent id, a missing field.
    other = stack.cloud.connections["health"].token
    for body in (
        {"agent_id": "diet", "token": other, "hub_key": "k"},
        {"agent_id": "diet", "token": "made-up", "hub_key": "k"},
        {"agent_id": "health", "token": diet.token, "hub_key": "k"},
    ):
        res = await stack.http.post(url, json=body)
        assert res.status_code == 403, body
    assert (await stack.http.post(url, json={"agent_id": "diet"})).status_code == 422
    assert stack.partners["diet"].hub.hub_key == diet.hub_key  # nothing replaced

    # A new connection replaces token and key.
    res = await stack.cloud.connect(stack.http, "diet", stack.urls["diet"])
    assert res.json() == {"ok": True, "agent": "diet", "ready": True}
    assert stack.partners["diet"].hub.token == stack.cloud.connections["diet"].token


async def test_the_handoff_needs_a_reachable_hub(stack: Stack) -> None:
    stack.partners["health"].hub.base_url = "http://127.0.0.1:9"
    res = await stack.http.post(
        f"{stack.urls['health']}/hub/connection",
        json={"agent_id": "health", "token": "t", "hub_key": "k"},
    )
    assert res.status_code == 502 and res.json()["error"] == "HUB_UNREACHABLE"


async def test_sim_needs_the_scenario_token(stack: Stack) -> None:
    url = f"{stack.urls['diet']}/sim/scene"
    body = {"run": RUN, "scene": "meal", "clock": "19:30"}
    assert (await stack.http.post(url, json=body)).status_code == 401
    bad = {"Authorization": "Bearer guess"}
    assert (await stack.http.post(url, json=body, headers=bad)).status_code == 401
    stack.partners["diet"].settings.scenario_token = None
    res = await stack.http.post(
        url, json=body, headers={"Authorization": f"Bearer {SCENARIO_TOKEN}"}
    )
    assert res.status_code == 503


async def test_sim_checks_its_input(stack: Stack) -> None:
    for body, status in (
        ({"run": "Bad-Run", "scene": "meal"}, 422),
        ({"run": RUN, "scene": "brunch"}, 404),
        ({"run": RUN, "scene": "meal", "clock": "7pm"}, 422),
    ):
        res = await stack.sim("diet", "scene", body)
        assert res.status_code == status, body
    assert (await stack.sim("diet", "reset", {"run": ""})).status_code == 422


async def test_sim_needs_a_hub_token(stack: Stack) -> None:
    stack.partners["diet"].disconnect()
    res = await stack.sim("diet", "scene", {"run": RUN, "scene": "meal"})
    assert (res.status_code, res.json()["error"]) == (409, "NOT_READY")


async def test_only_the_leading_agent_acts(evening: Stack) -> None:
    res = await evening.sim("health", "scene", {"run": RUN, "scene": "meal", "clock": "19:30"})
    assert res.json() == {"ok": True, "request_id": None, "led": False}
    assert evening.root.requests == [] and evening.cloud.inbox == []
    assert evening.partners["health"].now == evening.partners["health"].start  # 19:30


async def test_one_scene_at_a_time(evening: Stack) -> None:
    diet = evening.partners["diet"]
    async with diet.lock:
        res = await evening.sim("diet", "scene", {"run": RUN, "scene": "meal"})
        assert (res.status_code, res.json()["error"]) == (409, "BUSY")
        res = await evening.sim("diet", "reset", {"run": RUN})
        assert res.status_code == 409


async def test_a_new_run_starts_clean(evening: Stack) -> None:
    await evening.scene(RUN, "meal")
    await evening.scene(RUN, "plan")
    assert evening.partners["workout"].plan == "walk20_stretch10"
    answers = await evening.reset("ev0b5e55")
    assert {a["request_id"] for a in answers.values()} == {"ev0b5e55-reset"}
    workout, diet = evening.partners["workout"], evening.partners["diet"]
    assert (workout.plan, workout.session, workout.run) == ("strength_40", "idle", "ev0b5e55")
    assert diet.store.get("health.glucose_trend") is None
    assert evening.root.state["input_select.living_announcement"] == "none"
    out = await evening.scene("ev0b5e55", "meal")
    assert out["diet"]["request_id"] == "ev0b5e55-1930"
