"""The cloud edge: what may be reached from the internet.

On AWS, CloudFront forwards public requests to the services and adds the header `X-Swe-Edge: 1`
to each (infra/aws). A request carrying that header reaches only the routes listed here for its
service; anything else answers 404 as if it did not exist (the admin and agent-registration
routes, /audit, /docs, device commands ...). Requests inside the cloud network (between services,
from the agents) carry no such header and are not limited here; the services' own Bearer checks
still apply to everything.

The lists follow the screens' proxy allowlist (web/packages/core/src/proxy.ts) plus what agents and
the home call from outside: keep them in step when a screen or an agent needs a new route.

Every answer to the edge says `Cache-Control: no-store` (unless the route set its own): they are a
person's own and change from one second to the next. Without it CloudFront keeps even a 404 for
10 seconds, so a screen that asked a moment too early (a chat turn not opened yet) kept seeing it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEADER = b"x-swe-edge"
NO_STORE = (b"cache-control", b"no-store")
ID = r"[a-z0-9][a-z0-9_-]{0,63}"
HEX = r"[a-f0-9]{1,64}"
FLOW = r"[A-Za-z0-9_.:-]{1,128}"

Rule = tuple[str, str]  # (method, path regex)

HUB: list[Rule] = [
    ("GET", "/health"),
    ("POST", "/auth/(signup|login|logout)"),
    ("POST", "/auth/kakao/(start|callback)"),  # 카카오로 시작하기 (agenthub/kakao.py)
    ("GET", "/auth/me"),
    # the screens (proxy.ts `hub`)
    ("GET", f"/agents|/agents/{ID}|/agents/{ID}/activity|/spaces|/connections"),
    ("POST", f"/connections|/agents/discover|/agents/{ID}/(refresh|share|star|chat|run)"),
    ("POST", "/agents/root/route"),  # who will answer in LG Home Agent's chat (5.1)
    ("DELETE", f"/connections/{HEX}|/agents/{ID}"),
    # conversations and the evening scenario (docs/evening-scenario.md 5.1)
    ("GET", f"/inbox|/scenarios/{ID}"),
    ("GET", "/turns/[a-z0-9-]{8,64}"),  # who is talking now in the person's chat turn
    # agents attached to the home by their address (the home reads the card; the Hub passes it on)
    ("GET", "/home/custom-agents"),
    ("POST", "/home/custom-agents"),
    ("DELETE", "/home/custom-agents/custom-[a-z0-9-]{1,48}"),
    ("POST", f"/inbox|/inbox/{HEX}/(accept|decline)|/scenarios/{ID}/(next|play|reset)"),
    # connection settings and the Google account connection (docs/evening-scenario.md 7)
    ("PUT", f"/connections/{HEX}/settings"),
    ("POST", "/oauth/google/(start|callback)"),
    ("GET", "/oauth/google/setup"),  # whether the Google client is set (never its values)
    ("PUT", "/oauth/google/setup"),  # set it once from the screens (sealed by the Hub)
    ("GET", f"/connections/{HEX}/oauth/google/token"),
    # agents and the home's runtime
    ("POST", "/tokens/verify"),
    ("GET", f"/ownership|/runtime/peers|/runtime/acl/{ID}"),
]

STUDIO: list[Rule] = [
    ("GET", "/health"),
    ("GET", f"/drafts|/drafts/{HEX}|/drafts/{HEX}/files"),
    ("POST", f"/drafts|/drafts/{HEX}/(answer|approve)"),
]

COLLECTOR: list[Rule] = [
    ("GET", f"/health|/agents|/flows|/flows/{FLOW}"),
    ("POST", "/events"),
]

GATEWAY: list[Rule] = [
    ("GET", "/devices"),  # the screens read the devices; commands never come from outside
]


def _compile(rules: Iterable[Rule]) -> dict[str, re.Pattern[str]]:
    by_method: dict[str, list[str]] = {}
    for method, path in rules:
        by_method.setdefault(method, []).append(f"(?:{path})")
    return {m: re.compile("|".join(paths)) for m, paths in by_method.items()}


def from_edge(scope: Scope) -> bool:
    return any(key.lower() == HEADER for key, _ in scope.get("headers") or [])


class EdgeGuard:
    """ASGI middleware: requests from the edge reach only the allowed routes."""

    def __init__(self, app: ASGIApp, rules: Iterable[Rule]) -> None:
        self.app = app
        self.allowed = _compile(rules)

    def allows(self, method: str, path: str) -> bool:
        pattern = self.allowed.get(method)
        return pattern is not None and pattern.fullmatch(path) is not None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not from_edge(scope):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET") if scope["type"] == "http" else "WEBSOCKET"
        if self.allows(method, scope.get("path", "")):
            await self.app(scope, receive, no_store(send) if scope["type"] == "http" else send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"detail": "Not Found"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 404,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    NO_STORE,
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def no_store(send: Send) -> Send:
    """`send` that adds `Cache-Control: no-store` to the answer unless it has a Cache-Control."""

    async def send_no_store(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = list(message.get("headers") or [])
            if not any(key.lower() == NO_STORE[0] for key, _ in headers):
                message = {**message, "headers": [*headers, NO_STORE]}
        await send(message)

    return send_no_store


def guard_edge(app, rules: Iterable[Rule]) -> None:  # noqa: ANN001 (a Starlette/FastAPI app)
    """Limit the requests that come through the cloud edge to `rules` (outermost middleware)."""
    app.add_middleware(EdgeGuard, rules=list(rules))
