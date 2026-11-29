"""Homelink: the allowlist, and real round trips relay <-> bridge <-> a fake home on ephemeral
ports (no Docker, no internet)."""

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from support import ENV
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from homeconfig import load_config
from homelink import rules
from homelink.bridge import Bridge, Targets, backoff, link_url
from homelink.relay import Relay, listen, server
from homelink.rules import CARD, MAX_BODY, MAX_FRAME, HomePorts

TOKEN = "t-homelink-0123456789abcdef"
PORTS = HomePorts()
HELLO = json.dumps({"t": "hello", "token": TOKEN, "v": 1})
A2A = "/plugins/a2a/a2a/v1"
ROOT_CHAT = {"id": "root", "port": 19040, "session": "hub-u1", "message": "거실 불 켜줘"}


# --- rules ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("port", "method", "path", "query", "timeout"),
    [
        (19040, "POST", A2A, "", 30),
        (19040, "GET", CARD, "", 10),
        (18700, "POST", "/chat", "", 185),
        (8100, "GET", "/devices", "", 10),
        (8100, "GET", "/devices", "space=bedroom&x=1", 10),
    ],
)
def test_rules_allow(port, method, path, query, timeout):
    rule = rules.allowed(PORTS, port, method, path, query)
    assert rule is not None and rule.timeout == timeout


@pytest.mark.parametrize(
    ("port", "method", "path", "query"),
    [
        (19040, "GET", A2A, ""),  # wrong method
        (19040, "POST", "/v1/chat/completions", ""),  # the agent's own chat API stays home
        (19040, "POST", "/plugins/a2a/a2a/v1/", ""),
        (19040, "GET", "/plugins/a2a/../a2a/v1", ""),
        (19040, "GET", "/plugins/a2a/.well-known/agent.json", ""),
        (19400, "GET", CARD, ""),  # Studio agents run in the cloud now
        (18700, "GET", "/launch", ""),  # the home runner starts nothing for the cloud
        (18700, "POST", "/launch", ""),
        (18700, "DELETE", "/launch/lamp", ""),
        (18700, "POST", "/run/lamp", ""),
        (18700, "GET", "/health", ""),
        (18700, "GET", "/agents/lamp/.well-known/agent-card.json", ""),
        (18700, "post", "/chat", ""),
        (8100, "POST", "/api/services/input_boolean/turn_on", ""),
        (8100, "GET", "/api/states/input_boolean.living_light", ""),
        (8100, "GET", "/ws", ""),
        (8100, "GET", "/devices", "token=<x>"),  # odd characters in the query
        (8100, "GET", "/devices", "a" * 600),
        (8200, "GET", "/health", ""),  # the Collector is not at home
        (True, "GET", "/devices", ""),
        ("8100", "GET", "/devices", ""),
        (8100, None, "/devices", ""),
        (8100, "GET", None, ""),
        (8100, "GET", "/devices", None),
    ],
)
def test_rules_refuse(port, method, path, query):
    assert rules.allowed(PORTS, port, method, path, query) is None


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        (ROOT_CHAT, True),
        ({"id": "root", "message": "hi"}, True),
        ({"id": "lamp-routine", "port": 19400, "message": "hi"}, False),  # only the root agent
        ({"id": "root", "port": 19400, "message": "hi"}, False),
        ({"message": "hi"}, False),
        (["root"], False),
        ("not json", False),
    ],
)
def test_rules_chat_is_for_the_root_agent_only(body, ok):
    rule = rules.allowed(PORTS, 18700, "POST", "/chat")
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    assert rules.body_allowed(rule, PORTS, raw) is ok


def test_rules_root_port_from_config():
    assert HomePorts.from_config(load_config(env=ENV)).root == 19040
    assert HomePorts(root=29040).role(29040) == "root"


def test_rules_pick_only_allowed_headers():
    headers = {
        "Authorization": "Bearer x",
        "Content-Type": "application/json",
        "Accept": "*/*",
        "A2A-Version": "1.0",
        "Cookie": "s=1",
        "X-Forwarded-For": "1.2.3.4",
        "X-Origin-Verify": "secret",
        "Host": "evil",
    }
    assert rules.pick_headers(headers, rules.REQUEST_HEADERS) == {
        "authorization": "Bearer x",
        "content-type": "application/json",
        "accept": "*/*",
        "a2a-version": "1.0",
    }
    assert rules.pick_headers({"authorization": "a\r\nb"}, rules.REQUEST_HEADERS) == {}


