"""Homelink bridge, the home side: `python -m homelink.bridge`.

Keeps one outbound WebSocket to the cloud relay (wss://<CLOUD_URL host>/homelink; nothing at home
is opened to the internet) and runs each request the relay forwards against the home's own
services, after checking homelink/rules.py again. It reconnects by itself, waiting 1 s, 2 s, 4 s
... up to 30 s (with jitter) between attempts; a newer bridge replaces an older one at the relay.

Environment:
  CLOUD_URL        the cloud's address (https://dxxxx.cloudfront.net); the bridge connects to
                   wss://<that host>/homelink
  HOMELINK_URL     a full ws:// or wss:// URL instead (tests, a relay without CloudFront)
  HOME_LINK_TOKEN  shared with the relay (at least 16 characters)
  HOMELINK_HOSTS   where each home port is reached: "port=host[:port],...", "*" for the rest
                   (default "*=127.0.0.1"; docker-compose.hybrid.yml: "*=agents,8100=gateway")
The root agent's port comes from config/agents.yaml (homeconfig.load_config()).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from homeconfig import ConfigError, load_config
from homelink import rules
from homelink.rules import (
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    HELLO_TIMEOUT,
    IDLE_TIMEOUT,
    MAX_BODY,
    MAX_FRAME,
    MAX_INFLIGHT,
    MIN_TOKEN,
    PING_INTERVAL,
    REQUEST_HEADERS,
    RESPONSE_HEADERS,
    VERSION,
    HomePorts,
)

log = logging.getLogger("homelink.bridge")
Send = Callable[[str], Awaitable[None]]
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}")  # a DNS name or an IPv4 address


@dataclass(frozen=True)
class Targets:
    """Where the bridge reaches each home port: `hosts` per port, `default` host for the rest
    (same port number)."""

    default: str = "127.0.0.1"
    hosts: Mapping[int, tuple[str, int]] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> Targets:
        """ "*=agents,8100=gateway,19040=127.0.0.1:29040" -> Targets. Raises ValueError."""
        default, hosts = "127.0.0.1", {}
        for item in (x.strip() for x in text.split(",")):
            if not item:
                continue
            key, sep, value = item.partition("=")
            host, _, port = value.partition(":")
            if not sep or not _HOST.fullmatch(host) or (port and not port.isdigit()):
                raise ValueError(f"HOMELINK_HOSTS: expected port=host[:port], got {item!r}")
            if key == "*":
                if port:
                    raise ValueError("HOMELINK_HOSTS: '*' takes a host only (same port number)")
                default = host
            elif key.isdigit():
                hosts[int(key)] = (host, int(port) if port else int(key))
            else:
                raise ValueError(f"HOMELINK_HOSTS: {key!r} is not a port")
        return cls(default, hosts)

    def base(self, port: int) -> str:
        host, real = self.hosts.get(port, (self.default, port))
        return f"http://{host}:{real}"


def link_url(cloud_url: str) -> str:
    """https://dxxxx.cloudfront.net -> wss://dxxxx.cloudfront.net/homelink"""
    parts = urlsplit(cloud_url.strip())
    scheme = {"https": "wss", "http": "ws", "wss": "wss", "ws": "ws"}.get(parts.scheme)
    if scheme is None or not parts.netloc:
        raise ValueError("CLOUD_URL must look like https://dxxxx.cloudfront.net")
    path = parts.path.rstrip("/")
    if not path.endswith("/homelink"):
        path += "/homelink"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def backoff(attempt: int, start: float = 1.0, cap: float = 30.0) -> float:
    """Seconds before reconnect attempt `attempt` (1, 2, ...): doubling from `start` up to `cap`,
    less up to 20 % jitter."""
    base = min(cap, start * 2 ** min(max(attempt - 1, 0), 16))
    return base * random.uniform(0.8, 1.0)


