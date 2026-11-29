"""Stand-ins for the cloud partner agents (../partners) and the Event Collector, as the Hub sees
them.

FakePartners is an httpx transport for both the Hub's sync client (token handoff, user.decision)
and the scenario runner's async client (/sim/*, /health). Like the real agents it keeps the token
the Hub hands over, answers /health with `ready`, and when a scene asks for a proposal it posts one
to the Hub inbox with that token (through `hub`, an ASGI client of the Hub under test).
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

# Card tags of docs/evening-scenario.md 3 (partners/config.yaml).
LIVING = "input_select.living_"
TAGS = {
    "workout": [
        "external",
        "field:plan_today",
        "field:session_state",
        "context:health.body_state",
        "context:health.heart_rate_zone",
        "context:diet.minutes_since_meal",
        "request:input_boolean.living_tv",
        f"request:{LIVING}tv_content",
        f"request:{LIVING}tv_speed",
        "request:input_boolean.living_light",
        f"request:{LIVING}light_scene",
        f"request:{LIVING}music",
    ],
    "diet": [
        "external",
        "field:meal_balance",
        "field:minutes_since_meal",
        "context:health.glucose_trend",
        f"request:{LIVING}announcement",
    ],
    "health": [
        "external",
        "field:glucose_trend",
        "field:heart_rate_zone",
        "field:body_state",
        "field:stress",
        "context:diet.meal_balance",
        "context:workout.session_state",
        f"request:{LIVING}tv_content",
        f"request:{LIVING}light_scene",
        f"request:{LIVING}music",
        "request:input_boolean.bedroom_light",
        "request:input_boolean.bedroom_ac",
        "request:input_number.bedroom_ac_temperature",
        "request:input_boolean.bedroom_sleep_mode",
    ],
}
PORTS = {"workout": 9101, "diet": 9102, "health": 9103}
PROPOSALS = {"plan": "workout", "relax": "health"}  # scene -> agent that proposes in it
SECRET = "s3cret"
SCENARIO_TOKEN = "t-scenario"


def base(agent: str) -> str:
    return f"http://{agent}:{PORTS[agent]}"


def card(agent: str, tags: list[str] | None = None) -> dict:
    """The Agent Card of partners/partners/card.py."""
    return {
        "name": agent,
        "description": f"{agent} agent",
        "version": "0.1.0",
        "supportedInterfaces": [
            {"url": f"{base(agent)}/a2a/v1", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "skills": [{"id": f"{agent}.skill", "name": agent, "tags": tags or TAGS[agent]}],
    }


def cards() -> dict[str, dict]:
    return {f"{base(a)}/.well-known/agent-card.json": card(a) for a in PORTS}


@dataclass
class FakePartners(httpx.BaseTransport, httpx.AsyncBaseTransport):
    hub: httpx.AsyncClient | None = None  # the Hub under test, for POST /inbox
    tokens: dict[str, str] = field(default_factory=dict)  # agent -> its Hub token
    keys: dict[str, str] = field(default_factory=dict)  # agent -> hub_key
    calls: list[tuple[str, str, Any]] = field(default_factory=list)  # (method, url, body)
    decisions: list[tuple[str, dict]] = field(default_factory=list)  # (auth header, rpc body)
    answer: dict | None = None  # the next user.decision answer (None: an OK Task)
    handoff_status: int = 200
    down: bool = False
    hold: asyncio.Event | None = None  # /sim/scene waits for it

    def _body(self, request: httpx.Request) -> Any:
        return json.loads(request.content) if request.content else None

    def agent_of(self, request: httpx.Request) -> str:
        return request.url.host

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        agent, path, body = self.agent_of(request), request.url.path, self._body(request)
        self.calls.append((request.method, str(request.url), body))
        if path == "/hub/connection" and request.method == "POST":
            if self.handoff_status == 200:
                self.tokens[agent], self.keys[agent] = body["token"], body["hub_key"]
            return httpx.Response(self.handoff_status, json={"ok": self.handoff_status == 200})
        if path == "/hub/connection" and request.method == "DELETE":
            if request.headers.get("authorization") != f"Bearer {self.keys.get(agent)}":
                return httpx.Response(401, json={"ok": False})
            self.tokens.pop(agent, None)
            return httpx.Response(200, json={"ok": True, "ready": False})
        if path == "/health":
            return httpx.Response(200, json={"ok": True, "ready": agent in self.tokens})
        if path == "/a2a/v1":
            self.decisions.append((request.headers.get("authorization", ""), body))
            message = body["params"]["message"]
            data = message["parts"][0]["data"]
            outcome = self.answer or {
                "accepted": data["decision"] == "accept",
                "reason_code": "OK" if data["decision"] == "accept" else "DECLINED",
                "message": "TV와 조명을 준비했어요",
            }
            state = (
                "TASK_STATE_CANCELED"
                if outcome.get("reason_code") == "EXPIRED"
                else "TASK_STATE_COMPLETED"
            )
            task = {
                "id": message["taskId"],
                "contextId": message["contextId"],
                "status": {"state": state},
                "artifacts": [{"artifactId": "a2a-result", "parts": [{"data": outcome}]}],
            }
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"task": task}}
            )
        if path == "/sim/reset":
            return httpx.Response(
                200, json={"ok": True, "request_id": f"{body['run']}-reset", "reason_code": "OK"}
            )
        return httpx.Response(404)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/sim/scene":
            return self.handle_request(request)
        if self.down:
            raise httpx.ConnectError("refused")
        agent, body = self.agent_of(request), self._body(request)
        self.calls.append((request.method, str(request.url), body))
        if self.hold is not None:
            await self.hold.wait()
        request_id = f"{body['run']}-{body['clock'].replace(':', '')}"
        if PROPOSALS.get(body["scene"]) == agent and self.hub is not None:
            item = {
                "text": "식후 걷기를 제안해요",
                "run": body["run"],
                "clock": body["clock"],
                "request_id": request_id,
                "proposal": {
                    "proposal_id": f"p-{body['scene']}",
                    "title": "식후 걷기 20분",
                    "steps": ["거실 TV를 켜요"],
                    "task_id": f"task-{body['scene']}",
                    "context_id": f"ctx-{body['scene']}",
                    "expires_at": "2099-01-01T00:00:00.000Z",
                },
            }
            headers = {"Authorization": f"Bearer {self.tokens[agent]}"}
            r = await self.hub.post("/inbox", json=item, headers=headers)
            assert r.status_code == 201, r.text
        return httpx.Response(
            200, json={"ok": True, "request_id": request_id, "reason_code": "OK", "led": True}
        )


@dataclass
class FakeCollector:
    """GET /flows?prefix= and GET /flows/{flow} of the Event Collector, from `events`."""

    events: dict[str, list[dict]] = field(default_factory=dict)  # flow -> events
    seen: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path == "/flows":
            prefix = request.url.params.get("prefix", "")
            flows = [
                {
                    "flow": f,
                    "agents": list(dict.fromkeys(e["agent"] for e in ev)),
                    "last_id": len(ev),
                }
                for f, ev in self.events.items()
                if f.startswith(prefix)
            ]
            return httpx.Response(200, json=flows)
        flow = path.removeprefix("/flows/")
        if flow in self.events:
            return httpx.Response(200, json={"flow": {"flow": flow}, "events": self.events[flow]})
        return httpx.Response(404)


def exec_event(device: str, accepted: bool = True) -> dict:
    return {
        "agent": "root",
        "dir": "exec",
        "action": {"device": device, "command": "SET"},
        "accepted": accepted,
    }