def test_rules_bodies_round_trip_and_size_limit():
    text = rules.pack({"t": "res"}, "안녕".encode())
    assert json.loads(text)["body"] == "안녕"
    binary = rules.pack({"t": "res"}, bytes(range(256)))
    assert "b64" in json.loads(binary)
    assert rules.unpack_body(json.loads(binary)) == bytes(range(256))
    assert rules.unpack_body({"b64": "not base64!"}) is None
    assert rules.unpack_body({"body": "x", "b64": "eA=="}) is None
    assert rules.pack({"t": "res"}, b"\x00" * MAX_FRAME) is None


def test_bridge_settings():
    assert link_url("https://d1.cloudfront.net") == "wss://d1.cloudfront.net/homelink"
    assert link_url("https://d1.cloudfront.net/") == "wss://d1.cloudfront.net/homelink"
    assert link_url("http://127.0.0.1:9000") == "ws://127.0.0.1:9000/homelink"
    with pytest.raises(ValueError):
        link_url("")
    targets = Targets.parse("*=agents, 8100=gateway, 19040=127.0.0.1:29040")
    assert targets.base(18700) == "http://agents:18700"
    assert targets.base(8100) == "http://gateway:8100"
    assert targets.base(19040) == "http://127.0.0.1:29040"
    assert Targets.parse("").base(8100) == "http://127.0.0.1:8100"
    for bad in ("8100", "*=127.0.0.1:1", "x=agents", "8100=gate/way", "8100=gateway:x", "8100="):
        with pytest.raises(ValueError):
            Targets.parse(bad)
    assert 0.8 <= backoff(1) <= 1.0
    assert 1.6 <= backoff(2) <= 2.0
    assert all(24.0 <= backoff(n) <= 30.0 for n in (6, 10, 1000))


