"""The scenario runner: the Hub plays a timeline of config/scenarios/<id>.yaml with the agents that
lead each scene (docs/evening-scenario.md 4-5).

    GET  /scenarios/{id}                  people and operators: ScenarioState
    POST /scenarios/{id}/next|play|reset  people: the state at once, the work in the background;
                                          409 SCENARIO_BUSY, WAITING_FOR_USER, SCENARIO_DONE

- reset: a new run id `ev<6 hex>`; every agent of the scenario gets `POST <base>/sim/reset {run}`
  and puts back the devices it changed. Pending proposals of earlier runs expire.
- next: the next scene. Its lead agents, in order, get `POST <base>/sim/scene {run, scene, clock}`
  and answer when their A2A flow is done (`{ok, request_id, reason_code, led}`). A scene with
  `wait_for` then waits while that agent's proposal of this run is pending in the inbox (`waiting`),
  and goes on after a person decided (or it expired).
- play: the remaining scenes. Between two scenes the clock runs `speed` times faster than real
  time (a pause of story minutes x 60 / speed seconds, at least 2 s); reset stops it unless a scene
  is being played right then.

Calls to agents carry `Bearer SCENARIO_TOKEN` and go only to hosts in HUB_PARTNER_HOSTS. Each scene
lists its flows from the Event Collector (`GET /flows?prefix=<run>-`, flow ids `<run>-<HHMM>` fall
into the scene whose time span holds them), the agents in them, and the devices the home agent ran
(its `exec` events). The runner never commands a device itself.
"""

# No `from __future__ import annotations`: FastAPI reads the route annotations at runtime.
import asyncio
import contextlib
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from agenthub.callers import Callers
from agenthub.inbox import expire_runs_except, pending_proposal
from agenthub.options import HubOptions
from agenthub.store import AgentRow, active_connection
from homeconfig import HomeConfig
from homeconfig.loader import _on_host as on_host
from homeconfig.scenarios import DAY, Scenario, Scene

log = logging.getLogger("agenthub")

POLL = 0.5  # seconds between inbox checks while waiting for a person
SETTLE = 1.0  # seconds for the agents' last events to reach the Collector after a decision
MIN_PAUSE = 2.0
HEALTH_TTL = 5.0
SimStatus = Literal["idle", "running", "waiting", "done", "failed"]
SceneStatus = Literal["pending", "running", "waiting", "done", "failed"]


class AgentState(BaseModel):
    id: str
    connected: bool
    ready: bool


class SceneState(BaseModel):
    id: str
    at: str
    day: int
    title: str
    summary: str
    status: SceneStatus
    flows: list[str]
    agents: list[str]
    devices: list[str]


class Waiting(BaseModel):
    inbox_id: str
    agent: str
    title: str


class ScenarioState(BaseModel):
    id: str
    run: str | None
    status: SimStatus
    clock: str
    day: int
    speed: float
    updated_at: datetime
    current: str | None
    waiting: Waiting | None
    agents: list[AgentState]
    scenes: list[SceneState]
    error: str | None = None  # why the last step failed (not in the screen contract; for people)


class RunError(Exception):
    pass


def _problem(code: int, reason_code: str, message: str) -> HTTPException:
    return HTTPException(code, {"reason_code": reason_code, "message": message})


def clock_of(minute: int) -> tuple[str, int]:
    return f"{minute % DAY // 60:02d}:{minute % 60:02d}", minute // DAY + 1


@dataclass
class _Scene:
    conf: Scene
    status: str = "pending"
    flows: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)

    def out(self) -> SceneState:
        return SceneState(
            id=self.conf.id,
            at=self.conf.at,
            day=self.conf.day,
            title=self.conf.title,
            summary=self.conf.summary,
            status=self.status,
            flows=self.flows,
            agents=self.agents or list(self.conf.leads),
            devices=self.devices,
        )


