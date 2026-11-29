"""The Hub's scenario runner (agenthub/scenario.py, docs/evening-scenario.md 4-5): it asks the lead
agents of each scene to act, waits for people's decisions, and lists each scene's flows, agents and
devices from the Event Collector. It never commands a device."""

import asyncio
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from fake_partners import (
    SCENARIO_TOKEN,
    SECRET,
    FakeCollector,
    FakePartners,
    base,
    cards,
    exec_event,
)
from fastapi.testclient import TestClient
from support import DASHBOARD, ENV, HOME, USER, bearer
from test_agenthub import serve

import agenthub.scenario
from agenthub.main import create_app
from agenthub.options import HubOptions
from homeconfig import load_config

CONFIG = load_config(env=ENV)
SCENES = ["meal", "plan", "pace", "stretch", "relax", "bedtime", "morning"]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(agenthub.scenario, "MIN_PAUSE", 0.05)
    monkeypatch.setattr(agenthub.scenario, "POLL", 0.02)
    monkeypatch.setattr(agenthub.scenario, "SETTLE", 0.0)


class Stack:
    def __init__(self, tmp_path: Path, **options) -> None:
        self.partners = FakePartners()
        self.collector = FakeCollector()
        opts = HubOptions(
            secret=SECRET,
            partner_hosts=frozenset({"workout", "diet", "health"}),
            scenario_token=SCENARIO_TOKEN,
            agent_transport=self.partners,
            **options,
        )
        self.app = create_app(
            CONFIG,
            f"sqlite:///{tmp_path / 'hub.sqlite'}",  # a file: the runner works in the background
            sync_cards=False,
            card_transport=serve(cards()),
            collector_url="http://collector.test",
            collector_transport=httpx.MockTransport(self.collector),
            hub_options=opts,
        )
        self.partners.hub = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://hub"
        )


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[tuple[TestClient, Stack]]:
    s = Stack(tmp_path)
    with TestClient(s.app) as hub:
        yield hub, s


def connect_all(hub: TestClient) -> None:
    for agent in ("workout", "diet", "health"):
        assert hub.post("/agents/discover", json={"card_url": base(agent)}, headers=USER).is_success
    for agent in ("workout", "diet", "health"):
        assert hub.post("/connections", json={"agent_id": agent}, headers=USER).is_success


def state(hub: TestClient) -> dict:
    r = hub.get("/scenarios/evening", headers=USER)
    assert r.status_code == 200, r.text
    return r.json()


