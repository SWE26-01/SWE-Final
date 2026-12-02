"""The A2A wire log (wire.py): the JSON-RPC that went over the wire, with words, photos and records
masked, the DataPart's type, conclusion labels and device commands kept, no header."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from partners.wire import hooks, mask


def test_mask_keeps_the_envelope_and_hides_words_photos_and_records() -> None:
    body = {
        "jsonrpc": "2.0",
        "method": "SendMessage",
        "params": {
            "message": {
                "role": "ROLE_USER",
                "parts": [
                    {"text": "오늘 혈당 194였어"},
                    {"raw": "AAAA", "mediaType": "image/jpeg"},
                    {"data": {"type": "records.write", "record": {"glucose": 194}}},
                    {"data": {"type": "context.query", "fields": ["body_state"]}},
                ],
            }
        },
    }
    parts = mask(body)["params"]["message"]["parts"]
    assert parts[0] == {"text": "‹텍스트 11자›"}
    assert parts[1] == {"raw": "‹파일 3B›", "mediaType": "image/jpeg"}
    assert parts[2] == {"data": {"type": "records.write", "record": "‹기록 1건›"}}
    assert parts[3] == {"data": {"type": "context.query", "fields": ["body_state"]}}


async def test_the_a2a_client_writes_the_request_and_its_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="partners.wire")
    answer = {
        "jsonrpc": "2.0",
        "id": "1",
        "result": {
            "task": {
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [
                    {"parts": [{"data": {"accepted": True, "data": {"body_state": "caution"}}}]}
                ],
            }
        },
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answer))
    events = hooks("workout", "http://root.test/plugins/a2a", {9103: "health"})
    async with httpx.AsyncClient(transport=transport, event_hooks=events) as http:
        query = {"type": "context.query", "fields": ["body_state"], "request_id": "chat-1/advice"}
        sent = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "SendMessage",
            "params": {"message": {"parts": [{"data": query}]}},
        }
        await http.post(
            "http://health.test:9103/a2a/v1",
            json=sent,
            headers={"Authorization": "Bearer secret-token"},
        )
        await http.post("http://hub.test/inbox", json={"text": "never logged"})  # not A2A
    lines = [r.getMessage() for r in caplog.records if r.name == "partners.wire"]
    assert len(lines) == 2 and all(line.startswith("A2A-WIRE ") for line in lines)
    request, response = (json.loads(line.removeprefix("A2A-WIRE ")) for line in lines)
    assert (request["from"], request["to"], request["dir"]) == ("workout", "health", "request")
    assert request["body"]["params"]["message"]["parts"][0]["data"] == query
    assert (response["from"], response["to"], response["status"]) == ("health", "workout", 200)
    assert response["body"]["result"]["task"]["artifacts"][0]["parts"][0]["data"]["data"] == {
        "body_state": "caution"
    }
    assert not any("secret-token" in line or "never logged" in line for line in lines)
