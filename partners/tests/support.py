"""Test doubles and helpers: everything runs for real over HTTP on ephemeral 127.0.0.1 ports.

- FakeCloud: the Agent Hub (tokens/verify, LG Home Agent's turn passes and turns/verify,
  runtime/acl, runtime/peers, inbox, the token handoff and user.decision) and the Event Collector
  (POST /events), recording every request.
- FakeRoot: the LG Home Agent's A2A endpoint as the TypeScript plugin answers it (plain JSON-RPC,
  no SDK): request:<entity> grants, value checks, and the sleep-mode policy.
- Stack: both fakes plus the three partner agents, connected through the Hub handoff.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from partners.agent import Partner, make_partner
from partners.config import AGENT_IDS, Settings, load_config
from partners.server import build_app

SCENARIO_TOKEN = "scenario-secret"
CONFIG = load_config()

# What the person approves when connecting each agent (docs/evening-scenario.md §3).
GRANTS = {
    agent: [f"context:{read}" for read in conf.reads]
    + [f"request:{CONFIG.entity(device)}" for device in conf.requests]
    for agent, conf in CONFIG.agents.items()
}


class Port:
    """A socket bound now (so the URL is known before the app exists), served later."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.server: uvicorn.Server | None = None
        self.task: asyncio.Task[None] | None = None

    async def serve(self, app: Any) -> None:
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self.task = asyncio.create_task(self.server.serve(sockets=[self.sock]))
        while not self.server.started:
            if self.task.done():
                self.task.result()
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        if self.server and self.task:
            self.server.should_exit = True
            await self.task


def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}


def send_params(data: dict[str, Any], **ids: str) -> dict[str, Any]:
    message = {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"data": data}]}
    if "task_id" in ids:
        message["taskId"] = ids["task_id"]
    if "context_id" in ids:
        message["contextId"] = ids["context_id"]
    return {"message": message}