class Bridge:
    def __init__(
        self,
        url: str,
        token: str,
        ports: HomePorts,
        targets: Targets,
        *,
        max_inflight: int = MAX_INFLIGHT,
        timeout_cap: float | None = None,
        ping_interval: float = PING_INTERVAL,
        idle_timeout: float = IDLE_TIMEOUT,
        backoff_start: float = 1.0,
        backoff_cap: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url
        self._token = token
        self._ports = ports
        self._targets = targets
        self._max_inflight = max_inflight
        self._cap = timeout_cap
        self._ping_interval = ping_interval
        self._idle_timeout = idle_timeout
        self._backoff = (backoff_start, backoff_cap)
        # No proxy from the environment, no redirects: the home's services answer directly.
        self._http = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(None, connect=5.0),
            follow_redirects=False,
            trust_env=False,
        )
        self.online = asyncio.Event()  # set while the relay has accepted this bridge
        self.sessions = 0  # accepted connections so far

    async def run(self) -> None:
        """Connect, serve, reconnect: forever."""
        attempt = 0
        try:
            while True:
                accepted = await self._session()
                attempt = 1 if accepted else attempt + 1
                delay = backoff(attempt, *self._backoff)
                log.info("reconnecting in %.1fs", delay)
                await asyncio.sleep(delay)
        finally:
            await self._http.aclose()

    async def _session(self) -> bool:
        """One connection. True if the relay accepted the hello."""
        accepted = False
        try:
            async with connect(
                self._url,
                max_size=MAX_FRAME,
                compression=None,  # no compression next to secrets
                open_timeout=15,
                close_timeout=5,
                ping_interval=None,  # the protocol's own ping frames keep the link alive
                user_agent_header=f"homelink-bridge/{VERSION}",
            ) as ws:
                hello = {"t": "hello", "token": self._token, "v": VERSION}
                await ws.send(rules.dumps(hello))
                welcome = await asyncio.wait_for(ws.recv(), HELLO_TIMEOUT)
                frame = json.loads(welcome) if isinstance(welcome, str) else None
                if not isinstance(frame, dict) or frame.get("t") != "welcome":
                    log.warning("the relay did not welcome this bridge")
                    return False
                accepted = True
                self.sessions += 1
                self.online.set()
                log.info("connected to the cloud relay")
                await self._serve(ws)
        except ConnectionClosed as e:
            code = e.rcvd.code if e.rcvd is not None else None
            if code == CLOSE_UNAUTHORIZED:
                log.error("the relay refused HOME_LINK_TOKEN (4401): check it on both sides")
            elif code == CLOSE_REPLACED:
                log.warning("another bridge took over this home's link (4409)")
            else:
                log.warning("link closed (%s)", code)
        except TimeoutError:
            log.warning("link timed out")
        except (OSError, InvalidHandshake, InvalidURI, ValueError) as e:
            log.warning("cannot reach the relay: %s", e.__class__.__name__)
        finally:
            self.online.clear()
        return accepted

    async def _serve(self, ws: ClientConnection) -> None:
        lock = asyncio.Lock()
        tasks: set[asyncio.Task[None]] = set()

        async def send(text: str) -> None:
            async with lock:
                await ws.send(text)

        pinger = asyncio.create_task(self._ping(send))
        try:
            while True:
                message = await asyncio.wait_for(ws.recv(), self._idle_timeout)
                try:
                    frame = json.loads(message) if isinstance(message, str) else None
                except ValueError:
                    frame = None
                if not isinstance(frame, dict):
                    continue
                kind = frame.get("t")
                if kind == "req":
                    if len(tasks) >= self._max_inflight:
                        status, headers, body = rules.problem(503, "HOME_BUSY")
                        await send(_res(frame.get("id"), status, headers, body))
                        continue
                    task = asyncio.create_task(self._answer(frame, send))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                elif kind == "ping":
                    await send('{"t":"pong"}')
                # pong and anything else: hearing from the relay is all that matters
        finally:
            pinger.cancel()
            for task in tasks:
                task.cancel()

    async def _ping(self, send: Send) -> None:
        try:
            while True:
                await asyncio.sleep(self._ping_interval)
                await send('{"t":"ping"}')
        except ConnectionClosed:
            pass

    async def _answer(self, frame: dict[str, Any], send: Send) -> None:
        try:
            text = await self.handle(frame)
        except Exception as e:  # a bug must not leave the relay waiting for its timeout
            log.error("request failed: %s", e.__class__.__name__)
            text = _res(frame.get("id"), *rules.problem(502, "BRIDGE_ERROR"))
        try:
            await send(text)
        except ConnectionClosed:
            pass  # the relay answers 503 HOME_OFFLINE for it

    async def handle(self, frame: dict[str, Any]) -> str:
        """The res frame for one req frame."""
        started = time.monotonic()
        port, method, query = frame.get("port"), frame.get("method"), frame.get("q") or ""
        rule = rules.allowed(self._ports, port, method, frame.get("path"), query)
        headers, body = frame.get("h"), rules.unpack_body(frame)
        if rule is None:
            answer = rules.problem(404, "NOT_ALLOWED")
        elif not isinstance(headers, dict) or body is None or len(body) > MAX_BODY:
            answer = rules.problem(400, "BAD_FRAME")
        elif not rules.body_allowed(rule, self._ports, body):
            answer = rules.problem(404, "NOT_ALLOWED")
        else:
            answer = await self._call(
                rule, cast(int, port), query, headers, body, frame.get("timeout")
            )
        rules.log_request("bridge", port, method, rule, answer[0], started)
        return _res(frame.get("id"), *answer)

    async def _call(
        self,
        rule: rules.Rule,
        port: int,
        query: str,
        headers: dict[str, Any],
        body: bytes,
        timeout: object,
    ) -> tuple[int, dict[str, str], bytes]:
        limit = rule.timeout
        if (
            isinstance(timeout, int | float)
            and not isinstance(timeout, bool)
            and 0 < timeout < limit
        ):
            limit = float(timeout)
        if self._cap is not None:
            limit = min(limit, self._cap)
        url = self._targets.base(port) + rule.path + (f"?{query}" if query else "")
        try:
            async with asyncio.timeout(limit):
                request = self._http.build_request(
                    rule.method,
                    url,
                    headers=rules.pick_headers(headers, REQUEST_HEADERS),
                    content=body or None,
                )
                response = await self._http.send(request, stream=True)
                try:
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data += chunk
                        if len(data) > MAX_BODY:
                            return rules.problem(502, "HOME_RESPONSE_TOO_LARGE")
                finally:
                    await response.aclose()
                return (
                    response.status_code,
                    rules.pick_headers(response.headers.items(), RESPONSE_HEADERS),
                    bytes(data),
                )
        except (TimeoutError, httpx.TimeoutException):
            return rules.problem(504, "HOME_TIMEOUT")
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            return rules.problem(502, "HOME_UNREACHABLE")


