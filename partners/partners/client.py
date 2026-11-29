"""Outgoing A2A v1.0: SendMessage with one DataPart, through the standard a2a-sdk client.

The client is built from a local card whose interface is `<base>/a2a/v1` (spec §1), not from the
peer's published card: the LG Home Agent's card names 127.0.0.1, which a cloud agent cannot reach.
The SDK sends `A2A-Version: 1.0`; every call carries this agent's own Hub token as Bearer.
Answers come back as plain dicts with ints restored. Failures become refusals with a reason code
(PEER_UNREACHABLE, UNAUTHORIZED, BAD_REQUEST), so a caller never has to catch.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx
from a2a.client import ClientCallContext, ClientConfig, ClientFactory
from a2a.client.client import Client
from a2a.client.errors import A2AClientError
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    Message,
    Role,
    SendMessageRequest,
    TaskState,
)
from a2a.utils.constants import PROTOCOL_VERSION_1_0, VERSION_HEADER
from a2a.utils.errors import A2AError

from .codec import data_part, first_data
from .context import result
from .hub import EventLog

log = logging.getLogger(__name__)


def _status_of(error: BaseException) -> int | None:
    cause = error.__cause__
    return cause.response.status_code if isinstance(cause, httpx.HTTPStatusError) else None


def event_fields(data: dict[str, Any]) -> list[str] | None:
    """Field NAMES a message is about (never their values)."""
    if isinstance(data.get("fields"), list):
        return [f for f in data["fields"] if isinstance(f, str)]
    if isinstance(data.get("data"), dict):
        return list(data["data"])
    return None


class A2AClient:
    def __init__(
        self, agent_id: str, http: httpx.AsyncClient, events: EventLog, timeout: float = 10.0
    ) -> None:
        self.agent_id = agent_id
        self.http = http
        self.events = events
        self.timeout = timeout
        self._clients: dict[str, Client] = {}
        http.headers.setdefault(VERSION_HEADER, PROTOCOL_VERSION_1_0)
        self._factory = ClientFactory(ClientConfig(streaming=False, httpx_client=http))

    def _client(self, base_url: str) -> Client:
        if base_url not in self._clients:
            card = AgentCard(
                name=base_url,
                supported_interfaces=[
                    AgentInterface(
                        url=f"{base_url}/a2a/v1",
                        protocol_binding="JSONRPC",
                        protocol_version=PROTOCOL_VERSION_1_0,
                    )
                ],
                capabilities=AgentCapabilities(streaming=False),
            )
            self._clients[base_url] = self._factory.create(card)
        return self._clients[base_url]

    async def send(
        self, peer: str, base_url: str | None, token: str | None, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Send `data` (one DataPart) to `peer`; returns the result DataPart of its Task."""
        kind, request_id = data.get("type"), data.get("request_id")
        fields = event_fields(data)
        self.events.emit(
            dir="out",
            to=peer,
            type=kind,
            request_id=request_id,
            action=data.get("action"),
            fields=fields,
        )
        if base_url is None:
            answer = result(False, "UNKNOWN_PEER", f"no address for {peer}")
        elif token is None:
            answer = result(False, "UNAUTHORIZED", "this agent has no Hub token yet")
        else:
            answer = await self._send(base_url, token, data)
        if answer.pop("_unreachable", False):
            self.events.emit(
                dir="out-error", to=peer, type=kind, request_id=request_id, fields=fields
            )
        else:
            self.events.emit(
                dir="out-result",
                to=peer,
                type=kind,
                request_id=request_id,
                accepted=answer.get("accepted"),
                reason_code=answer.get("reason_code"),
            )
        return answer

    async def _send(self, base_url: str, token: str, data: dict[str, Any]) -> dict[str, Any]:
        message = Message(
            message_id=str(uuid.uuid4()), role=Role.ROLE_USER, parts=[data_part(data)]
        )
        context = ClientCallContext(
            service_parameters={"Authorization": f"Bearer {token}"}, timeout=self.timeout
        )
        try:
            last = None
            async for event in self._client(base_url).send_message(
                SendMessageRequest(message=message), context=context
            ):
                last = event
        except A2AClientError as e:  # transport: HTTP status, network, timeout (before A2AError)
            status = _status_of(e)
            if status in (401, 403):
                return result(False, "UNAUTHORIZED", f"HTTP {status}")
            log.warning("peer unreachable: %s", e.__class__.__name__)
            return {**result(False, "PEER_UNREACHABLE", "no answer"), "_unreachable": True}
        except A2AError as e:  # a JSON-RPC error from the peer
            log.warning("peer answered a JSON-RPC error: %s", e.__class__.__name__)
            return result(False, "BAD_REQUEST", "the peer refused the request")
        if last is None or not last.HasField("task"):
            return result(False, "BAD_REQUEST", "the peer answered without a Task")
        task = last.task
        for artifact in task.artifacts:
            found = first_data(artifact.parts)
            if found is not None:
                return found
        state = TaskState.Name(task.status.state)
        ok = task.status.state == TaskState.TASK_STATE_COMPLETED
        return result(ok, "OK" if ok else "BAD_REQUEST", f"{state} without a result")

    def forget(self) -> None:
        # Not client.close(): that would close the shared httpx client, which the agent owns.
        self._clients.clear()