def wait_for(hub: TestClient, check: Callable[[dict], bool], timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = state(hub)
        if check(found):
            return found
        time.sleep(0.02)
    raise AssertionError(f"timed out: {found}")


def sims(s: Stack, what: str) -> list[tuple[str, dict]]:
    return [
        (re.match(r"http://(\w+):", url)[1], body)
        for method, url, body in s.partners.calls
        if url.endswith(f"/sim/{what}")
    ]


def scene(found: dict, scene_id: str) -> dict:
    return next(s for s in found["scenes"] if s["id"] == scene_id)


def test_the_state_before_anything_runs(stack):
    hub, _ = stack
    found = state(hub)
    assert found["id"] == "evening" and found["run"] is None and found["status"] == "idle"
    assert (found["clock"], found["day"], found["current"], found["waiting"]) == (
        "19:30",
        1,
        None,
        None,
    )
    assert [s["id"] for s in found["scenes"]] == SCENES
    meal = scene(found, "meal")
    assert meal == {
        "id": "meal",
        "at": "19:30",
        "day": 1,
        "title": "늦은 저녁 식사",
        "summary": meal["summary"],
        "status": "pending",
        "flows": [],
        "agents": ["diet"],
        "devices": [],
    }
    assert scene(found, "morning")["day"] == 2
    assert found["agents"] == [
        {"id": a, "connected": False, "ready": False} for a in ("workout", "diet", "health")
    ]
    connect_all(hub)
    assert all(a["connected"] and a["ready"] for a in state(hub)["agents"])
    assert hub.get("/scenarios/evening", headers=DASHBOARD).status_code == 200
    assert hub.get("/scenarios/evening", headers=HOME).status_code == 403
    assert hub.post("/scenarios/evening/next", headers=DASHBOARD).status_code == 403
    assert hub.get("/scenarios/nope", headers=USER).status_code == 404


def test_the_whole_evening(stack):
    hub, s = stack
    connect_all(hub)
    started = hub.post("/scenarios/evening/reset", headers=USER)
    assert started.status_code == 200 and started.json()["status"] == "running"
    run = started.json()["run"]
    assert re.fullmatch(r"ev[0-9a-f]{6}", run)
    wait_for(hub, lambda f: f["status"] == "idle")
    # The Collector has what the agents logged for the meal scene.
    s.collector.events[f"{run}-1930"] = [
        {"agent": "diet", "dir": "rule"},
        {"agent": "health", "dir": "in"},
        exec_event("input_select.living_announcement"),
        exec_event("input_boolean.living_tv", accepted=False),
    ]
    s.collector.events[f"{run}-reset"] = [exec_event("input_boolean.living_light")]
    assert hub.post("/scenarios/evening/next", headers=USER).json()["run"] == run
    found = wait_for(hub, lambda f: f["status"] == "idle" and scene(f, "meal")["status"] == "done")
    resets = sims(s, "reset")
    assert sorted(a for a, _ in resets) == ["diet", "health", "workout"]
    assert {b["run"] for _, b in resets} == {run}
    assert sims(s, "scene") == [("diet", {"run": run, "scene": "meal", "clock": "19:30"})]
    meal = scene(found, "meal")
    assert meal["flows"] == [f"{run}-1930"]
    assert meal["agents"] == ["diet", "health", "root"]
    assert meal["devices"] == ["input_select.living_announcement"]  # what root ran
    assert found["current"] == "meal" and found["clock"] == "19:30"
    sent = [c for c in s.partners.calls if "/sim/" in c[1]]
    assert all(c[1].startswith(("http://workout", "http://diet", "http://health")) for c in sent)

    # plan: workout proposes and the scenario waits for a person.
    hub.post("/scenarios/evening/next", headers=USER)
    waiting = wait_for(hub, lambda f: f["status"] == "waiting")
    assert scene(waiting, "plan")["status"] == "waiting"
    assert waiting["waiting"]["agent"] == "workout"
    assert waiting["waiting"]["title"] == "식후 걷기 20분"
    for kind in ("next", "play"):
        r = hub.post(f"/scenarios/evening/{kind}", headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "WAITING_FOR_USER"
    items = hub.get(f"/inbox?run={run}", headers=USER).json()
    assert [i["id"] for i in items] == [waiting["waiting"]["inbox_id"]]
    s.collector.events[f"{run}-1935"] = [
        {"agent": "workout", "dir": "rule"},
        exec_event("input_boolean.living_tv"),
    ]
    assert hub.post(f"/inbox/{items[0]['id']}/accept", headers=USER).status_code == 200
    found = wait_for(hub, lambda f: f["status"] == "idle")
    assert scene(found, "plan")["status"] == "done" and found["clock"] == "19:50"
    assert scene(found, "plan")["devices"] == ["input_boolean.living_tv"]

    # play: the rest, with health's proposal declined on the way.
    played = hub.post("/scenarios/evening/play?speed=36000", headers=USER)
    assert played.status_code == 200 and played.json()["speed"] == 36000
    wait_for(hub, lambda f: f["status"] == "waiting" and f["current"] == "relax")
    relax = hub.get(f"/inbox?run={run}", headers=USER).json()[-1]
    assert relax["from"] == "health"
    assert hub.post(f"/inbox/{relax['id']}/decline", headers=USER).status_code == 200
    s.collector.events[f"{run}-0700"] = [exec_event("input_boolean.bedroom_light")]
    found = wait_for(hub, lambda f: f["status"] == "done")
    assert [x["status"] for x in found["scenes"]] == ["done"] * 7
    assert (found["clock"], found["day"], found["current"]) == ("07:00", 2, "morning")
    assert scene(found, "morning")["flows"] == [f"{run}-0700"]
    leads = [(a, b["scene"]) for a, b in sims(s, "scene")]
    assert leads == [
        ("diet", "meal"),
        ("workout", "plan"),
        ("health", "pace"),
        ("workout", "stretch"),
        ("health", "relax"),
        ("health", "bedtime"),
        ("diet", "morning"),
        ("workout", "morning"),
    ]
    assert all(b["clock"] == "07:00" for a, b in sims(s, "scene")[-2:])
    done = hub.post("/scenarios/evening/next", headers=USER)
    assert done.status_code == 409 and done.json()["detail"]["reason_code"] == "SCENARIO_DONE"

    # reset: a new run, the agents put their devices back.
    again = hub.post("/scenarios/evening/reset", headers=USER).json()
    assert again["run"] != run and [x["status"] for x in again["scenes"]] == ["pending"] * 7
    wait_for(hub, lambda f: f["status"] == "idle")
    assert len(sims(s, "reset")) == 6


def test_partner_calls_carry_the_scenario_token(stack):
    hub, s = stack
    connect_all(hub)
    seen: list[str] = []
    original = s.partners.handle_async_request

    async def spy(request):
        if "/sim/" in request.url.path:
            seen.append(request.headers["authorization"])
        return await original(request)

    s.partners.handle_async_request = spy
    hub.post("/scenarios/evening/next", headers=USER)
    wait_for(hub, lambda f: f["status"] == "idle" and f["current"] == "meal")
    assert set(seen) == {f"Bearer {SCENARIO_TOKEN}"} and len(seen) == 4


def test_busy_while_an_agent_acts(stack):
    hub, s = stack
    connect_all(hub)
    s.partners.hold = asyncio.Event()
    hub.post("/scenarios/evening/next", headers=USER)
    wait_for(hub, lambda f: f["current"] == "meal")
    for kind in ("next", "play", "reset"):
        r = hub.post(f"/scenarios/evening/{kind}", headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "SCENARIO_BUSY"
    hub.portal.call(s.partners.hold.set)  # the agent finishes its scene
    wait_for(hub, lambda f: f["status"] == "idle")


def test_reset_stops_a_play_between_scenes_and_while_waiting(stack):
    hub, s = stack
    connect_all(hub)
    hub.post("/scenarios/evening/play?speed=0.01", headers=USER)  # long pauses
    wait_for(hub, lambda f: scene(f, "meal")["status"] == "done")
    first = state(hub)["run"]
    r = hub.post("/scenarios/evening/reset", headers=USER)
    assert r.status_code == 200 and r.json()["run"] != first
    wait_for(hub, lambda f: f["status"] == "idle")
    assert [a for a, b in sims(s, "scene")] == ["diet"]  # plan never started

    hub.post("/scenarios/evening/play?speed=36000", headers=USER)
    waiting = wait_for(hub, lambda f: f["status"] == "waiting")
    second = waiting["run"]
    hub.post("/scenarios/evening/reset", headers=USER)
    wait_for(hub, lambda f: f["status"] == "idle" and f["run"] != second)
    old = hub.get(f"/inbox?run={second}", headers=USER).json()[-1]["proposal"]
    assert old["status"] == "expired"  # the earlier run's proposal can no longer be decided


def test_a_scene_fails_when_an_agent_is_missing_and_next_tries_again(stack):
    hub, s = stack
    r = hub.post("/scenarios/evening/next", headers=USER)
    assert r.status_code == 200
    failed = wait_for(hub, lambda f: f["status"] == "failed")
    assert "not registered" in failed["error"]
    connect_all(hub)
    s.partners.down = True
    hub.post("/scenarios/evening/next", headers=USER)
    failed = wait_for(hub, lambda f: f["status"] == "failed")
    assert "unreachable" in failed["error"]
    s.partners.down = False
    hub.post("/scenarios/evening/next", headers=USER)
    found = wait_for(hub, lambda f: f["status"] == "idle")
    assert scene(found, "meal")["status"] == "done" and found["error"] is None


def test_agents_off_the_partner_hosts_are_not_called(tmp_path: Path):
    s = Stack(tmp_path)
    s.app = create_app(
        CONFIG,
        f"sqlite:///{tmp_path / 'other.sqlite'}",
        sync_cards=False,
        card_transport=serve(cards()),
        hub_options=HubOptions(
            secret=SECRET,
            partner_hosts=frozenset({"partners.swe.internal"}),
            scenario_token=SCENARIO_TOKEN,
            agent_transport=s.partners,
        ),
    )
    with TestClient(s.app) as hub:
        connect_all(hub)
        assert [a["ready"] for a in state(hub)["agents"]] == [False] * 3
        hub.post("/scenarios/evening/next", headers=USER)
        failed = wait_for(hub, lambda f: f["status"] == "failed")
        assert "HUB_PARTNER_HOSTS" in failed["error"]
        assert not [c for c in s.partners.calls if "/sim/" in c[1] or "/health" in c[1]]


def test_without_a_scenario_token_nothing_runs(tmp_path: Path):
    app = create_app(CONFIG, f"sqlite:///{tmp_path / 'h.sqlite'}", sync_cards=False)
    with TestClient(app) as hub:
        assert hub.get("/scenarios/evening", headers=USER).status_code == 200
        r = hub.post("/scenarios/evening/next", headers=USER)
        assert r.status_code == 503 and r.json()["detail"]["reason_code"] == "SCENARIO_UNAVAILABLE"


def test_a_session_drives_the_scenario(stack):
    hub, _ = stack
    s = hub.post("/auth/signup", json={"username": "lg02", "name": "체험", "password": "secret1"})
    lg02 = bearer(s.json()["token"])
    assert hub.get("/scenarios/evening", headers=lg02).status_code == 200
    assert hub.post("/scenarios/evening/reset", headers=lg02).status_code == 200