def _res(rid: object, status: int, headers: dict[str, str], body: bytes) -> str:
    frame = {"t": "res", "id": rid if isinstance(rid, str) else "", "status": status, "h": headers}
    text = rules.pack(frame, body)
    if text is None:  # cannot happen with MAX_BODY < MAX_FRAME, but never send an oversized frame
        status, headers, body = rules.problem(502, "HOME_RESPONSE_TOO_LARGE")
        text = rules.pack({**frame, "status": status, "h": headers}, body)
    assert text is not None
    return text


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    rules.quiet_libraries()
    env = os.environ
    token = env.get("HOME_LINK_TOKEN", "")
    if len(token) < MIN_TOKEN:
        sys.exit(f"homelink bridge: set HOME_LINK_TOKEN (at least {MIN_TOKEN} characters) in .env")
    try:
        url = env.get("HOMELINK_URL") or link_url(env.get("CLOUD_URL", ""))
        targets = Targets.parse(env.get("HOMELINK_HOSTS", "*=127.0.0.1"))
        ports = HomePorts.from_config(load_config())
    except (ConfigError, ValueError) as e:
        sys.exit(f"homelink bridge: {e}")
    log.info("linking this home to %s", urlsplit(url).netloc)
    asyncio.run(Bridge(url, token, ports, targets).run())


if __name__ == "__main__":
    main()
