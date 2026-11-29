"""Load and cross-check config/*.yaml plus the secrets they name in the environment.

Every service (Gateway, Event Collector, Agent Hub, Studio) reads configuration only through
`load_config()`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, ValidationError

from homeconfig.models import (
    DOMAINS,
    AgentsFile,
    Caller,
    Device,
    DevicesFile,
    Role,
    Skill,
    SkillsFile,
)
from homeconfig.scenarios import Scenario

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

M = TypeVar("M", bound=BaseModel)


class ConfigError(Exception):
    """Raised with every problem found, one per line."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("invalid config:\n- " + "\n- ".join(problems))


@dataclass(frozen=True)
class HomeConfig:
    callers: dict[str, Caller]
    devices: dict[str, Device]  # entity id -> device
    spaces: list[str]
    skills: dict[str, Skill]  # skill id -> built-in skill (config/skills.yaml, optional)
    cors_origins: list[str]  # env CORS_ORIGINS: browser origins allowed to read directly
    # Problems with optional callers (users, services). They never stop the Gateway or the
    # Collector; the Hub and Studio report them.
    optional_problems: list[str]
    _by_token: dict[str, str] = field(repr=False)
    # Timelines the Agent Hub's scenario runner plays (config/scenarios/<id>.yaml), by id.
    scenarios: dict[str, Scenario] = field(default_factory=dict)

    def caller_by_token(self, token: str) -> Caller | None:
        caller_id = self._by_token.get(token)
        return None if caller_id is None else self.callers[caller_id]

    def agents(self) -> list[Caller]:
        return [c for c in self.callers.values() if c.role is Role.AGENT]

    def owner_of(self, entity: str) -> str | None:
        device = self.devices.get(entity)
        return None if device is None else device.owner

    def owned_by(self, agent_id: str) -> list[str]:
        return [d.entity for d in self.devices.values() if d.owner == agent_id]

    def devices_in(self, space: str) -> list[Device]:
        return [d for d in self.devices.values() if d.space == space]


def _on_host(url: str | None, host: str | None) -> str | None:
    """Point a loopback agent URL at `host` (env AGENTS_HOST). A service in Docker reaches
    agents running on the machine through e.g. host.docker.internal, not 127.0.0.1."""
    if not url or not host:
        return url
    parts = urlsplit(url)
    if parts.hostname not in ("127.0.0.1", "localhost"):
        return url
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit(parts._replace(netloc=netloc))


def _read(path: Path, model: type[M], problems: list[str]) -> M | None:
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        problems.append(f"{path.name}: {e}")
        return None
    try:
        return model.model_validate(raw)
    except ValidationError as e:
        for err in e.errors():
            loc = ".".join(str(p) for p in err["loc"])
            problems.append(f"{path.name}: {loc}: {err['msg']}")
        return None


_NUMBER_FIELDS = ("min", "max", "step", "initial", "unit")


def _number_problems(d: Device) -> list[str]:
    """An input_number needs min < max and a step > 0, and starts on one of its values; no other
    device has these fields."""
    if d.domain != "input_number":
        found = ", ".join(f for f in _NUMBER_FIELDS if getattr(d, f) is not None)
        if not found:
            return []
        return [f"min, max, step, initial and unit are for input_number only (it has {found})"]
    low, high, step = d.min, d.max, d.step
    if low is None or high is None or step is None:
        missing = [f for f in ("min", "max", "step") if getattr(d, f) is None]
        return [f"input_number needs {', '.join(missing)}"]
    problems = []
    if low >= high:
        problems.append(f"min {low:g} must be less than max {high:g}")
    if step <= 0:
        problems.append(f"step {step:g} must be greater than 0")
    if not problems and d.initial is not None:
        problem = d.value_problem(d.initial)
        if problem:
            problems.append(f"initial {problem}")
    return problems


_ARTICLE = {
    Role.AGENT: "an agent",
    Role.OPERATOR: "an operator",
    Role.USER: "a user",
    Role.SERVICE: "a service",
}
# Without their token only one feature stays off (Studio/Hub writes).
_OPTIONAL = {Role.USER, Role.SERVICE}


