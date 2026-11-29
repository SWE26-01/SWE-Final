"""Proposals (spec/home-a2a.md §5): a Task the agent stores in INPUT_REQUIRED, continued by the
Hub's SendMessage(taskId, user.decision) with this agent's hub_key."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .conftest import RUN
from .support import Stack, send_params, task_result


async def plan(stack: Stack) -> dict:
    await stack.scene(RUN, "plan")
    [item] = stack.cloud.proposals("workout")
    return item


async def test_the_inbox_item_and_the_waiting_task(evening: Stack) -> None:
    item = await plan(evening)
    proposal = item["proposal"]
    assert set(item) == {"id", "from", "text", "run", "clock", "request_id", "proposal"}
    assert (item["run"], item["clock"], item["request_id"]) == (RUN, "19:35", f"{RUN}-1935")
    assert 0 < len(item["text"]) <= 400
    assert set(proposal) == {"proposal_id", "title", "steps", "task_id", "context_id", "expires_at"}
    assert proposal["steps"][-1] == "하체 근력 운동은 내일 07:00에 30분으로 옮겨요"

    hub_key = evening.cloud.connections["workout"].hub_key
    task = (await evening.a2a("workout", hub_key, {"id": proposal["task_id"]}, "GetTask"))["result"]
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert task["contextId"] == proposal["context_id"]
    text, data = task["status"]["message"]["parts"]
    assert text["text"] == item["text"]
    assert data["data"]["type"] == "user.proposal"
    assert data["data"]["proposal_id"] == proposal["proposal_id"]
    assert data["data"]["request_id"] == f"{RUN}-1935"
    assert data["data"]["steps"] == proposal["steps"]


async def test_only_the_hub_sees_and_continues_the_task(evening: Stack) -> None:
    item = await plan(evening)
    proposal = item["proposal"]
    peer = evening.token("health")
    got = await evening.a2a("workout", peer, {"id": proposal["task_id"]}, "GetTask")
    assert got["error"]["code"] == -32001
    decision = {
        "type": "user.decision",
        "proposal_id": proposal["proposal_id"],
        "decision": "accept",
    }
    ids = {"task_id": proposal["task_id"], "context_id": proposal["context_id"]}
    sent = await evening.a2a("workout", peer, send_params(decision, **ids))
    assert sent["error"]["code"] == -32001  # a peer cannot even find it
    assert evening.root.requests == []


async def test_a_bad_decision_keeps_the_task_waiting(evening: Stack) -> None:
    item = await plan(evening)
    proposal = item["proposal"]
    hub_key = evening.cloud.connections["workout"].hub_key
    ids = {"task_id": proposal["task_id"], "context_id": proposal["context_id"]}
    wrong = {"type": "user.decision", "proposal_id": "someone-else", "decision": "accept"}
    state, data = task_result(await evening.a2a("workout", hub_key, send_params(wrong, **ids)))
    assert (state, data["reason_code"]) == ("TASK_STATE_INPUT_REQUIRED", "BAD_REQUEST")
    state, data = task_result(await evening.decide(item, "accept"))
    assert (state, data["reason_code"]) == ("TASK_STATE_COMPLETED", "OK")


async def test_decline_changes_nothing_and_ends_the_task(evening: Stack) -> None:
    item = await plan(evening)
    state, data = task_result(await evening.decide(item, "decline"))
    assert state == "TASK_STATE_COMPLETED"
    assert (data["accepted"], data["reason_code"]) == (False, "DECLINED")
    assert data["message"] == "알겠어요. 이번 제안은 하지 않을게요."
    assert evening.root.requests == []
    again = await evening.decide(item, "accept")
    assert again["error"]["code"] == -32004  # already decided: the Hub answers ALREADY_DECIDED
    # The walk never started, so the 20:10 stretch has nothing to switch.
    out = await evening.scene(RUN, "stretch")
    assert out["workout"]["ok"] and evening.root.requests == []


async def test_an_expired_proposal_is_canceled(evening: Stack) -> None:
    item = await plan(evening)
    workout = evening.partners["workout"]
    workout.proposals[item["proposal"]["proposal_id"]].expires_at = datetime.now(UTC) - timedelta(
        seconds=1
    )
    state, data = task_result(await evening.decide(item, "accept"))
    assert (state, data["accepted"], data["reason_code"]) == (
        "TASK_STATE_CANCELED",
        False,
        "EXPIRED",
    )
    assert evening.root.requests == []


async def test_a_reset_expires_the_open_proposals(evening: Stack) -> None:
    item = await plan(evening)
    await evening.reset("evbeef01")
    evening.root.requests.clear()
    state, data = task_result(await evening.decide(item, "accept"))
    assert (state, data["reason_code"]) == ("TASK_STATE_CANCELED", "EXPIRED")
    assert evening.root.requests == []


async def test_partial_results_are_reported(evening: Stack) -> None:
    item = await plan(evening)
    evening.cloud.connections["workout"].permissions.remove("request:input_select.living_music")
    state, data = task_result(await evening.decide(item, "accept"))
    assert state == "TASK_STATE_COMPLETED"
    assert (data["accepted"], data["reason_code"]) == (False, "PARTIAL")
    refused = [r for r in data["results"] if not r["accepted"]]
    assert refused == [
        {"device": "input_select.living_music", "accepted": False, "reason_code": "UNAUTHORIZED"}
    ]
    assert "일부" in data["message"]


async def test_after_disconnect_the_hub_key_is_refused(evening: Stack) -> None:
    item = await plan(evening)
    hub_key = evening.cloud.connections["workout"].hub_key
    url = f"{evening.urls['workout']}/hub/connection"
    assert (
        await evening.http.delete(url, headers={"Authorization": "Bearer x"})
    ).status_code == 401
    res = await evening.http.delete(url, headers={"Authorization": f"Bearer {hub_key}"})
    assert res.json() == {"ok": True, "ready": False}
    assert (await evening.http.get(f"{evening.urls['workout']}/health")).json()["ready"] is False
    proposal = item["proposal"]
    decision = {
        "type": "user.decision",
        "proposal_id": proposal["proposal_id"],
        "decision": "accept",
    }
    res = await evening.http.post(
        f"{evening.urls['workout']}/a2a/v1",
        json={
            "jsonrpc": "2.0",
            "id": "1",
            "method": "SendMessage",
            "params": send_params(
                decision, task_id=proposal["task_id"], context_id=proposal["context_id"]
            ),
        },
        headers={"Authorization": f"Bearer {hub_key}", "A2A-Version": "1.0"},
    )
    assert res.status_code == 503  # no Hub token: it cannot check anyone, the key is gone