class Runner:
    """One scenario's state. Used from the event loop thread only."""

    def __init__(
        self,
        scenario: Scenario,
        sessions: sessionmaker[Session],
        options: HubOptions,
        agents_host: str | None,
    ) -> None:
        self.scenario = scenario
        self.sessions = sessions
        self.options = options
        self.agents_host = agents_host
        self.http: httpx.AsyncClient | None = None
        self.collector: httpx.AsyncClient | None = None
        self.run: str | None = None
        self.status = "idle"
        self.error: str | None = None
        self.speed = scenario.speed
        self.minute = scenario.scenes[0].minute
        self.current: str | None = None
        self.waiting: Waiting | None = None
        self.updated_at = datetime.now(UTC)
        self.scenes = [_Scene(s) for s in scenario.scenes]
        self.cursor = 0  # index of the next scene to play
        self.needs_reset = True
        self.task: asyncio.Task[None] | None = None
        self.executing = False  # an agent is acting on a call of ours right now
        self._health: dict[str, tuple[float, bool]] = {}
        self._details: dict[str, tuple[int, list[str]]] = {}  # flow -> (last_id, devices)

    # --- state ------------------------------------------------------------------------------

    def _touch(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self, key, value)
        self.updated_at = datetime.now(UTC)

    async def state(self) -> ScenarioState:
        clock, day = clock_of(self.minute)
        return ScenarioState(
            id=self.scenario.id,
            run=self.run,
            status=self.status,
            clock=clock,
            day=day,
            speed=self.speed,
            updated_at=self.updated_at,
            current=self.current,
            waiting=self.waiting,
            agents=await self._agents(),
            scenes=[s.out() for s in self.scenes],
            error=self.error,
        )

    async def _agents(self) -> list[AgentState]:
        with self.sessions() as db:
            found = {}
            for agent_id in self.scenario.agents:
                row = db.get(AgentRow, agent_id)
                usable = row is not None and not row.removed
                connected = usable and active_connection(db, agent_id) is not None
                url = self._base(row) if usable and self.options.is_partner(row.url) else None
                found[agent_id] = (connected, url)
        ready = await asyncio.gather(*(self._ready(i, u) for i, (_, u) in found.items()))
        return [
            AgentState(id=i, connected=c, ready=r)
            for (i, (c, _)), r in zip(found.items(), ready, strict=True)
        ]

    async def _ready(self, agent_id: str, base: str | None) -> bool:
        """The agent holds its Hub token (its GET /health says ready), cached a few seconds."""
        if base is None or self.http is None:
            return False
        hit = self._health.get(agent_id)
        if hit is not None and time.monotonic() - hit[0] < HEALTH_TTL:
            return hit[1]
        try:
            r = await self.http.get(f"{base}/health", timeout=2)
            ready = r.status_code == 200 and r.json().get("ready") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            ready = False
        self._health[agent_id] = (time.monotonic(), ready)
        return ready

    def _base(self, row: AgentRow) -> str:
        return (on_host(row.url, self.agents_host) or "").rstrip("/")

    # --- commands ---------------------------------------------------------------------------

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def command(self, kind: str, speed: float | None = None) -> None:
        if not self.options.scenario_token:
            raise _problem(503, "SCENARIO_UNAVAILABLE", "SCENARIO_TOKEN is not set")
        if kind == "reset":
            if self.busy() and self.executing:
                raise _problem(409, "SCENARIO_BUSY", "an agent is acting on a scene right now")
            await self.stop()
            self._new_run()
            self._launch(self._reset_only())
            return
        if self.status == "waiting":
            raise _problem(409, "WAITING_FOR_USER", "a proposal waits for a person's decision")
        if self.busy():
            raise _problem(409, "SCENARIO_BUSY", "the scenario is running")
        if not self.needs_reset and self.cursor >= len(self.scenes):
            raise _problem(409, "SCENARIO_DONE", "every scene was played: reset first")
        if speed is not None:
            self.speed = speed
        if self.needs_reset:
            self._new_run()
        self._touch(status="running", error=None)
        self._launch(self._play(one=kind == "next"))

    def _new_run(self) -> None:
        self._touch(
            run=f"ev{secrets.token_hex(3)}",
            status="running",
            error=None,
            minute=self.scenes[0].conf.minute,
            current=None,
            waiting=None,
            scenes=[_Scene(s) for s in self.scenario.scenes],
            cursor=0,
            needs_reset=True,
        )
        self._details.clear()

    def _launch(self, work: Any) -> None:
        self.task = asyncio.create_task(work)

    async def stop(self) -> None:
        if self.busy():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
        self.task = None

    # --- the work -----------------------------------------------------------------------------

    async def _reset_only(self) -> None:
        try:
            await self._reset()
            self._touch(status="idle")
        except RunError as e:
            self._fail(str(e))

    async def _play(self, one: bool) -> None:
        try:
            if self.needs_reset:
                await self._reset()
            first = True
            while self.cursor < len(self.scenes):
                if not first:
                    await self._pause_until(self.scenes[self.cursor].conf.minute)
                first = False
                await self._scene(self.scenes[self.cursor])
                self.cursor += 1
                if one:
                    break
            done = self.cursor >= len(self.scenes)
            self._touch(status="done" if done else "idle")
        except RunError as e:
            self._fail(str(e))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - report it on the state, keep the Hub up
            log.exception("scenario %s failed", self.scenario.id)
            self._fail(f"{e.__class__.__name__}")

    def _fail(self, error: str) -> None:
        if self.cursor < len(self.scenes) and self.scenes[self.cursor].status != "pending":
            self.scenes[self.cursor].status = "failed"
        log.warning("scenario %s: %s", self.scenario.id, error)
        self._touch(status="failed", error=error, waiting=None)

    async def _reset(self) -> None:
        run = self.run
        with self.sessions() as db:
            expire_runs_except(db, run)
            bases = {a: self._partner(db, a) for a in self.scenario.agents}
        self.executing = True
        try:
            answers = await asyncio.gather(
                *(self._sim(a, b, "reset", {"run": run}) for a, b in bases.items())
            )
        finally:
            self.executing = False
        problems = [
            f"{a}: {r.get('reason_code')}"
            for a, r in zip(bases, answers, strict=True)
            if not r.get("ok")
        ]
        if problems:
            raise RunError("reset: " + ", ".join(problems))
        self._touch(needs_reset=False)

    async def _scene(self, scene: _Scene) -> None:
        conf = scene.conf
        scene.status = "running"
        self._touch(current=conf.id, minute=conf.minute, error=None)
        with self.sessions() as db:
            bases = [(a, self._partner(db, a)) for a in conf.leads]
        body = {"run": self.run, "scene": conf.id, "clock": conf.at}
        for agent, base in bases:
            self.executing = True
            try:
                answer = await self._sim(agent, base, "scene", body)
            finally:
                self.executing = False
            request_id = answer.get("request_id")
            if isinstance(request_id, str) and request_id:
                flow = request_id.split("/", 1)[0]
                if flow not in scene.flows:
                    scene.flows.append(flow)
            if not answer.get("ok"):
                raise RunError(f"{conf.id}: {agent} answered {answer.get('reason_code')}")
        await self._refresh_flows()
        if conf.wait_for:
            await self._wait_for(scene, conf.wait_for)
        scene.status = "done"
        self._touch()

    async def _wait_for(self, scene: _Scene, agent: str) -> None:
        waited = False
        while True:
            with self.sessions() as db:
                item = pending_proposal(db, agent, self.run)
                found = None
                if item is not None:
                    found = Waiting(inbox_id=item.id, agent=agent, title=item.title or "")
            if found is None:
                break
            if not waited:
                scene.status = "waiting"
                self._touch(status="waiting", waiting=found)
                waited = True
            await asyncio.sleep(POLL)
        if waited:
            scene.status = "running"
            resume = scene.conf.resume_at
            minute = self.minute
            if resume is not None:
                hours, mins = resume.split(":")
                minute = (scene.conf.day - 1) * DAY + int(hours) * 60 + int(mins)
            self._touch(status="running", waiting=None, minute=minute)
            await asyncio.sleep(SETTLE)
            await self._refresh_flows()

    async def _pause_until(self, target: int) -> None:
        start = self.minute
        minutes = max(0, target - start)
        seconds = max(MIN_PAUSE, minutes * 60 / self.speed)
        began = time.monotonic()
        while True:
            elapsed = time.monotonic() - began
            if elapsed >= seconds:
                break
            self._touch(minute=min(target, start + int(minutes * elapsed / seconds)))
            await asyncio.sleep(min(1.0, seconds - elapsed))
        self._touch(minute=target)

    def _partner(self, db: Session, agent_id: str) -> str:
        row = db.get(AgentRow, agent_id)
        if row is None or row.removed or not row.url:
            raise RunError(f"{agent_id} is not registered in the Hub (scripts/demo_seed.sh)")
        if not self.options.is_partner(row.url):
            raise RunError(f"{agent_id} is not on a partner host (HUB_PARTNER_HOSTS)")
        return self._base(row)

    async def _sim(self, agent: str, base: str, what: str, body: dict) -> dict:
        assert self.http is not None
        headers = {"Authorization": f"Bearer {self.options.scenario_token}"}
        try:
            r = await self.http.post(f"{base}/sim/{what}", json=body, headers=headers, timeout=90)
        except httpx.HTTPError as e:
            raise RunError(f"{agent} is unreachable ({e.__class__.__name__})") from e
        try:
            answer = r.json()
        except ValueError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        if r.status_code != 200:
            code = answer.get("error") or answer.get("reason_code") or ""
            raise RunError(f"{agent} answered HTTP {r.status_code} {code}".strip())
        return answer

    # --- flows from the Event Collector ---------------------------------------------------------

    def _scene_of(self, flow: str) -> _Scene | None:
        found = re.fullmatch(rf"{re.escape(self.run or '')}-(\d\d)(\d\d)", flow)
        if not found:
            return None
        minute = int(found[1]) * 60 + int(found[2])
        first = self.scenes[0].conf.minute
        if minute < first % DAY:
            minute += DAY
        owner = None
        for scene in self.scenes:
            if scene.conf.minute <= minute:
                owner = scene
        return owner

    async def _refresh_flows(self) -> None:
        if self.collector is None or self.run is None:
            return
        try:
            r = await self.collector.get("/flows", params={"prefix": f"{self.run}-", "limit": 100})
            r.raise_for_status()
            flows = r.json()
            for f in sorted(flows, key=lambda f: f["flow"]):
                scene = self._scene_of(f["flow"])
                if scene is None:
                    continue
                if f["flow"] not in scene.flows:
                    scene.flows.append(f["flow"])
                for agent in [*scene.conf.leads, *f.get("agents", [])]:
                    if agent not in scene.agents:
                        scene.agents.append(agent)
                for device in await self._devices(f["flow"], int(f.get("last_id", 0))):
                    if device not in scene.devices:
                        scene.devices.append(device)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            log.info("scenario flows unavailable: %s", e.__class__.__name__)
        self._touch()

    async def _devices(self, flow: str, last_id: int) -> list[str]:
        hit = self._details.get(flow)
        if hit is not None and hit[0] == last_id:
            return hit[1]
        r = await self.collector.get(f"/flows/{flow}")
        r.raise_for_status()
        devices: list[str] = []
        for e in r.json().get("events", []):
            action = e.get("action") if isinstance(e.get("action"), dict) else {}
            device = action.get("device")
            ran = e.get("agent") == self.scenario.home and e.get("dir") == "exec"
            if ran and e.get("accepted") is True and isinstance(device, str):
                if device not in devices:
                    devices.append(device)
        self._details[flow] = (last_id, devices)
        return devices


