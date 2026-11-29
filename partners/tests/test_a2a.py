"""A2A v1.0 between partners over real HTTP: context sharing, ACL, STALE, auth and ownership."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
from a2a.client import ClientConfig, create_client
from a2a.types.a2a_pb2 import Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict, ParseDict

from partners.context import iso
from partners.feed import sim_time

from .conftest import RUN
from .support import Stack, rpc, send_params, task_result


def query(fields: list[str], requester: str) -> dict:
    return {"type": "context.query", "requester": requester, "subject": "user1", "fields": fields}


async def test_query_round_trip_restores_ints(evening: Stack) -> None:
    workout = evening.partners["workout"]
    health = await workout.ask("health", ["body_state", "heart_rate_zone"], f"{RUN}-1935/ask")
    assert health == {"body_state": "caution", "heart_rate_zone": "below"}
    diet = await workout.ask("diet", ["minutes_since_meal"], f"{RUN}-1935/ask")
    assert diet == {"minutes_since_meal": 25}
    assert type(diet["minutes_since_meal"]) is int  # protobuf sent 25.0
    assert workout.store.get("diet.minutes_since_meal") == 25
    assert evening.partners["diet"].now == sim_time("19:35")  # the receiver follows the id


async def test_a_stock_sdk_client_reads_the_card_and_talks(evening: Stack) -> None:
    headers = {"Authorization": f"Bearer {evening.token('diet')}"}
    async with httpx.AsyncClient(headers=headers, timeout=10) as http:
        client = await create_client(
            evening.urls["health"], client_config=ClientConfig(streaming=False, httpx_client=http)
        )
        msg = Message(
            message_id=str(uuid.uuid4()),
            role=Role.ROLE_USER,
            parts=[ParseDict({"data": query(["glucose_trend"], "diet")}, Part())],
        )
        responses = [r async for r in client.send_message(SendMessageRequest(message=msg))]
    task = MessageToDict(responses[-1])["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    data = task["artifacts"][0]["parts"][0]["data"]
    assert data["values"] == {"glucose_trend": "rising_fast"}  # 19:30, right after the reset
    assert data["granted"] == ["glucose_trend"] and data["reason_code"] == "OK"


async def test_requests_without_a_valid_token_are_refused_over_http(evening: Stack) -> None:
    url = f"{evening.urls['health']}/a2a/v1"
    body = rpc("SendMessage", send_params(query(["stress"], "diet")))
    v1 = {"A2A-Version": "1.0"}
    assert (await evening.http.post(url, json=body, headers=v1)).status_code == 401
    bad = {**v1, "Authorization": "Bearer nope"}
    assert (await evening.http.post(url, json=body, headers=bad)).status_code == 401
    get = rpc("GetTask", {"id": "x"})
    assert (await evening.http.post(url, json=get, headers=v1)).status_code == 401
    # The card and /health stay public.
    card = await evening.http.get(f"{evening.urls['health']}/.well-known/agent-card.json")
    assert card.status_code == 200
    # Our own client turns the 401 into UNAUTHORIZED.
    diet = evening.partners["diet"]
    answer = await diet.a2a.send("health", evening.urls["health"], "nope", query([], "diet"))
    assert answer["reason_code"] == "UNAUTHORIZED"


async def test_identity_must_match_the_token(evening: Stack) -> None:
    token = evening.token("workout")
    state, data = task_result(
        await evening.a2a("health", token, send_params(query(["body_state"], "diet")))
    )
    assert (state, data["reason_code"]) == ("TASK_STATE_REJECTED", "UNAUTHORIZED")
    forged = {
        "type": "context.update",
        "source": "diet",
        "subject": "user1",
        "sequence": 1,
        "expires_at": iso(datetime.now(UTC) + timedelta(hours=1)),
        "data": {"meal_balance": "balanced"},
    }
    state, data = task_result(await evening.a2a("health", token, send_params(forged)))
    assert data["reason_code"] == "UNAUTHORIZED"
    assert evening.partners["health"].store.get("diet.meal_balance") is None


async def test_the_hub_key_carries_only_user_decision(evening: Stack) -> None:
    hub_key = evening.cloud.connections["health"].hub_key
    state, data = task_result(
        await evening.a2a("health", hub_key, send_params(query(["stress"], "@hub")))
    )
    assert (state, data["reason_code"]) == ("TASK_STATE_REJECTED", "UNAUTHORIZED")
    decision = {"type": "user.decision", "proposal_id": "p", "decision": "accept"}
    state, data = task_result(
        await evening.a2a("health", evening.token("diet"), send_params(decision))
    )
    assert data["reason_code"] == "UNAUTHORIZED"  # only the Hub decides, and only on a Task


async def test_fields_follow_the_grants_in_the_hub(evening: Stack) -> None:
    token = evening.token("diet")
    state, data = task_result(
        await evening.a2a("health", token, send_params(query(["glucose_trend", "stress"], "diet")))
    )
    assert state == "TASK_STATE_COMPLETED"
    assert (data["granted"], data["denied"]) == (["glucose_trend"], ["stress"])
    assert data["reason_code"] == "FIELD_NOT_ALLOWED" and list(data["values"]) == ["glucose_trend"]
    # Raw JSON-RPC readers see protobuf doubles (only our client restores ints).
    assert float(data["sequence"]).is_integer() and data["expires_at"].endswith("Z")
    # The person revokes the grant in the Hub: the next answer has nothing.
    evening.cloud.connections["diet"].permissions.remove("context:health.glucose_trend")
    evening.partners["health"].hub._acl_at = 0  # skip the 5 s cache
    state, data = task_result(
        await evening.a2a("health", token, send_params(query(["glucose_trend"], "diet")))
    )
    assert (state, data["reason_code"], data["values"]) == (
        "TASK_STATE_REJECTED",
        "FIELD_NOT_ALLOWED",
        {},
    )


async def test_updates_carry_only_granted_changed_fields(evening: Stack) -> None:
    health, diet, workout = (evening.partners[a] for a in ("health", "diet", "workout"))
    await health.share({"glucose_trend": "falling", "stress": "high"}, f"{RUN}-2010/share")
    assert diet.store.get("health.glucose_trend") == "falling"
    assert workout.store.get("health.glucose_trend") is None  # not granted to workout
    await health.settle()
    sent = {
        e["to"]: e["fields"]
        for e in evening.cloud.events
        if e["agent"] == "health" and e["dir"] == "out"
    }
    assert sent == {"diet": ["glucose_trend"]}  # stress is nobody's grant; workout got nothing
    # Nothing changed: nothing is sent.
    before = len(evening.cloud.events)
    await health.share({"glucose_trend": "falling"}, f"{RUN}-2010/share")
    await health.settle()
    assert len(evening.cloud.events) == before


async def test_stale_updates_are_refused(evening: Stack) -> None:
    token = evening.token("diet")
    soon = iso(datetime.now(UTC) + timedelta(hours=1))
    update = {
        "type": "context.update",
        "source": "diet",
        "subject": "user1",
        "sequence": 10**13,
        "expires_at": soon,
        "data": {"meal_balance": "balanced"},
    }
    state, data = task_result(await evening.a2a("health", token, send_params(update)))
    assert (state, data["reason_code"]) == ("TASK_STATE_COMPLETED", "OK")
    for stale in (
        {**update, "data": {"meal_balance": "carb_heavy"}},  # same sequence
        {**update, "sequence": 10**13 + 1, "expires_at": iso(datetime.now(UTC))},  # expired
    ):
        state, data = task_result(await evening.a2a("health", token, send_params(stale)))
        assert (state, data["reason_code"]) == ("TASK_STATE_REJECTED", "STALE")
    assert evening.partners["health"].store.get("diet.meal_balance") == "balanced"


async def test_a2a_version_header_is_required(evening: Stack) -> None:
    res = await evening.http.post(
        f"{evening.urls['diet']}/a2a/v1",
        json=rpc("SendMessage", send_params(query(["meal_balance"], "health"))),
        headers={"Authorization": f"Bearer {evening.token('health')}"},
    )
    assert res.json()["error"]["code"] == -32009  # treated as v0.3: not supported


async def test_partners_own_no_device(evening: Stack) -> None:
    control = {
        "type": "device.control",
        "request_id": f"{RUN}-1930/x",
        "requester": "diet",
        "target": "workout",
        "action": {"device": "input_boolean.living_tv", "command": "TURN_ON"},
    }
    state, data = task_result(
        await evening.a2a("workout", evening.token("diet"), send_params(control))
    )
    assert (state, data["reason_code"]) == ("TASK_STATE_REJECTED", "NOT_OWNER")
    unknown = {"type": "home.dance"}
    state, data = task_result(
        await evening.a2a("workout", evening.token("diet"), send_params(unknown))
    )
    assert data["reason_code"] == "BAD_REQUEST"


async def test_unknown_or_unreachable_peers(evening: Stack) -> None:
    workout = evening.partners["workout"]
    assert (await workout.send("kitchen", query([], "workout")))["reason_code"] == "UNKNOWN_PEER"
    answer = await workout.a2a.send(
        "root", "http://127.0.0.1:9", workout.hub.token, {"type": "device.control"}
    )
    assert answer == {"accepted": False, "reason_code": "PEER_UNREACHABLE", "message": "no answer"}
    await workout.settle()
    assert evening.cloud.events[-1]["dir"] == "out-error"


async def test_tasks_belong_to_their_caller(evening: Stack) -> None:
    body = await evening.a2a(
        "health", evening.token("diet"), send_params(query(["glucose_trend"], "diet"))
    )
    task_id = body["result"]["task"]["id"]
    own = await evening.a2a("health", evening.token("diet"), {"id": task_id}, method="GetTask")
    assert own["result"]["id"] == task_id
    other = await evening.a2a("health", evening.token("workout"), {"id": task_id}, method="GetTask")
    assert other["error"]["code"] == -32001  # TaskNotFound: not this caller's Task


async def test_the_client_sends_the_version_and_a_per_call_bearer(evening: Stack) -> None:
    """A2A-Version is a client default; the token goes per call, so a new handoff applies."""
    workout = evening.partners["workout"]
    assert workout.a2a_http.headers["A2A-Version"] == "1.0"
    assert "authorization" not in workout.a2a_http.headers