async def test_bridge_checks_the_rules_itself():
    calls = []

    def home(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    bridge = Bridge("ws://x/homelink", TOKEN, PORTS, Targets(), transport=httpx.MockTransport(home))
    base = {"t": "req", "id": "1", "q": "", "h": {}, "body": ""}

    async def status(**frame) -> int:
        return json.loads(await bridge.handle({**base, **frame}))["status"]

    for port, method, path in [
        (8100, "POST", "/api/services/input_boolean/turn_on"),  # a device command
        (8100, "DELETE", "/devices"),
        (22, "GET", "/"),
        (18700, "POST", "/launch"),
        (18700, "POST", "/v1/chat/completions"),
    ]:
        assert await status(port=port, method=method, path=path) == 404
    chat = {"port": 18700, "method": "POST", "path": "/chat"}
    assert await status(**chat, body=json.dumps({"id": "other", "message": "x"})) == 404
    assert await status(port=8100, method="GET", path="/devices", h=[]) == 400
    assert calls == []

    assert await status(**chat, body=json.dumps(ROOT_CHAT)) == 200
    headers = {"cookie": "x", "authorization": "Bearer d"}
    assert await status(port=8100, method="GET", path="/devices", h=headers) == 200
    assert len(calls) == 2
    assert str(calls[0].url) == "http://127.0.0.1:18700/chat"
    assert calls[1].headers.get("authorization") == "Bearer d" and "cookie" not in calls[1].headers
    assert str(calls[1].url) == "http://127.0.0.1:8100/devices"


async def test_bridge_answers_even_when_the_home_or_itself_fails():
    closed = Targets(hosts={8100: ("127.0.0.1", 1)})  # nothing listens on port 1
    bridge = Bridge("ws://x/homelink", TOKEN, PORTS, closed)
    frame = {"t": "req", "id": "9", "port": 8100, "method": "GET", "path": "/devices", "h": {}}
    res = json.loads(await bridge.handle(frame))
    assert (res["id"], res["status"]) == ("9", 502)
    assert json.loads(res["body"])["detail"]["reason_code"] == "HOME_UNREACHABLE"

    async def broken(frame):
        raise RuntimeError("bug")

    sent = []

    async def send(text):
        sent.append(json.loads(text))

    bridge.handle = broken
    await bridge._answer(frame, send)
    assert (sent[0]["id"], sent[0]["status"]) == ("9", 502)


# --- a running relay, bridge and fake home ----------------------------------------------------


class FakeHome:
    """The home's root agent, runner and Gateway on one app; records what reached it."""

    def __init__(self) -> None:
        self.seen: list[dict] = []
        self.delay = 0.0
        self.big = False
        self.app = Starlette(
            routes=[
                Route(A2A, self.a2a, methods=["POST"]),
                Route(CARD, self.card),
                Route("/chat", self.chat, methods=["POST"]),
                Route("/devices", self.devices),
            ]
        )

    async def _record(self, request: Request) -> bytes:
        body = await request.body()
        self.seen.append(
            {
                "port": request.scope["server"][1],
                "method": request.method,
                "path": request.url.path,
                "query": request.url.query,
                "headers": dict(request.headers),
                "body": body,
            }
        )
        return body

    async def a2a(self, request: Request) -> Response:
        body = json.loads(await self._record(request))
        return JSONResponse(
            {"jsonrpc": "2.0", "id": body.get("id"), "result": {"echo": body.get("params")}},
            headers={"a2a-version": "1.0", "set-cookie": "leak=1", "x-internal": "1"},
        )

    async def card(self, request: Request) -> Response:
        await self._record(request)
        return JSONResponse({"name": "LG Home Agent"})

    async def chat(self, request: Request) -> Response:
        await self._record(request)
        await asyncio.sleep(self.delay)
        return JSONResponse({"reply": "거실 불을 켰어요"})

    async def devices(self, request: Request) -> Response:
        await self._record(request)
        if self.big:  # too large to cross
            return Response(b"x" * (MAX_BODY + 1), media_type="text/plain")
        return Response(bytes(range(256)), media_type="application/octet-stream")


def port_of(sock) -> int:
    return sock.getsockname()[1]


@contextlib.asynccontextmanager
async def serving(srv: uvicorn.Server, sockets):
    task = asyncio.create_task(srv.serve(sockets=sockets))
    while not srv.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    try:
        yield srv
    finally:
        srv.should_exit = True
        await task


@dataclass
class Stack:
    home: FakeHome
    relay: Relay
    bridge: Bridge
    link: str  # ws://.../homelink
    url: dict[int, str]  # home port -> the relay's listener for it
    http: httpx.AsyncClient


@contextlib.asynccontextmanager
async def stack(
    *, with_bridge: bool = True, relay_kw: dict | None = None, bridge_kw: dict | None = None
):
    home = FakeHome()
    home_socks = {p: listen("127.0.0.1", 0) for p in (19040, 18700, 8100)}
    relay_socks = {p: listen("127.0.0.1", 0) for p in (19040, 18700, 8100)}
    link_sock = listen("127.0.0.1", 0)
    relay = Relay(
        TOKEN,
        PORTS,
        {port_of(s): p for p, s in relay_socks.items()},
        **{"hello_timeout": 0.5, "grace": 0.3, **(relay_kw or {})},
    )
    home_server = uvicorn.Server(
        uvicorn.Config(home.app, lifespan="off", log_config=None, access_log=False)
    )
    link = f"ws://127.0.0.1:{port_of(link_sock)}/homelink"
    targets = Targets(hosts={p: ("127.0.0.1", port_of(s)) for p, s in home_socks.items()})
    bridge = Bridge(
        link, TOKEN, PORTS, targets, backoff_start=0.05, backoff_cap=0.2, **(bridge_kw or {})
    )
    urls = {p: f"http://127.0.0.1:{port_of(s)}" for p, s in relay_socks.items()}
    async with (
        serving(home_server, list(home_socks.values())),
        serving(server(relay), [link_sock, *relay_socks.values()]),
        httpx.AsyncClient(trust_env=False, timeout=10) as http,
    ):
        task = asyncio.create_task(bridge.run()) if with_bridge else None
        try:
            if task is not None:
                await asyncio.wait_for(bridge.online.wait(), 5)
            yield Stack(home, relay, bridge, link, urls, http)
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


def reason(response: httpx.Response) -> str:
    return response.json()["detail"]["reason_code"]


async def raw_request(base: str, method: str, raw_path: str) -> tuple[int, dict]:
    """Send `raw_path` exactly as written (httpx would normalize dot segments away)."""
    host, port = base.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(f"{method} {raw_path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
    data = await reader.read()
    writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


async def test_round_trip_through_the_link():
    async with stack() as s:
        assert s.relay.online
        r = await s.http.post(
            s.url[19040] + A2A,
            json={"jsonrpc": "2.0", "id": 7, "method": "SendMessage", "params": {"x": "안녕"}},
            headers={
                "Authorization": "Bearer t-partner",
                "A2A-Version": "1.0",
                "Cookie": "session=abc",
                "X-Forwarded-For": "1.2.3.4",
                "X-Origin-Verify": "edge-secret",
            },
        )
        assert r.status_code == 200
        assert r.json() == {"jsonrpc": "2.0", "id": 7, "result": {"echo": {"x": "안녕"}}}
        assert r.headers["a2a-version"] == "1.0"
        assert "set-cookie" not in r.headers and "x-internal" not in r.headers
        seen = s.home.seen[-1]
        assert seen["method"] == "POST" and seen["path"] == A2A
        assert seen["headers"]["authorization"] == "Bearer t-partner"
        assert seen["headers"]["a2a-version"] == "1.0"
        for dropped in ("cookie", "x-forwarded-for", "x-origin-verify"):
            assert dropped not in seen["headers"]

        r = await s.http.get(s.url[19040] + CARD)
        assert r.status_code == 200 and r.json() == {"name": "LG Home Agent"}
        r = await s.http.post(
            s.url[18700] + "/chat", json=ROOT_CHAT, headers={"Authorization": "Bearer t-runtime"}
        )
        assert r.status_code == 200 and r.json() == {"reply": "거실 불을 켰어요"}
        assert json.loads(s.home.seen[-1]["body"]) == ROOT_CHAT
        r = await s.http.get(s.url[8100] + "/devices?space=bedroom")
        assert r.status_code == 200 and r.content == bytes(range(256))  # binary crosses as base64
        assert s.home.seen[-1]["query"] == "space=bedroom"
        # each home port reached its own target
        assert len({x["port"] for x in s.home.seen}) == 3

        r = await s.http.get(s.url[8100] + "/homelink/status")  # home ports serve only the rules
        assert r.status_code == 404 and reason(r) == "NOT_ALLOWED"
        r = await s.http.get(s.link.replace("ws://", "http://") + "/status")
        assert r.json() == {"online": True}


async def test_not_allowed_is_404_even_when_offline():
    async with stack(with_bridge=False) as s:
        for method, url, body in [
            ("GET", s.url[19040] + A2A, None),
            ("POST", s.url[8100] + "/api/services/input_boolean/turn_on", None),
            ("POST", s.url[18700] + "/launch", {"id": "lamp", "token": "x" * 20}),
            ("POST", s.url[18700] + "/chat", {"id": "lamp-routine", "message": "hi"}),
            ("GET", s.url[8100] + "/devic%65s", None),
        ]:
            r = await s.http.request(method, url, json=body)
            assert r.status_code == 404 and reason(r) == "NOT_ALLOWED", url
        for method, raw_path in [
            ("GET", "/devices/../devices"),
            ("GET", "//devices"),
            ("GET", "/x/../devices"),
        ]:
            status, body = await raw_request(s.url[8100], method, raw_path)
            assert status == 404 and body["detail"]["reason_code"] == "NOT_ALLOWED", raw_path
        assert s.home.seen == []


async def test_home_offline_is_503():
    async with stack(with_bridge=False) as s:
        r = await s.http.get(s.url[8100] + "/devices")
        assert r.status_code == 503 and reason(r) == "HOME_OFFLINE"
        r = await s.http.get(s.link.replace("ws://", "http://") + "/status")
        assert r.json() == {"online": False}


@pytest.mark.parametrize(
    "hello",
    [
        json.dumps({"t": "hello", "token": "wrong-token-0123456789", "v": 1}),
        json.dumps({"t": "hello", "token": TOKEN, "v": 2}),
        json.dumps({"t": "hi", "token": TOKEN, "v": 1}),
        json.dumps({"t": "hello", "v": 1}),
        "not json",
        b"binary hello",
        None,  # nothing at all: the relay gives up after hello_timeout
    ],
)
async def test_bad_or_missing_hello_closes_4401(hello):
    async with stack(with_bridge=False) as s, connect(s.link) as ws:
        if hello is not None:
            await ws.send(hello)
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
        assert e.value.rcvd is not None and e.value.rcvd.code == 4401
        assert not s.relay.online


async def test_short_token_on_the_relay_refuses_everyone():
    relay = Relay("short", PORTS, {})
    assert not relay._hello_ok(json.dumps({"t": "hello", "token": "short", "v": 1}))


async def test_slow_home_is_504():
    async with stack(relay_kw={"timeout_cap": 0.3}, bridge_kw={"timeout_cap": 0.3}) as s:
        s.home.delay = 1.0
        r = await s.http.post(s.url[18700] + "/chat", json=ROOT_CHAT)
        assert r.status_code == 504 and reason(r) == "HOME_TIMEOUT"
        s.home.delay = 0
        r = await s.http.post(s.url[18700] + "/chat", json=ROOT_CHAT)
        assert r.status_code == 200  # the link is fine afterwards


async def test_silent_bridge_is_504():
    async with stack(with_bridge=False, relay_kw={"timeout_cap": 0.2, "grace": 0.1}) as s:
        async with connect(s.link) as ws:
            await ws.send(HELLO)
            assert json.loads(await ws.recv()) == {"t": "welcome", "v": 1}
            r = await s.http.get(s.url[8100] + "/devices")
            assert r.status_code == 504 and reason(r) == "HOME_TIMEOUT"
            assert json.loads(await ws.recv())["t"] == "req"  # it got the request, never answered


async def test_newer_bridge_replaces_older():
    async with stack(with_bridge=False) as s:
        async with connect(s.link) as old:
            await old.send(HELLO)
            assert json.loads(await old.recv())["t"] == "welcome"
            async with connect(s.link) as new:
                await new.send(HELLO)
                assert json.loads(await new.recv())["t"] == "welcome"
                with pytest.raises(ConnectionClosed) as e:
                    await old.recv()
                assert e.value.rcvd is not None and e.value.rcvd.code == 4409
                assert s.relay.online

                call = asyncio.create_task(s.http.get(s.url[19040] + CARD))
                req = json.loads(await new.recv())
                assert (req["t"], req["port"], req["method"], req["path"]) == (
                    "req",
                    19040,
                    "GET",
                    CARD,
                )
                res = {
                    "t": "res",
                    "id": req["id"],
                    "status": 200,
                    "h": {"content-type": "application/json"},
                }
                await new.send(rules.pack(res, b'{"from": "new"}'))
                r = await call
                assert r.status_code == 200 and r.json() == {"from": "new"}
            await asyncio.sleep(0.1)
            assert not s.relay.online  # the newer one left too


async def test_bridge_gone_mid_request_is_503():
    async with stack(with_bridge=False) as s:
        async with connect(s.link) as ws:
            await ws.send(HELLO)
            await ws.recv()
            call = asyncio.create_task(s.http.get(s.url[8100] + "/devices"))
            assert json.loads(await ws.recv())["t"] == "req"
        r = await call
        assert r.status_code == 503 and reason(r) == "HOME_OFFLINE"


async def test_size_limits():
    async with stack() as s:
        big = {**ROOT_CHAT, "message": "x" * MAX_BODY}
        r = await s.http.post(s.url[18700] + "/chat", json=big)
        assert r.status_code == 413 and reason(r) == "TOO_LARGE"
        s.home.big = True  # the home's answer is too large
        r = await s.http.get(s.url[8100] + "/devices")
        assert r.status_code == 502 and reason(r) == "HOME_RESPONSE_TOO_LARGE"
    async with stack(with_bridge=False) as s, connect(s.link, max_size=None) as ws:
        await ws.send(HELLO)
        await ws.recv()
        await ws.send("x" * MAX_FRAME)  # exactly the limit: accepted (and ignored, not JSON)
        await ws.send('{"t":"ping"}')
        assert json.loads(await ws.recv()) == {"t": "pong"}
        assert s.relay.online
        # One byte more: the relay drops the socket (1009, or a reset while we still send).
        with pytest.raises(ConnectionClosed) as e:
            await ws.send("x" * (MAX_FRAME + 1))
            await ws.recv()
        assert e.value.rcvd is None or e.value.rcvd.code == 1009
        for _ in range(50):
            if not s.relay.online:
                break
            await asyncio.sleep(0.02)
        assert not s.relay.online


async def test_in_flight_limit():
    async with stack(relay_kw={"max_inflight": 2}) as s:
        s.home.delay = 0.3
        results = await asyncio.gather(
            *(s.http.post(s.url[18700] + "/chat", json=ROOT_CHAT) for _ in range(3))
        )
        codes = sorted(r.status_code for r in results)
        assert codes == [200, 200, 503]
        assert [reason(r) for r in results if r.status_code == 503] == ["HOME_BUSY"]


async def test_bridge_reconnects_after_the_relay_drops_it():
    async with stack(relay_kw={"idle_timeout": 0.3}, bridge_kw={"ping_interval": 10}) as s:
        assert s.bridge.sessions == 1
        for _ in range(100):
            if s.bridge.sessions >= 2 and s.relay.online:
                break
            await asyncio.sleep(0.05)
        assert s.bridge.sessions >= 2 and s.relay.online
        r = await s.http.get(s.url[19040] + CARD)
        assert r.status_code == 200


async def test_pings_keep_the_link_up():
    async with stack(relay_kw={"idle_timeout": 0.4}, bridge_kw={"ping_interval": 0.1}) as s:
        await asyncio.sleep(1.0)
        assert s.bridge.sessions == 1 and s.relay.online


async def test_logs_hold_no_secrets_or_bodies(caplog):
    # As `python -m homelink.relay|bridge` set it up: INFO, libraries that print URLs or frames
    # at WARNING. Our own loggers are checked at DEBUG.
    libraries = {n: logging.getLogger(n).level for n in ("httpx", "httpcore", "websockets")}
    rules.quiet_libraries()
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="homelink")
    try:
        await _talk_with_secrets()
    finally:
        for name, level in libraries.items():
            logging.getLogger(name).setLevel(level)
    text = caplog.text
    for secret in (
        TOKEN,
        "QUERYSECRET",
        "BODYSECRET",
        "HEADERSECRET",
        "CHATSECRET",
        "NOTROOTSECRET",
        "PATHSECRET",
        "WRONGTOKENSECRET1234",
    ):
        assert secret not in text, secret
    assert "relay 19040 POST /plugins/a2a/a2a/v1 -> 200" in text
    assert "bridge 18700 POST /chat -> 200" in text
    assert "relay 18700 POST /chat -> 404" in text  # the body named another agent
    assert "(not allowed)" in text


async def _talk_with_secrets() -> None:
    async with stack() as s:
        await s.http.post(
            s.url[19040] + A2A + "?token=QUERYSECRET",
            json={"jsonrpc": "2.0", "id": 1, "params": {"note": "BODYSECRET"}},
            headers={"Authorization": "Bearer HEADERSECRET"},
        )
        await s.http.post(s.url[18700] + "/chat", json={**ROOT_CHAT, "message": "CHATSECRET"})
        await s.http.post(s.url[18700] + "/chat", json={"id": "NOTROOTSECRET", "message": "x"})
        await s.http.delete(s.url[18700] + "/launch/PATHSECRET")
        async with connect(s.link) as ws:  # a wrong token is not logged either
            await ws.send(json.dumps({"t": "hello", "token": "WRONGTOKENSECRET1234", "v": 1}))
            with pytest.raises(ConnectionClosed):
                await ws.recv()