def task_result(body: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """(state, result) of a SendMessage answer; the result is always artifacts[0] (spec §2)."""
    task = body["result"]["task"]
    artifacts = task.get("artifacts") or [{}]
    assert len(artifacts) == 1
    return task["status"]["state"], artifacts[0].get("parts", [{}])[0].get("data")


# --- the Hub and the Collector -------------------------------------------------------------


@dataclass
class Connection:
    agent_id: str
    token: str
    hub_key: str
    url: str
    permissions: list[str]
    active: bool = True


@dataclass
class FakeCloud:
    connections: dict[str, Connection] = field(default_factory=dict)
    inbox: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)  # (method, path)
    passes: dict[str, tuple[str, str, bool]] = field(default_factory=dict)  # -> agent, turn, words

    def grant(self, agent_id: str, turn: str = "turn-1234", wire_text: bool = False) -> str:
        """What POST /turns/{id}/pass gives LG Home Agent: a pass for one agent and turn."""
        token = f"turn.{uuid.uuid4().hex}"
        self.passes[token] = (agent_id, turn, wire_text)
        return token

    def agent_of(self, request: Request) -> str | None:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        for c in self.connections.values():
            if c.active and scheme.lower() == "bearer" and token == c.token:
                return c.agent_id
        return None

    def app(self) -> Starlette:
        async def verify(request: Request) -> JSONResponse:
            self.calls.append(("POST", "/tokens/verify"))
            if self.agent_of(request) is None:
                return JSONResponse({"detail": "agents and services only"}, status_code=403)
            token = (await request.json()).get("token")
            for c in self.connections.values():
                if c.active and c.token == token:
                    return JSONResponse(
                        {
                            "active": True,
                            "agent_id": c.agent_id,
                            "connection_id": f"conn-{c.agent_id}",
                            "permissions": c.permissions,
                        }
                    )
            return JSONResponse({"active": False, "permissions": []})

        async def turn_verify(request: Request) -> JSONResponse:
            self.calls.append(("POST", "/turns/verify"))
            me = self.agent_of(request)
            if me is None:
                return JSONResponse({"detail": "agents only"}, status_code=403)
            found = self.passes.get((await request.json()).get("token"))
            if found is None or found[0] != me:
                return JSONResponse({"active": False})
            return JSONResponse(
                {"active": True, "agent_id": "root", "turn_id": found[1], "wire_text": found[2]}
            )

        async def acl(request: Request) -> JSONResponse:
            self.calls.append(("GET", request.url.path))
            if self.agent_of(request) is None:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            me = request.path_params["agent_id"]
            out: dict[str, list[str]] = {}
            for c in self.connections.values():
                for p in c.permissions if c.active else []:
                    if p.startswith(f"context:{me}."):
                        out.setdefault(c.agent_id, []).append(p.split(".", 1)[1])
            return JSONResponse(out)

        async def peers(request: Request) -> JSONResponse:
            self.calls.append(("GET", "/runtime/peers"))
            if self.agent_of(request) is None:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            return JSONResponse({c.agent_id: c.url for c in self.connections.values() if c.active})

        async def inbox(request: Request) -> JSONResponse:
            agent = self.agent_of(request)
            if agent is None:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            body = await request.json()
            if not isinstance(body.get("text"), str) or not 0 < len(body["text"]) <= 400:
                return JSONResponse({"detail": "text"}, status_code=422)
            item = {"id": str(len(self.inbox) + 1), "from": agent, **body}
            self.inbox.append(item)
            return JSONResponse(item, status_code=201)

        async def events(request: Request) -> JSONResponse:
            agent = self.agent_of(request)
            if agent is None:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            event = await request.json()
            if event.get("agent") != agent:
                return JSONResponse({"detail": "wrong agent"}, status_code=403)
            self.events.append(event)
            return JSONResponse({"id": len(self.events)}, status_code=201)

        return Starlette(
            routes=[
                Route("/tokens/verify", verify, methods=["POST"]),
                Route("/turns/verify", turn_verify, methods=["POST"]),
                Route("/runtime/acl/{agent_id}", acl, methods=["GET"]),
                Route("/runtime/peers", peers, methods=["GET"]),
                Route("/inbox", inbox, methods=["POST"]),
                Route("/events", events, methods=["POST"]),
            ]
        )

    async def connect(self, http: httpx.AsyncClient, agent_id: str, url: str) -> httpx.Response:
        """What the Hub does on POST /connections for a partner host: issue and hand over."""
        conn = Connection(
            agent_id=agent_id,
            token=f"tok-{agent_id}-{uuid.uuid4().hex[:8]}",
            hub_key=f"key-{agent_id}-{uuid.uuid4().hex[:8]}",
            url=url,
            permissions=list(GRANTS[agent_id]),
        )
        self.connections[agent_id] = conn
        body = {"agent_id": agent_id, "token": conn.token, "hub_key": conn.hub_key}
        return await http.post(f"{url}/hub/connection", json=body)

    def proposals(self, agent: str | None = None) -> list[dict[str, Any]]:
        return [i for i in self.inbox if "proposal" in i and agent in (None, i["from"])]


# --- the LG Home Agent -----------------------------------------------------------------------

INITIAL = {
    "input_boolean.living_light": "off",
    "input_select.living_light_scene": "normal",
    "input_boolean.living_tv": "off",
    "input_select.living_tv_content": "none",
    "input_select.living_tv_speed": "normal",
    "input_select.living_music": "silent",
    "input_select.living_announcement": "none",
    "input_boolean.bedroom_light": "on",
    "input_boolean.bedroom_ac": "off",
    "input_number.bedroom_ac_temperature": 24.0,
    "input_boolean.bedroom_sleep_mode": "off",
}
QUIET = {"input_select.living_announcement": "none", "input_select.living_music": "silent"}


