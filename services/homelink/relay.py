"""Homelink relay, the cloud side: `python -m homelink.relay`.

Accepts the home's bridge at ws://<host>:HOMELINK_PORT/homelink (behind CloudFront and the ALB:
wss://<cloud>/homelink) and listens on the home's own ports, so a cloud service reaches the home by
changing only a host name:
  19040  the root agent (LG Home Agent): AGENTS_HOST=127.0.0.1 and HUB_AGENTS_HOST=127.0.0.1 in the
         core task, ROOT_URL=http://core.swe.internal:19040/plugins/a2a in the other tasks
  18700  the home runner's POST /chat with the root agent, for the Hub in the same task
  8100   the Device Gateway's GET /devices: the screens' GATEWAY_URL=<cloud>/gateway (CloudFront
         strips /gateway, the ALB sends it here)
Each request that homelink/rules.py allows goes over the bridge's WebSocket. Without a bridge it is
answered 503 HOME_OFFLINE, when the home is too slow 504 HOME_TIMEOUT, anything else 404.

  GET /homelink/status, GET /health (link port)   {"online": bool}; public, says nothing else

Environment:
  HOME_LINK_TOKEN        shared with the bridge (at least 16 characters; without it every bridge
                         is refused and the home stays offline)
  HOMELINK_PORT          the WebSocket port (default 9000)
  HOMELINK_BIND          address of the WebSocket, root agent and Gateway listeners (default
                         0.0.0.0: the ALB and the other tasks call those)
  HOMELINK_PRIVATE_BIND  address of the runner listener (default 127.0.0.1: only the Hub in the
                         same task calls it)
The root agent's port comes from config/agents.yaml (homeconfig.load_config()).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import itertools
import json
import logging
import os
import socket
import sys
import time
from collections.abc import Coroutine, Mapping
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from homeconfig import ConfigError, load_config
from homelink import rules
from homelink.rules import (
    CLOSE_IDLE,
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    GATEWAY_PORT,
    HELLO_TIMEOUT,
    IDLE_TIMEOUT,
    MAX_BODY,
    MAX_FRAME,
    MAX_INFLIGHT,
    MIN_TOKEN,
    REQUEST_HEADERS,
    RESPONSE_HEADERS,
    RUNNER_PORT,
    VERSION,
    HomePorts,
)

log = logging.getLogger("homelink.relay")
GRACE = 2.0  # the relay waits this much longer than the bridge, so the bridge's own 504 wins


class LinkDown(Exception):
    """The bridge went away before it answered."""


class _Link:
    """One authenticated bridge connection and the requests waiting on it."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.down = False
        self._send_lock = asyncio.Lock()

    async def send(self, text: str) -> None:
        async with self._send_lock:
            await self.ws.send_text(text)

    async def call(self, rid: str, text: str, timeout: float) -> dict[str, Any]:
        """Send a req frame and wait for its res frame. Raises LinkDown or TimeoutError."""
        if self.down:
            raise LinkDown
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        try:
            async with asyncio.timeout(timeout):
                try:
                    await self.send(text)
                except Exception as e:  # the socket closed under us
                    raise LinkDown from e
                return await future
        finally:
            self.pending.pop(rid, None)

    def resolve(self, frame: dict[str, Any]) -> None:
        rid = frame.get("id")
        future = self.pending.get(rid) if isinstance(rid, str) else None
        if future is not None and not future.done():
            future.set_result(frame)

    def fail(self) -> None:
        self.down = True
        for future in self.pending.values():
            if not future.done():
                future.set_exception(LinkDown())


