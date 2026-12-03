"""HTTP side of a partner agent (docs/evening-scenario.md §5.3).

    GET  /.well-known/agent-card.json  public           the Agent Card
    POST /a2a/v1                       Bearer           A2A v1.0 JSON-RPC (a2a-sdk request handler)
    POST /hub/connection               token in body    the Hub hands over this agent's token
    DELETE /hub/connection             Bearer hub_key   the Hub takes it back
    POST /sim/reset, /sim/scene        Bearer SCENARIO_TOKEN
    GET  /health                       public           {ok, ready}

Authentication happens here, before the A2A request handler, so it also covers GetTask and
CancelTask, which never reach the executor. The caller's identity becomes the SDK's task owner:
a peer's Hub token (checked with the Hub's POST /tokens/verify) names the agent; this agent's
`hub_key` names the Hub, the only caller that sees proposal Tasks; LG Home Agent's pass for one
chat turn (checked with the Hub's POST /turns/verify) is `HOME_TURN`, which may only ask what the
person said (spec §6). Those messages and their answers go to the A2A wire log (wire.inbound).
"""

from __future__ import annotations

import hmac
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import TaskUpdater
from a2a.types.a2a_pb2 import Task, TaskState, TaskStatus
from starlette.applications import Starlette
from starlette.authentication import AuthCredentials, SimpleUser
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import wire
from .agent import RUN, Busy, Partner, make_partner
from .card import build_card
from .codec import audience_of, data_part, first_data, first_text, photos_of
from .config import CLOCK, Settings
from .hub import HubError
from .tasks import HOME_TURN, HUB_CALLER

log = logging.getLogger(__name__)

A2A_PATH = "/a2a/v1"
SCENES = re.compile(r"^[a-z_]{1,32}$")


def _bearer(headers: list[tuple[bytes, bytes]]) -> str | None:
    for key, value in headers:
        if key.lower() == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() != "bearer":
                return None
            return token.strip() or None
    return None


PASS_PREFIX = "turn."  # the Hub's pass for one chat turn (services/agenthub/turns.py)
BODY_MAX = 8 * 1024 * 1024  # bytes of a request the wire log reads first (three photos fit)


class BearerAuth:
    """Every A2A request needs a Bearer: a peer's Hub token, this agent's hub_key or LG Home
    Agent's pass for one chat turn."""

    def __init__(self, app: ASGIApp, partner: Partner) -> None:
        self.app = app
        self.partner = partner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != A2A_PATH:
            await self.app(scope, receive, send)
            return
        token = _bearer(scope["headers"])
        if token is None:
            await _deny(send, 401, "missing bearer token")
            return
        if token.startswith(PASS_PREFIX):
            try:
                turn = await self.partner.hub.verify_pass(token)
            except HubError as e:
                await _deny(send, 503, f"cannot check the pass now ({e})")
                return
            if turn is None:
                await _deny(send, 401, "unknown or expired pass")
                return
            scope["user"] = SimpleUser(HOME_TURN)
            scope["auth"] = AuthCredentials(["home"])
            await self._logged(scope, receive, send, turn)
            return
        if self.partner.hub.is_hub(token):
            caller = HUB_CALLER
        else:
            try:
                caller = await self.partner.hub.verify(token)
            except HubError as e:
                await _deny(send, 503, f"cannot check the token now ({e})")
                return
            if caller is None:
                await _deny(send, 401, "unknown or revoked token")
                return
        scope["user"] = SimpleUser(caller)
        scope["auth"] = AuthCredentials(["hub" if caller == HUB_CALLER else "agent"])
        await self.app(scope, receive, send)

    async def _logged(self, scope: Scope, receive: Receive, send: Send, turn: Any) -> None:
        """LG Home Agent's message as it came and the answer as it went, in the wire log."""
        chunks: list[bytes] = []
        size, more = 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > BODY_MAX:
                await _deny(send, 413, "request too large")
                return
            chunks.append(chunk)
            more = message.get("more_body", False)
        body = b"".join(chunks)
        url = self.partner.settings.public_url.rstrip("/") + A2A_PATH
        wire.inbound(self.partner.id, url, turn, body)
        sent = False

        async def replay() -> dict[str, Any]:
            nonlocal sent
            if sent:
                return await receive()  # the client going away, if it does
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        status, answer = 0, bytearray()

        async def capture(message: dict[str, Any]) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and len(answer) < BODY_MAX:
                answer.extend(message.get("body", b""))
            await send(message)

        await self.app(scope, replay, capture)
        wire.inbound(self.partner.id, url, turn, bytes(answer), status)


async def _deny(send: Send, status: int, detail: str) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
        }
    )
    await send({"type": "http.response.body", "body": json.dumps({"detail": detail}).encode()})


