"""Typed models for config/agents.yaml, devices.yaml and skills.yaml."""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Device id in Home Assistant's entity id format, e.g. input_boolean.living_light
EntityId = Annotated[str, Field(pattern=r"^[a-z_]+\.[a-z0-9_]+$")]
CallerId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=64)]
# What a device is, independent of the room: light, light_scene, ac, tv, sleep_mode ...
DeviceKind = Annotated[str, Field(pattern=r"^[a-z][a-z_]*$", max_length=32)]
# Context field shared by an agent, e.g. glucose_trend
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
# An input_select option, e.g. bright. It is also the SET value agents send (spec/home-a2a.md 3).
OptionName = Annotated[str, Field(pattern=r"^[a-z0-9_.-]{1,32}$")]
# YAML reads these as booleans, so they are never option names (docs/evening-scenario.md 2).
NOT_OPTION_NAMES = frozenset({"on", "off", "yes", "no", "true", "false"})
# An input_number limit or value: a finite number, never a boolean or a string.
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]


def on_step(value: float, start: float, step: float) -> bool:
    """`value` is `start` plus a whole number of `step`s (allowing for float rounding)."""
    steps = (value - start) / step
    return math.isclose(steps, round(steps), abs_tol=1e-9)


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- agents.yaml --------------------------------------------------------------


class Role(StrEnum):
    AGENT = "agent"  # an agent in ../agents: commands the devices it owns, reports events
    OPERATOR = "operator"  # dashboards (a read-only token): read, command nothing
    USER = "user"  # the home user on the Studio and Hub screens: creates and connects agents
    SERVICE = "service"  # a backend calling another one (Studio registers agents in the Hub)


class CallerEntry(_Cfg):
    token_env: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]*$")]
    url: str | None = None  # A2A base URL; the Agent Card is at <url>/.well-known/agent-card.json
    name: Annotated[str, Field(min_length=1, max_length=80)] | None = None  # shown on screens


class AgentsFile(_Cfg):
    agents: dict[CallerId, CallerEntry]
    operators: dict[CallerId, CallerEntry] = Field(default_factory=dict)
    users: dict[CallerId, CallerEntry] = Field(default_factory=dict)
    services: dict[CallerId, CallerEntry] = Field(default_factory=dict)


class Caller(_Cfg):
    id: str
    role: Role
    token: str
    url: str | None = None
    token_env: str | None = None  # the environment variable the token came from
    name: str | None = None  # agents: the name screens show (config/agents.yaml `name`)


# --- devices.yaml -------------------------------------------------------------


# Virtual devices the Gateway keeps (gateway/home.py), and the state each one starts in.
DOMAINS = ("input_boolean", "input_select", "input_number")


class Device(_Cfg):
    entity: EntityId
    space: str
    owner: str
    kind: DeviceKind | None = None  # what skills (skills.yaml) refer to
    name: str = ""  # shown on screens, e.g. "침실 조명"
    options: list[OptionName] | None = None  # input_select only; the first one is the initial state
    # input_number only, where min, max and step are required: the range, the step between the
    # values it takes, the value it starts at (default: min) and the unit screens show ("°C").
    min: Number | None = None
    max: Number | None = None
    step: Number | None = None
    initial: Number | None = None
    unit: Annotated[str, Field(min_length=1, max_length=16)] | None = None

    @field_validator("options", mode="before")
    @classmethod
    def _no_yaml_booleans(cls, value: Any) -> Any:
        if isinstance(value, list) and any(
            isinstance(o, bool) or (isinstance(o, str) and o in NOT_OPTION_NAMES) for o in value
        ):
            raise ValueError(
                "on, off, yes, no, true and false are booleans in YAML: name the option otherwise"
            )
        return value

    @model_validator(mode="after")
    def _initial_defaults_to_min(self) -> Device:
        if self.domain == "input_number" and self.initial is None:
            self.initial = self.min
        return self

    @property
    def initial_state(self) -> str:
        """The state the Gateway starts the device in, written as Home Assistant does: "off", the
        first option, or the number ("24.0")."""
        if self.domain == "input_number":
            return str(float(self.initial or 0))
        if self.options:
            return self.options[0]
        return "off"

    @property
    def domain(self) -> str:
        return self.entity.split(".", 1)[0]

    def value_problem(self, value: float) -> str | None:
        """Why this input_number cannot take `value` (a finite number), or None if it can."""
        if self.min is None or self.max is None or self.step is None or self.step <= 0:
            return f"{self.entity} has no range"
        if not self.min <= value <= self.max:
            return f"{value:g} is outside {self.min:g}..{self.max:g}"
        if not on_step(value, self.min, self.step):
            return f"{value:g} is not a step of {self.step:g} from {self.min:g}"
        return None


class DevicesFile(_Cfg):
    spaces: list[str] = Field(min_length=1)
    devices: list[Device]


# --- skills.yaml (the platform's built-in skills) -------------------------------
#
# A skill names device kinds, never entity ids, so one skill fits any room that has those kinds.
# Studio turns the chosen skills into the generated agent's rules, policies and energy saving for
# the devices of one space (studio/compile.py). The LLM only picks skills; it never writes rules.

Command = Literal["TURN_ON", "TURN_OFF", "SET"]


class SkillAction(_Cfg):
    kind: DeviceKind
    command: Command
    value: str | None = None  # SET only


class SkillRule(_Cfg):
    field: FieldName = Field(description="context field from a subscribed agent")
    equals: bool | str
    actions: list[SkillAction] = Field(min_length=1)


class SkillCondition(_Cfg):
    kind: DeviceKind
    state: str


class SkillDeny(_Cfg):
    kinds: list[DeviceKind] = Field(min_length=1)
    commands: list[Command] = Field(min_length=1)


class SkillPolicy(_Cfg):
    when: SkillCondition
    deny: SkillDeny
    reason_code: Annotated[str, Field(pattern=r"^[A-Z][A-Z_]*$")] = "SAFETY_POLICY"
    message: str


class Skill(_Cfg):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=40)]
    name: Annotated[str, Field(min_length=1, max_length=40)]
    description: Annotated[str, Field(min_length=1, max_length=200)]
    templates: list[str] = Field(min_length=1, description="Studio templates it can be added to")
    needs_all: list[DeviceKind] = Field(default_factory=list)
    needs_any: list[DeviceKind] = Field(default_factory=list)
    subscribes: dict[CallerId, list[FieldName]] = Field(default_factory=dict)
    rules: list[SkillRule] = Field(default_factory=list)
    policies: list[SkillPolicy] = Field(default_factory=list)
    energy_saving: list[SkillAction] = Field(default_factory=list)
    keywords: list[str] = Field(
        default_factory=list, description="words Studio's offline filler matches (no LLM)"
    )

    def kinds(self) -> set[str]:
        """Device kinds this skill acts on or reads."""
        found = {a.kind for r in self.rules for a in r.actions}
        found |= {k for p in self.policies for k in [p.when.kind, *p.deny.kinds]}
        found |= {a.kind for a in self.energy_saving}
        return found | set(self.needs_all) | set(self.needs_any)


class SkillsFile(_Cfg):
    skills: list[Skill] = Field(default_factory=list)