class Relay:
    """ASGI app for every socket the relay listens on. `listeners` maps a local port to the home
    port it stands for (the same number in production); any other port serves the link."""

    def __init__(
        self,
        token: str,
        ports: HomePorts,
        listeners: Mapping[int, int],
        *,
        max_inflight: int = MAX_INFLIGHT,
        timeout_cap: float | None = None,
        grace: float = GRACE,
        hello_timeout: float = HELLO_TIMEOUT,
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        self._token = token.encode() if len(token) >= MIN_TOKEN else b""
        self._ports = ports
        self._listeners = dict(listeners)
        self._max_inflight = max_inflight
        self._cap = timeout_cap
        self._grace = grace
        self._hello_timeout = hello_timeout
        self._idle_timeout = idle_timeout
        self._link: _Link | None = None
        self._ids = itertools.count(1)
        self._background: set[asyncio.Task[Any]] = set()
        self._link_app = Starlette(
            routes=[
                WebSocketRoute("/homelink", self._accept),
                Route("/homelink/status", self._status),
                Route("/health", self._status),
            ]
        )

    @property
    def online(self) -> bool:
        return self._link is not None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        server = scope.get("server") or (None, None)
        home_port = self._listeners.get(server[1])
        if home_port is None:
            await self._link_app(scope, receive, send)
        elif scope["type"] == "http":
            await self._forward(scope, receive, send, home_port)
        elif scope["type"] == "websocket":  # nothing at home is reached by WebSocket
            await send({"type": "websocket.close", "code": 1008})

    # --- the link ---------------------------------------------------------------------------

    async def _status(self, request: Request) -> JSONResponse:
        return JSONResponse({"online": self.online})

    async def _accept(self, ws: WebSocket) -> None:
        await ws.accept()
        if not self._hello_ok(await _first_text(ws, self._hello_timeout)):
            log.warning("refused a bridge: bad or missing hello")
            await _close(ws, CLOSE_UNAUTHORIZED)
            return
        link = _Link(ws)
        old, self._link = self._link, link
        if old is not None:
            old.fail()
            self._spawn(_close(old.ws, CLOSE_REPLACED))
            log.info("a newer bridge replaced the connected one")
        log.info("home online")
        try:
            await link.send(rules.dumps({"t": "welcome", "v": VERSION}))
            await self._read(link)
        except Exception as e:  # the socket broke; the bridge reconnects
            log.info("bridge connection ended: %s", e.__class__.__name__)
        finally:
            link.fail()
            if self._link is link:
                self._link = None
                log.info("home offline")

    def _hello_ok(self, text: str | None) -> bool:
        try:
            hello = json.loads(text) if text is not None and len(text) <= 4096 else None
        except ValueError:
            return False
        if not isinstance(hello, dict) or hello.get("t") != "hello" or hello.get("v") != VERSION:
            return False
        token = hello.get("token")
        if not self._token or not isinstance(token, str):
            return False
        return hmac.compare_digest(token.encode(), self._token)

    async def _read(self, link: _Link) -> None:
        while True:
            try:
                message = await asyncio.wait_for(link.ws.receive(), self._idle_timeout)
            except TimeoutError:
                log.warning("no frame from the bridge for %.0fs: closing", self._idle_timeout)
                await _close(link.ws, CLOSE_IDLE)
                return
            if message["type"] == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:  # binary frames are not part of the protocol
                await _close(link.ws, 1003)
                return
            try:
                frame = json.loads(text)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get("t") == "res":
                link.resolve(frame)
            elif frame.get("t") == "ping":
                await link.send('{"t":"pong"}')

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # --- forwarding -------------------------------------------------------------------------

    async def _forward(
        self, scope: dict[str, Any], receive: Any, send: Any, home_port: int
    ) -> None:
        started = time.monotonic()
        request = Request(scope, receive)
        method, path = request.method, scope.get("path", "")
        raw = scope.get("raw_path") or path.encode()
        query = scope.get("query_string", b"").decode("latin-1")
        # Percent-encoded paths are refused: what was checked is exactly what the home gets.
        plain = raw == path.encode()
        rule = rules.allowed(self._ports, home_port, method, path, query) if plain else None
        status, headers, body = await self._exchange(rule, home_port, request, path, query)
        rules.log_request("relay", home_port, method, rule, status, started)
        await Response(body, status_code=status, headers=headers)(scope, receive, send)

    async def _exchange(
        self, rule: rules.Rule | None, home_port: int, request: Request, path: str, query: str
    ) -> tuple[int, dict[str, str], bytes]:
        if rule is None:
            return rules.problem(404, "NOT_ALLOWED")
        body = await _read_body(request, MAX_BODY)
        if body is None:
            return rules.problem(413, "TOO_LARGE")
        if not rules.body_allowed(rule, self._ports, body):
            return rules.problem(404, "NOT_ALLOWED")
        link = self._link
        if link is None:
            return rules.problem(503, "HOME_OFFLINE")
        if len(link.pending) >= self._max_inflight:
            return rules.problem(503, "HOME_BUSY")
        timeout = rule.timeout if self._cap is None else min(rule.timeout, self._cap)
        rid = format(next(self._ids), "x")
        frame = {
            "t": "req",
            "id": rid,
            "port": home_port,
            "method": rule.method,
            "path": path,
            "q": query,
            "h": rules.pick_headers(request.headers.items(), REQUEST_HEADERS),
            "timeout": timeout,
        }
        text = rules.pack(frame, body)
        if text is None:
            return rules.problem(413, "TOO_LARGE")
        try:
            answer = await link.call(rid, text, timeout + self._grace)
        except LinkDown:
            return rules.problem(503, "HOME_OFFLINE")
        except TimeoutError:
            return rules.problem(504, "HOME_TIMEOUT")
        status, headers, content = answer.get("status"), answer.get("h"), rules.unpack_body(answer)
        if (
            not isinstance(status, int)
            or isinstance(status, bool)
            or not 100 <= status <= 599
            or not isinstance(headers, dict)
            or content is None
        ):
            return rules.problem(502, "BAD_RESPONSE")
        return status, rules.pick_headers(headers, RESPONSE_HEADERS), content


async def _first_text(ws: WebSocket, timeout: float) -> str | None:
    try:
        message = await asyncio.wait_for(ws.receive(), timeout)
    except Exception:  # timeout, or the socket broke
        return None
    return message.get("text") if message.get("type") == "websocket.receive" else None


async def _close(ws: WebSocket, code: int) -> None:
    with contextlib.suppress(Exception):  # already closed
        await asyncio.wait_for(ws.close(code=code), 5)


async def _read_body(request: Request, limit: int) -> bytes | None:
    """The request body, or None when it is larger than `limit`."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def server(relay: Relay) -> uvicorn.Server:
    """A uvicorn server for `relay`; run it with `.serve(sockets=...)`."""
    config = uvicorn.Config(
        relay,
        lifespan="off",
        access_log=False,  # rules.log_request writes one line without paths or queries
        log_config=None,
        proxy_headers=False,
        server_header=False,
        ws_max_size=MAX_FRAME,
        ws_per_message_deflate=False,  # no compression next to secrets
    )
    return uvicorn.Server(config)


def listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(256)
    return sock


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    rules.quiet_libraries()
    env = os.environ
    token = env.get("HOME_LINK_TOKEN", "")
    if len(token) < MIN_TOKEN:
        log.error(
            "HOME_LINK_TOKEN missing or shorter than %d characters: no bridge gets in", MIN_TOKEN
        )
    try:
        ports = HomePorts.from_config(load_config())
    except ConfigError as e:
        sys.exit(f"homelink relay: {e}")
    public = env.get("HOMELINK_BIND", "0.0.0.0")
    private = env.get("HOMELINK_PRIVATE_BIND", "127.0.0.1")
    plan = [(public, ports.root), (public, GATEWAY_PORT), (private, RUNNER_PORT)]
    link_port = int(env.get("HOMELINK_PORT", "9000"))
    sockets = [listen(public, link_port)] + [listen(host, port) for host, port in plan]
    relay = Relay(token, ports, {port: port for _, port in plan})
    log.info(
        "link on %s:%d; home ports %s", public, link_port, ", ".join(f"{h}:{p}" for h, p in plan)
    )
    asyncio.run(server(relay).serve(sockets=sockets))


if __name__ == "__main__":
    main()