@dataclass
class FakeRoot:
    cloud: FakeCloud
    state: dict[str, Any] = field(default_factory=lambda: dict(INITIAL))
    requests: list[dict[str, Any]] = field(default_factory=list)  # every device.control body

    def decide(self, caller: str | None, data: dict[str, Any]) -> dict[str, Any]:
        rid = data.get("request_id")

        def no(code: str, message: str) -> dict[str, Any]:
            return {"request_id": rid, "accepted": False, "reason_code": code, "message": message}

        if caller is None:
            return no("UNAUTHORIZED", "unknown bearer token")
        if data.get("type") != "device.control":
            return no("BAD_REQUEST", "unknown type")
        if data.get("requester") not in (None, caller):
            return no("UNAUTHORIZED", "requester does not match credentials")
        action = data.get("action") or {}
        device, command, value = action.get("device"), action.get("command"), action.get("value")
        if f"request:{device}" not in self.cloud.connections[caller].permissions:
            return no("UNAUTHORIZED", f"{caller} may not request {device}")
        short = next((n for n, d in CONFIG.devices.items() if d.entity == device), None)
        if short is None or CONFIG.devices[short].problem(command, value):
            return no("BAD_REQUEST", "bad value")
        if self.state["input_boolean.bedroom_sleep_mode"] == "on" and device in QUIET:
            if value != QUIET[device]:
                return no(
                    "SAFETY_POLICY", "침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요"
                )
        if command == "TURN_ON":
            self.state[device] = "on"
        elif command == "TURN_OFF":
            self.state[device] = "off"
        else:
            self.state[device] = float(value) if device.startswith("input_number") else value
        return {"request_id": rid, "accepted": True, "reason_code": "OK", "message": "OK"}

    def app(self) -> Starlette:
        async def a2a(request: Request) -> JSONResponse:
            body = await request.json()
            if body.get("method") != "SendMessage":
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32601}}
                )
            parts = body["params"]["message"]["parts"]
            data = next(p["data"] for p in parts if isinstance(p.get("data"), dict))
            self.requests.append(data)
            out = self.decide(self.cloud.agent_of(request), data)
            state = "TASK_STATE_COMPLETED" if out["accepted"] else "TASK_STATE_REJECTED"
            task = {
                "id": str(uuid.uuid4()),
                "contextId": str(uuid.uuid4()),
                "status": {"state": state},
                "artifacts": [
                    {
                        "artifactId": str(uuid.uuid4()),
                        "name": "a2a-result",
                        "parts": [{"data": out}],
                    }
                ],
            }
            return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"), "result": {"task": task}})

        return Starlette(routes=[Route("/plugins/a2a/a2a/v1", a2a, methods=["POST"])])


# --- the whole stack -----------------------------------------------------------------------


def partner_settings(
    agent_id: str,
    urls: dict[str, str],
    *,
    llm: bool = False,
    llm_base_url: str | None = None,
    work: Path | None = None,
) -> Settings:
    return Settings(
        work_dir=(work or Path(tempfile.mkdtemp(prefix="partners-test-"))) / agent_id,
        agent_id=agent_id,
        config=CONFIG,
        public_url=urls[agent_id],
        hub_url=urls["cloud"],
        collector_url=urls["cloud"],
        root_url=f"{urls['root']}/plugins/a2a",
        peers={a: urls[a] for a in AGENT_IDS if a != agent_id},
        scenario_token=SCENARIO_TOKEN,
        llm=llm,
        openrouter_key="test-key" if llm else None,
        llm_base_url=llm_base_url or "http://llm.test/api/v1",
    )


