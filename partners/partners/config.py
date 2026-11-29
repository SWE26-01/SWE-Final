"""Partner configuration: config.yaml (agents, devices, scenes, grants) plus the environment.

config.yaml mirrors docs/evening-scenario.md; the loader checks that it agrees with itself (every
step uses only devices the agent requests, with a value the device takes; every read names a field
another agent shares) so a typo fails at startup, not in the middle of a demo.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

HOME = Path(__file__).resolve().parent.parent  # partners/
CONFIG_PATH = HOME / "config.yaml"
FEED_PATH = HOME / "feeds" / "evening.yaml"

AGENT_IDS = ("workout", "diet", "health")
OPTION = re.compile(r"^[a-z0-9_.-]{1,32}$")
CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

Command = Literal["TURN_ON", "TURN_OFF", "SET"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Device(_Model):
    entity: str = Field(pattern=r"^input_(boolean|select|number)\.[a-z0-9_]+$")
    options: tuple[str, ...] | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None

    @property
    def domain(self) -> str:
        return self.entity.split(".", 1)[0]

    def problem(self, command: str, value: object) -> str | None:
        """Why `command value` is not a valid request for this device (spec §3), else None."""
        if self.domain == "input_boolean":
            ok = command in ("TURN_ON", "TURN_OFF") and value is None
            return None if ok else "input_boolean takes TURN_ON / TURN_OFF"
        if command != "SET":
            return f"{self.domain} takes SET"
        if self.domain == "input_select":
            ok = isinstance(value, str) and value in (self.options or ())
            return None if ok else "not an option"
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not number or not math.isfinite(value):
            return "not a finite number"
        if (self.min is not None and value < self.min) or (
            self.max is not None and value > self.max
        ):
            return "out of range"
        if (
            self.step
            and self.min is not None
            and not math.isclose(
                (value - self.min) / self.step, round((value - self.min) / self.step), abs_tol=1e-9
            )
        ):
            return "off step"
        return None


class Action(_Model):
    device: str  # short name in `devices`
    command: Command
    value: str | int | float | None = None


class Scene(_Model):
    at: str = Field(pattern=CLOCK.pattern)
    day: Literal[1, 2] = 1
    agents: tuple[str, ...]


class Skill(_Model):
    id: str
    name: str


class ProposalText(_Model):
    title: str = Field(max_length=60)
    steps: tuple[str, ...]
    step: str  # the device step it runs when accepted


class AgentConf(_Model):
    port: int
    display: str
    description: str
    skill: Skill
    fields: dict[str, tuple[str, ...] | Literal["int"]]
    initial: dict[str, str | int] = {}
    reads: tuple[str, ...] = ()
    requests: tuple[str, ...] = ()
    reset: tuple[Action, ...] = ()
    steps: dict[str, tuple[Action, ...]] = {}
    proposals: dict[str, ProposalText] = {}


class Config(_Model):
    subject: str
    context_ttl_sec: int = Field(gt=0)
    proposal_ttl_sec: int = Field(gt=0)
    devices: dict[str, Device]
    scenes: dict[str, Scene]
    agents: dict[str, AgentConf]

    @model_validator(mode="after")
    def _consistent(self) -> Config:
        if set(self.agents) != set(AGENT_IDS):
            raise ValueError(f"agents must be {AGENT_IDS}")
        for name, dev in self.devices.items():
            for option in dev.options or ():
                if not OPTION.match(option) or option in ("on", "off", "yes", "no"):
                    raise ValueError(f"{name}: bad option name {option!r}")
        for scene_id, scene in self.scenes.items():
            if not set(scene.agents) <= set(AGENT_IDS):
                raise ValueError(f"scene {scene_id}: unknown agent")
        for agent_id, agent in self.agents.items():
            self._check_agent(agent_id, agent)
        return self

    def _check_agent(self, agent_id: str, agent: AgentConf) -> None:
        unknown = [d for d in agent.requests if d not in self.devices]
        if unknown:
            raise ValueError(f"{agent_id}: unknown devices {unknown}")
        for field_name, values in agent.fields.items():
            initial = agent.initial.get(field_name)
            if initial is not None and values != "int" and initial not in values:
                raise ValueError(f"{agent_id}.{field_name}: initial {initial!r} not a value")
        for read in agent.reads:
            owner, _, field_name = read.partition(".")
            if owner == agent_id or field_name not in self.agents.get(owner, _EMPTY).fields:
                raise ValueError(f"{agent_id}: reads unknown field {read}")
        for label, actions in [("reset", agent.reset), *agent.steps.items()]:
            for a in actions:
                if a.device not in agent.requests:
                    raise ValueError(f"{agent_id}.{label}: {a.device} is not requested")
                problem = self.devices[a.device].problem(a.command, a.value)
                if problem:
                    raise ValueError(f"{agent_id}.{label}: {a.device} {problem}")
        for name, proposal in agent.proposals.items():
            if proposal.step not in agent.steps:
                raise ValueError(f"{agent_id}.proposals.{name}: unknown step {proposal.step}")

    def entity(self, device: str) -> str:
        return self.devices[device].entity


_EMPTY = AgentConf(port=0, display="", description="", skill=Skill(id="", name=""), fields={})


@cache
def load_config(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("PARTNERS_CONFIG") or CONFIG_PATH)
    with open(path, encoding="utf-8") as f:
        return Config.model_validate(yaml.safe_load(f))


@dataclass
class Settings:
    """One agent process: who it is, where everything is, and its switches."""

    agent_id: str
    config: Config
    public_url: str
    hub_url: str | None = None
    collector_url: str | None = None
    root_url: str = "http://127.0.0.1:19040/plugins/a2a"
    peers: dict[str, str] = field(default_factory=dict)  # agent id -> A2A base URL
    scenario_token: str | None = None
    llm: bool = True
    openrouter_key: str | None = None
    llm_model: str = "anthropic/claude-haiku-5.5"
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_timeout: float = 4.0
    feed_path: Path = FEED_PATH
    a2a_timeout: float = 10.0
    subscribe_on_connect: bool = True  # one background context.subscribe round after the handoff

    @property
    def agent(self) -> AgentConf:
        return self.config.agents[self.agent_id]

    @property
    def port(self) -> int:
        return self.agent.port

    @classmethod
    def from_env(cls, agent_id: str, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        config = load_config()
        if agent_id not in config.agents:
            raise ValueError(f"unknown agent {agent_id!r}; one of {AGENT_IDS}")

        def url(name: str, default: str | None = None) -> str | None:
            value = (env.get(name) or "").strip().rstrip("/")
            return value or default

        port = config.agents[agent_id].port
        return cls(
            agent_id=agent_id,
            config=config,
            public_url=url("PUBLIC_URL", f"http://127.0.0.1:{port}"),
            hub_url=url("HUB_URL"),
            collector_url=url("COLLECTOR_URL"),
            root_url=url("ROOT_URL", "http://127.0.0.1:19040/plugins/a2a"),
            peers={
                peer: url(f"{peer.upper()}_URL", f"http://127.0.0.1:{conf.port}")
                for peer, conf in config.agents.items()
                if peer != agent_id
            },
            scenario_token=env.get("SCENARIO_TOKEN") or None,
            llm=(env.get("PARTNER_LLM") or "on").strip().lower() not in ("off", "0", "false"),
            openrouter_key=env.get("OPENROUTER_API_KEY") or None,
            llm_model=env.get("PARTNER_LLM_MODEL") or "anthropic/claude-haiku-5.5",
            llm_base_url=url("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            feed_path=Path(env.get("PARTNERS_FEED") or FEED_PATH),
        )
