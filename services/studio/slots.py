"""The form the LLM fills. Every choice is an enum built from the catalogs (templates, spaces,
device kinds, the fixed text settings), so the LLM cannot name a device, a tool, a setting or a rule
that does not exist. The free text is a short name, a description, a question or reason, and for an
assistant agent a few one-line instructions; every line goes through the harness
(studio/harness.py)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from homeconfig import HomeConfig
from studio.templates import TEMPLATES, TEXT_SETTINGS

Outcome = Literal["draft", "clarify", "unsupported"]
Line = Annotated[str, Field(max_length=200)]


def device_kinds(config: HomeConfig) -> list[str]:
    return sorted({d.kind for d in config.devices.values() if d.kind})


def switch_kinds(config: HomeConfig, space: str | None = None) -> list[str]:
    """Kinds of the devices that turn on and off (input_boolean), the only ones a routine asks
    for; in `space`, or anywhere."""
    devices = config.devices_in(space) if space else config.devices.values()
    return sorted({d.kind for d in devices if d.kind and d.domain == "input_boolean"})


def slot_model(config: HomeConfig) -> type[BaseModel]:
    if not config.devices:
        raise ValueError("no devices in config/devices.yaml: routines have nothing to ask for")
    templates = Literal[tuple(TEMPLATES)]  # type: ignore[valid-type]
    spaces = Literal[tuple(config.spaces)]  # type: ignore[valid-type]
    kinds = Literal[tuple(device_kinds(config))]  # type: ignore[valid-type]
    settings = Literal[tuple(TEXT_SETTINGS)]  # type: ignore[valid-type]
    return create_model(
        "AgentSlots",
        __config__=ConfigDict(extra="forbid"),
        __doc__="Choices for one agent. Studio's code builds the agent from them.",
        outcome=(
            Outcome,
            Field(description="draft: buildable; clarify: ask the user; unsupported: refuse"),
        ),
        template=(templates | None, Field(default=None, description="agent template id")),
        display_name=(
            Annotated[str, Field(max_length=40)] | None,
            Field(default=None, description="short Korean name for the agent"),
        ),
        description=(
            Line | None,
            Field(default=None, description="one Korean sentence: what the agent does"),
        ),
        space=(
            spaces | None,
            Field(default=None, description="routine_agent only: the room of its devices"),
        ),
        devices=(
            list[kinds],
            Field(
                default_factory=list,
                max_length=10,
                description="routine_agent only: the on/off device kinds the user named",
            ),
        ),
        instructions=(
            list[Line],
            Field(
                default_factory=list,
                max_length=10,
                description="assistant_agent only: 3-10 short Korean lines on how the agent helps",
            ),
        ),
        settings=(
            list[settings],
            Field(
                default_factory=list,
                max_length=len(TEXT_SETTINGS),
                description=(
                    "assistant_agent only, optional: what the person fills in when installing it "
                    "(nickname: how to address them, goal: what they want to achieve)"
                ),
            ),
        ),
        at=(
            Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] | None,
            Field(default=None, description="routine_agent only: daily time, HH:MM (24h)"),
        ),
        command=(
            Literal["TURN_ON", "TURN_OFF"] | None,
            Field(default=None, description="routine_agent only: what to ask for the devices"),
        ),
        question=(Line | None, Field(default=None, description="Korean question (clarify)")),
        reason=(Line | None, Field(default=None, description="Korean reason (unsupported)")),
    )


class Slots(BaseModel):
    """Static view of `slot_model(...)` instances, for type checkers and tests."""

    model_config = ConfigDict(extra="forbid")
    outcome: Outcome
    template: str | None = None
    display_name: str | None = None
    description: str | None = None
    space: str | None = None
    devices: list[str] = []
    instructions: list[str] = []
    settings: list[str] = []
    at: str | None = None
    command: str | None = None
    question: str | None = None
    reason: str | None = None