class PartnerExecutor(AgentExecutor):
    """One message in, one Task out. A DataPart request's result is artifacts[0].parts[0].data;
    the person's chat (TextPart from the Hub) gets the reply as parts[0].text, the result after."""

    RESULT = "a2a-result"  # one artifact id: a later answer on the same Task replaces it

    def __init__(self, partner: Partner) -> None:
        self.partner = partner

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        user = context.call_context.user if context.call_context else None
        caller = user.user_name if user is not None and user.is_authenticated else ""
        data = first_data(context.message.parts) if context.message else None
        text = first_text(context.message.parts) if context.message else None
        photos = photos_of(context.message.parts) if context.message else []
        audience = audience_of(context.message) if context.message else None
        stored = context.current_task
        if stored is None:
            task = _new_task(context)
            await event_queue.enqueue_event(task)
            updater = TaskUpdater(event_queue, task.id, task.context_id)
            answer, reply = await self.partner.handle(caller, data, text, photos, audience)
            if reply is not None:  # the person's chat: the reply text first, then the result
                parts = [new_text_part(reply), data_part(answer)]
                await updater.add_artifact(parts, self.RESULT, self.RESULT)
                await updater.complete(updater.new_agent_message([new_text_part(reply)]))
                return
            await updater.add_artifact([data_part(answer)], self.RESULT, self.RESULT)
            if answer.get("accepted"):
                await updater.complete()
            else:
                await updater.reject()
            return
        # A message on an existing Task: the Hub deciding a proposal (spec §5).
        updater = TaskUpdater(event_queue, stored.id, stored.context_id)
        answer, state = await self.partner.decide(caller, stored, data)
        await updater.add_artifact([data_part(answer)], self.RESULT, self.RESULT)
        if state is None:  # not a valid decision: the proposal keeps waiting
            parts = list(stored.status.message.parts)
            await updater.requires_input(updater.new_agent_message(parts))
        else:
            await updater.update_status(
                state, message=updater.new_agent_message([new_text_part(answer["message"])])
            )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def _new_task(context: RequestContext) -> Task:
    try:
        return new_task_from_user_message(context.message)
    except (ValueError, AttributeError):  # empty or odd message: still answer with a Task
        return Task(
            id=context.task_id,
            context_id=context.context_id,
            status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED),
        )


async def _json(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _error(status: int, error: str, detail: str = "") -> JSONResponse:
    return JSONResponse({"ok": False, "error": error, "detail": detail}, status_code=status)


def build_app(settings: Settings, partner: Partner | None = None) -> Starlette:
    # The SDK logs request bodies and whole Tasks (chat texts included) at DEBUG: never here.
    logging.getLogger("a2a").setLevel(logging.WARNING)
    partner = partner or make_partner(settings)
    card = build_card(settings)
    handler = DefaultRequestHandler(
        agent_executor=PartnerExecutor(partner), task_store=partner.task_store, agent_card=card
    )

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "ready": partner.ready, "agent": partner.id})

    async def connection(request: Request) -> JSONResponse:
        if request.method == "DELETE":
            token = _bearer(request.headers.raw)
            if token is None or not partner.hub.is_hub(token):
                return _error(401, "UNAUTHORIZED", "Bearer hub_key required")
            partner.disconnect()
            return JSONResponse({"ok": True, "ready": False})
        body = await _json(request)
        fields = [body.get(k) if body else None for k in ("agent_id", "token", "hub_key")]
        if not all(isinstance(v, str) and 0 < len(v) <= 512 for v in fields):
            return _error(422, "BAD_REQUEST", "agent_id, token and hub_key are required")
        agent_id, token, hub_key = fields
        try:
            await partner.connect(agent_id, token, hub_key)
        except PermissionError as e:
            return _error(403, "UNAUTHORIZED", str(e))
        except HubError as e:
            return _error(502, "HUB_UNREACHABLE", str(e))
        return JSONResponse({"ok": True, "agent": partner.id, "ready": True})

    def scenario_allowed(request: Request) -> JSONResponse | None:
        expected = settings.scenario_token
        if not expected:
            return _error(503, "SCENARIO_DISABLED", "SCENARIO_TOKEN is not set")
        token = _bearer(request.headers.raw) or ""
        if not hmac.compare_digest(token.encode(), expected.encode()):
            return _error(401, "UNAUTHORIZED", "Bearer SCENARIO_TOKEN required")
        if not partner.ready:
            return _error(409, "NOT_READY", "no Hub token yet: connect the agent in the Hub")
        return None

    async def sim_reset(request: Request) -> JSONResponse:
        if (denied := scenario_allowed(request)) is not None:
            return denied
        body = await _json(request) or {}
        run = body.get("run")
        if not isinstance(run, str) or not RUN.match(run):
            return _error(422, "BAD_REQUEST", "run: 1-32 lowercase letters or digits")
        try:
            return JSONResponse(await partner.reset(run))
        except Busy:
            return _error(409, "BUSY", "a scene is running")

    async def sim_scene(request: Request) -> JSONResponse:
        if (denied := scenario_allowed(request)) is not None:
            return denied
        body = await _json(request) or {}
        run, scene, clock = body.get("run"), body.get("scene"), body.get("clock")
        if not isinstance(run, str) or not RUN.match(run):
            return _error(422, "BAD_REQUEST", "run: 1-32 lowercase letters or digits")
        if not isinstance(scene, str) or not SCENES.match(scene) or scene not in partner.scenes:
            return _error(404, "UNKNOWN_SCENE", f"scenes: {', '.join(partner.scenes)}")
        if clock is not None and not (isinstance(clock, str) and CLOCK.match(clock)):
            return _error(422, "BAD_REQUEST", "clock: HH:MM")
        try:
            return JSONResponse(await partner.scene(run, scene, clock))
        except Busy:
            return _error(409, "BUSY", "a scene is running")

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        log.info("%s listening; card at %s", partner.id, settings.public_url)
        yield
        await handler.aclose()
        await partner.close()

    app = Starlette(
        routes=[
            *create_agent_card_routes(card),
            *create_jsonrpc_routes(handler, rpc_url=A2A_PATH),
            Route("/health", health, methods=["GET"]),
            Route("/hub/connection", connection, methods=["POST", "DELETE"]),
            Route("/sim/reset", sim_reset, methods=["POST"]),
            Route("/sim/scene", sim_scene, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    app.add_middleware(BearerAuth, partner=partner)
    app.state.partner = partner
    app.state.handler = handler
    return app