@dataclass
class Stack:
    cloud: FakeCloud
    root: FakeRoot
    partners: dict[str, Partner]
    urls: dict[str, str]
    http: httpx.AsyncClient
    ports: list[Port]
    work: Path  # the partners' working copies of their records

    async def settle(self) -> None:
        for p in self.partners.values():
            await p.settle()

    async def sim(self, agent: str, path: str, body: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {SCENARIO_TOKEN}"}
        return await self.http.post(f"{self.urls[agent]}/sim/{path}", json=body, headers=headers)

    async def reset(self, run: str) -> dict[str, dict[str, Any]]:
        out = {}
        for agent in AGENT_IDS:
            res = await self.sim(agent, "reset", {"run": run})
            assert res.status_code == 200, res.text
            out[agent] = res.json()
        return out

    async def scene(self, run: str, scene: str, clock: str | None = None) -> dict[str, Any]:
        out = {}
        for agent in CONFIG.scenes[scene].agents:
            body = {"run": run, "scene": scene, "clock": clock or CONFIG.scenes[scene].at}
            res = await self.sim(agent, "scene", body)
            assert res.status_code == 200, res.text
            out[agent] = res.json()
        return out

    async def a2a(
        self, agent: str, token: str, params: dict[str, Any], method: str = "SendMessage"
    ) -> dict[str, Any]:
        res = await self.http.post(
            f"{self.urls[agent]}/a2a/v1",
            json=rpc(method, params),
            headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"},
        )
        assert res.status_code == 200, res.text
        return res.json()

    async def decide(self, item: dict[str, Any], decision: str) -> dict[str, Any]:
        """The Hub's POST /inbox/{id}/accept|decline: SendMessage on the proposal Task."""
        agent, proposal = item["from"], item["proposal"]
        data = {
            "type": "user.decision",
            "proposal_id": proposal["proposal_id"],
            "decision": decision,
        }
        params = send_params(data, task_id=proposal["task_id"], context_id=proposal["context_id"])
        return await self.a2a(agent, self.cloud.connections[agent].hub_key, params)

    def token(self, agent: str) -> str:
        return self.cloud.connections[agent].token

    async def chat(
        self,
        agent: str,
        text: str,
        context_id: str = "ctx-person",
        photos: list[dict[str, str]] | None = None,
        audience: str | None = None,
    ) -> dict[str, Any]:
        """The Hub relaying the person's words: one TextPart (and the photos' file parts), the
        hub_key, one contextId; `audience` "home": LG Home Agent asked, for its own answer."""
        message: dict[str, Any] = {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "contextId": context_id,
            "parts": [{"text": text}, *(photos or [])],
        }
        if audience:
            message["metadata"] = {"audience": audience}
        return await self.a2a(agent, self.cloud.connections[agent].hub_key, {"message": message})

    async def close(self) -> None:
        for port in reversed(self.ports):
            await port.stop()
        await self.http.aclose()
        shutil.rmtree(self.work, ignore_errors=True)


async def start_stack(
    llm: Callable[[httpx.Request], Awaitable[httpx.Response]] | None = None,
) -> Stack:
    ports = {name: Port() for name in ("cloud", "root", *AGENT_IDS)}
    urls = {name: port.url for name, port in ports.items()}
    cloud = FakeCloud()
    root = FakeRoot(cloud)
    await ports["cloud"].serve(cloud.app())
    await ports["root"].serve(root.app())
    partners = {}
    work = Path(tempfile.mkdtemp(prefix="partners-test-"))
    for agent in AGENT_IDS:
        settings = partner_settings(agent, urls, llm=llm is not None, work=work)
        transport = LlmRouter(llm) if llm is not None else None
        partners[agent] = make_partner(settings, transport)
        await ports[agent].serve(build_app(settings, partners[agent]))
    http = httpx.AsyncClient(timeout=30)
    stack = Stack(cloud, root, partners, urls, http, list(ports.values()), work)
    for agent in AGENT_IDS:
        res = await cloud.connect(http, agent, urls[agent])
        assert res.status_code == 200, res.text
    await stack.settle()
    return stack


class LlmRouter(httpx.AsyncBaseTransport):
    """Sends llm.test requests to a stub and everything else to the network."""

    def __init__(self, stub: Callable[[httpx.Request], Awaitable[httpx.Response]]) -> None:
        self.stub = stub
        self.real = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "llm.test":
            return await self.stub(request)
        return await self.real.handle_async_request(request)

    async def aclose(self) -> None:
        await self.real.aclose()
