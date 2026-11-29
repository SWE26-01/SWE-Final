"""Shared test values: the environment the services would get from the root .env.

The home has one agent, LG Home Agent (`root`), which owns every device. Tests that need more
agents (the cloud agents of the evening scenario, room agents) add them to a temporary copy of
config/ with `config_with`; in the running home those agents connect through the Agent Hub.
"""

from collections.abc import Mapping
from pathlib import Path

import yaml

from homeconfig import HomeConfig, load_config
from homeconfig.loader import DEFAULT_CONFIG_DIR

ENV = {
    "AGENT_TOKEN_ROOT": "t-root",
    "DASHBOARD_TOKEN": "t-dashboard",
    "HOME_USER_TOKEN": "t-user",
    "STUDIO_TOKEN": "t-studio",
    "RUNTIME_TOKEN": "t-runtime",
}

# The cloud agents of docs/evening-scenario.md and their ports.
PARTNERS = {"workout": 9101, "diet": 9102, "health": 9103}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def token_of(agent_id: str) -> dict[str, str]:
    """The bearer header of an agent `config_with` added."""
    return bearer(f"t-{agent_id}")


HOME = bearer("t-root")  # LG Home Agent
DASHBOARD = bearer("t-dashboard")
USER = bearer("t-user")
STUDIO = bearer("t-studio")
RUNTIME = bearer("t-runtime")


def config_with(
    folder: Path,
    agents: Mapping[str, int] | None = None,
    owners: Mapping[str, str] | None = None,
    devices: list[dict] | None = None,
) -> HomeConfig:
    """The repo's config/ copied to `folder` and changed for one test: more `agents` (id -> port,
    token `t-<id>`), `owners` (entity -> agent) moving devices to them, and more `devices`."""
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        name: yaml.safe_load((DEFAULT_CONFIG_DIR / name).read_text())
        for name in ("agents.yaml", "devices.yaml", "skills.yaml")
    }
    env = dict(ENV)
    for agent_id, port in (agents or {}).items():
        token_env = "AGENT_TOKEN_" + agent_id.upper().replace("-", "_")
        url = f"http://127.0.0.1:{port}/plugins/a2a"
        files["agents.yaml"]["agents"][agent_id] = {"token_env": token_env, "url": url}
        env[token_env] = f"t-{agent_id}"
    for device in files["devices.yaml"]["devices"]:
        device["owner"] = (owners or {}).get(device["entity"], device["owner"])
    files["devices.yaml"]["devices"] += devices or []
    for name, data in files.items():
        (folder / name).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    return load_config(folder, env)