def load_config(
    config_dir: Path | str | None = None, env: Mapping[str, str] | None = None
) -> HomeConfig:
    """Read agents.yaml, devices.yaml and (if present) skills.yaml and scenarios/*.yaml from
    `config_dir`, resolve tokens from `env` (default: the process environment) and check everything.
    Raises ConfigError."""
    base = Path(config_dir) if config_dir is not None else DEFAULT_CONFIG_DIR
    env = os.environ if env is None else env
    problems: list[str] = []
    agents_f = _read(base / "agents.yaml", AgentsFile, problems)
    devices_f = _read(base / "devices.yaml", DevicesFile, problems)
    skills_path = base / "skills.yaml"
    skills_f = _read(skills_path, SkillsFile, problems) if skills_path.exists() else SkillsFile()
    if agents_f is None or devices_f is None or skills_f is None:
        raise ConfigError(problems)

    callers: dict[str, Caller] = {}
    roles: dict[str, Role] = {}
    by_token: dict[str, str] = {}
    optional_problems: list[str] = []
    entries = [(Role.AGENT, i, e) for i, e in agents_f.agents.items()]
    entries += [(Role.OPERATOR, i, e) for i, e in agents_f.operators.items()]
    entries += [(Role.USER, i, e) for i, e in agents_f.users.items()]
    entries += [(Role.SERVICE, i, e) for i, e in agents_f.services.items()]
    for role, caller_id, entry in entries:
        if caller_id in roles:
            first = _ARTICLE[roles[caller_id]]
            problems.append(f"{caller_id!r} is listed as both {first} and {_ARTICLE[role]}")
            continue
        roles[caller_id] = role
        # Optional roles: without a usable token only their feature stays off.
        found = optional_problems if role in _OPTIONAL else problems
        token = env.get(entry.token_env, "")
        if not token:
            found.append(f"{caller_id}: environment variable {entry.token_env} is not set")
            continue
        if token in by_token:
            found.append(f"{caller_id}: same token as {by_token[token]!r}")
            continue
        url = _on_host(entry.url, env.get("AGENTS_HOST") or None)
        callers[caller_id] = Caller(
            id=caller_id,
            role=role,
            token=token,
            url=url,
            token_env=entry.token_env,
            name=entry.name,
        )
        by_token[token] = caller_id

    devices: dict[str, Device] = {}
    for d in devices_f.devices:
        if d.entity in devices:
            problems.append(f"duplicate device {d.entity!r}")
        if d.space not in devices_f.spaces:
            problems.append(f"device {d.entity!r}: unknown space {d.space!r}")
        if d.owner not in agents_f.agents:
            problems.append(f"device {d.entity!r}: owner {d.owner!r} is not an agent")
        if d.domain not in DOMAINS:
            problems.append(f"device {d.entity!r}: the Gateway keeps only {', '.join(DOMAINS)}")
        if (d.domain == "input_select") != bool(d.options):
            problems.append(f"device {d.entity!r}: options are for (and required by) input_select")
        elif d.options and len(set(d.options)) != len(d.options):
            problems.append(f"device {d.entity!r}: options must be unique")
        problems += [f"device {d.entity!r}: {p}" for p in _number_problems(d)]
        devices[d.entity] = d

    skills: dict[str, Skill] = {}
    for s in skills_f.skills:
        if s.id in skills:
            problems.append(f"duplicate skill {s.id!r}")
        for peer in s.subscribes:
            if peer not in agents_f.agents:
                problems.append(f"skill {s.id!r}: subscribes to {peer!r}, which is not an agent")
        skills[s.id] = s

    scenarios: dict[str, Scenario] = {}
    for path in sorted((base / "scenarios").glob("*.yaml")):
        scenario = _read(path, Scenario, problems)
        if scenario is None:
            continue
        if scenario.id != path.stem:
            problems.append(f"{path.name}: id {scenario.id!r} must match the file name")
        if scenario.home not in agents_f.agents:
            problems.append(f"{path.name}: home {scenario.home!r} is not an agent")
        scenarios[scenario.id] = scenario

    cors_origins = [o.strip() for o in env.get("CORS_ORIGINS", "").split(",") if o.strip()]
    for origin in cors_origins:
        if not re.fullmatch(r"https?://[^/\s]+", origin):
            problems.append(f"CORS_ORIGINS: {origin!r} is not an origin like http://localhost:5173")

    if problems:
        raise ConfigError(problems)
    return HomeConfig(
        callers=callers,
        devices=devices,
        spaces=list(devices_f.spaces),
        skills=skills,
        cors_origins=cors_origins,
        optional_problems=optional_problems,
        _by_token=by_token,
        scenarios=scenarios,
    )