def register_scenarios(
    app: FastAPI,
    config: HomeConfig,
    sessions: sessionmaker[Session],
    callers: Callers,
    options: HubOptions,
    *,
    agents_host: str | None = None,
    collector_url: str | None = None,
    collector_headers: dict[str, str] | None = None,
    collector_transport: Any = None,
) -> dict[str, Runner]:
    runners = {s.id: Runner(s, sessions, options, agents_host) for s in config.scenarios.values()}

    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a: FastAPI) -> AsyncIterator[Any]:
        async with inner(a) as state:
            for runner in runners.values():
                runner.http = httpx.AsyncClient(transport=options.agent_transport)
                if collector_url:
                    runner.collector = httpx.AsyncClient(
                        base_url=collector_url.rstrip("/"),
                        headers=collector_headers or {},
                        transport=collector_transport,
                        timeout=5,
                    )
            try:
                yield state
            finally:
                for runner in runners.values():
                    await runner.stop()
                    for client in (runner.http, runner.collector):
                        if client is not None:
                            await client.aclose()
                    runner.http = runner.collector = None

    app.router.lifespan_context = lifespan

    def runner_of(scenario_id: str) -> Runner:
        runner = runners.get(scenario_id)
        if runner is None:
            raise _problem(404, "UNKNOWN_SCENARIO", f"no scenario {scenario_id!r}")
        return runner

    @app.get("/scenarios/{scenario_id}")
    async def get_scenario(scenario_id: str, _: callers.reader) -> ScenarioState:
        return await runner_of(scenario_id).state()

    async def act(scenario_id: str, kind: str, speed: float | None = None) -> ScenarioState:
        runner = runner_of(scenario_id)
        await runner.command(kind, speed)
        return await runner.state()

    Speed = Annotated[
        float | None, Query(gt=0, le=36000, description="times faster than real time")
    ]

    @app.post("/scenarios/{scenario_id}/next")
    async def next_scene(scenario_id: str, _: callers.person) -> ScenarioState:
        return await act(scenario_id, "next")

    @app.post("/scenarios/{scenario_id}/play")
    async def play(scenario_id: str, _: callers.person, speed: Speed = None) -> ScenarioState:
        return await act(scenario_id, "play", speed)

    @app.post("/scenarios/{scenario_id}/reset")
    async def reset(scenario_id: str, _: callers.person) -> ScenarioState:
        return await act(scenario_id, "reset")

    return runners
