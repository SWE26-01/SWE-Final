"""Check the running system: the agents + the Device Gateway and the Event Collector.

Start the agents (../scripts/run_all.sh) pointed at the Gateway, start the Gateway and the
Collector, run ../scripts/scenario.sh, then:

    python scripts/verify_integration.py --env-file ../.env

Checks (plan 8.3, "only a device's owner controls it directly", plus the log):
  1. every Agent Card's `device:` skill tags match config/devices.yaml (today LG Home Agent,
     `root`, owns all of them)
  2. the Gateway refuses each agent's command on a device it does not own, anything that is not
     a plain device command, and commands from the read-only dashboard token or an unknown token
  3. the Event Collector has events from every agent
Exit code 1 if any check fails. Moves nothing: each command it sends asks for the state the
device is already in.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.agentcard import card_tags  # noqa: E402
from homeconfig import HomeConfig, load_config  # noqa: E402
from homeconfig.models import Role  # noqa: E402

failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        failures.append(what)


def cards(config: HomeConfig) -> None:
    print("1. Agent Cards declare the same owners as config/devices.yaml")
    for agent in config.agents():
        try:
            card = httpx.get(f"{agent.url}/.well-known/agent-card.json", timeout=5).json()
        except httpx.HTTPError as e:
            check(False, f"{agent.id}: card not reachable ({e!r})")
            continue
        declared = set(card_tags(card).owned_devices)
        expected = set(config.owned_by(agent.id))
        check(declared == expected, f"{agent.id}: owns {sorted(expected) or 'nothing'}")
        if declared != expected:
            print(f"       card says {sorted(declared)}")


def gateway(config: HomeConfig, url: str) -> None:
    print("2. Gateway refuses commands outside the caller's own devices")
    switches = [d for d in config.devices.values() if d.domain == "input_boolean"]
    operator = next((c for c in config.callers.values() if c.role is Role.OPERATOR), None)
    with httpx.Client(base_url=url, timeout=5) as http:

        def same_state(device: str, token: str) -> httpx.Response:
            """Ask for the state the device is already in, so nothing moves even if the Gateway
            wrongly let it through."""
            headers = {"Authorization": f"Bearer {token}"}
            reader = {"Authorization": f"Bearer {operator.token}"} if operator else headers
            now = http.get(f"/api/states/{device}", headers=reader).json()
            service = "turn_on" if now.get("state") == "on" else "turn_off"
            return http.post(
                f"/api/services/input_boolean/{service}",
                json={"entity_id": device},
                headers=headers,
            )

        for agent in config.agents():
            headers = {"Authorization": f"Bearer {agent.token}"}
            other = next((d for d in switches if d.owner != agent.id), None)
            if other is not None:
                r = same_state(other.entity, agent.token)
                check(r.status_code == 403, f"{agent.id} -> {other.entity}: {r.status_code}")
            r = http.post("/api/services/homeassistant/restart", json={}, headers=headers)
            check(r.status_code == 403, f"{agent.id} -> homeassistant.restart: {r.status_code}")
        if switches and operator is not None:
            r = same_state(switches[0].entity, operator.token)
            check(
                r.status_code == 403,
                f"{operator.id} (read only) -> {switches[0].entity}: {r.status_code}",
            )
            r = same_state(switches[0].entity, "not-a-token")
            check(r.status_code == 401, f"unknown token -> {switches[0].entity}: {r.status_code}")


def collector(config: HomeConfig, url: str) -> None:
    print("3. Event Collector has events from every agent")
    operator = next((c for c in config.callers.values() if c.role is Role.OPERATOR), None)
    if operator is None:
        check(False, "no operator in config/agents.yaml to read events with")
        return
    headers = {"Authorization": f"Bearer {operator.token}"}
    seen: dict[str, int] = {}
    after = 0
    with httpx.Client(base_url=url, timeout=5) as http:
        while True:
            page = http.get("/events", params={"after_id": after, "limit": 500}, headers=headers)
            page.raise_for_status()
            events = page.json()
            if not events:
                break
            for e in events:
                seen[e["agent"]] = seen.get(e["agent"], 0) + 1
            after = events[-1]["id"]
    for agent in config.agents():
        check(seen.get(agent.id, 0) > 0, f"{agent.id}: {seen.get(agent.id, 0)} events")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env-file", help="the root .env with the agent tokens")
    parser.add_argument("--gateway", default="http://127.0.0.1:8100")
    parser.add_argument("--collector", default="http://127.0.0.1:8200")
    args = parser.parse_args()
    env = {**(dotenv_values(args.env_file) if args.env_file else {}), **os.environ}
    config = load_config(env={k: v for k, v in env.items() if v is not None})

    cards(config)
    gateway(config, args.gateway)
    collector(config, args.collector)
    print("\nall checks passed" if not failures else f"\n{len(failures)} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
