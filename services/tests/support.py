"""Shared test values: the environment the services would get from the root .env."""

from collections.abc import Mapping
from pathlib import Path

import yaml

from homeconfig import HomeConfig, load_config
from homeconfig.loader import DEFAULT_CONFIG_DIR

ENV = {
    "AGENT_TOKEN_DESKTOP": "t-desktop",
    "AGENT_TOKEN_SMARTPHONE": "t-smartphone",
    "AGENT_TOKEN_ROOT": "t-root",
    "AGENT_TOKEN_ROOM1": "t-room1",
    "AGENT_TOKEN_ROOM2": "t-room2",
    "AGENT_TOKEN_KITCHEN": "t-kitchen",
    "DASHBOARD_TOKEN": "t-dashboard",
    "HOME_USER_TOKEN": "t-user",
    "STUDIO_TOKEN": "t-studio",
    "RUNTIME_TOKEN": "t-runtime",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


ROOM1 = bearer("t-room1")
ROOM2 = bearer("t-room2")
HOME = bearer("t-root")
DESKTOP = bearer("t-desktop")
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
