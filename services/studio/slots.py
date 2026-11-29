"""The form the LLM fills. Every choice is an enum built from the catalogs (templates, spaces,
device kinds, the data sources, the fixed text settings), so the LLM cannot name a device, a tool,
a scope, a setting or a rule that does not exist: a source id it invents is dropped. The free text
is a short name, a description, a question with its options, a reason with the outside services it
names, and for an assistant agent a few one-line instructions; lengths are capped here and every
line goes through the harness (studio/harness.py)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, create_model

from homeconfig import HomeConfig
from studio.templates import SOURCES, TEMPLATES, TEXT_SETTINGS, WATCH_MAX, WATCH_MIN

Outcome = Literal["draft", "clarify", "unsupported"]
Line = Annotated[str, Field(max_length=200)]
OPTIONS_MAX, OPTION_LENGTH = 5, 40  # choices of a question; outside services named
TEXT_LENGTH = 200  # a question or a reason


def known_sources(value: Any) -> list[str]:
    """The LLM's source ids that exist (templates.SOURCES), each once; the rest are dropped."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v for v in value if isinstance(v, str) and v in SOURCES))


def minutes(value: Any) -> int | None:
    """How often an assistant checks by itself, in whole minutes between WATCH_MIN and WATCH_MAX
    (more often than WATCH_MIN is not possible: it becomes WATCH_MIN); None when not a number."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return min(max(n, WATCH_MIN), WATCH_MAX) if n > 0 else None


def _short_list(value: Any) -> list[str]:
    """At most OPTIONS_MAX distinct one-line texts of OPTION_LENGTH characters."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = " ".join(item.split())[:OPTION_LENGTH] if isinstance(item, str) else ""
        if text and text not in out:
            out.append(text)
    return out[:OPTIONS_MAX]


def _capped(size: int) -> Callable[[Any], Any]:
    def cap(value: Any) -> Any:
        return " ".join(value.split())[:size] if isinstance(value, str) else value

    return cap


SourceIds = Annotated[list[str], BeforeValidator(known_sources)]
Minutes = Annotated[int | None, BeforeValidator(minutes)]
ShortList = Annotated[list[str], BeforeValidator(_short_list)]
Text = Annotated[Line | None, BeforeValidator(_capped(TEXT_LENGTH))]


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
    sources = Literal[tuple(SOURCES)]  # type: ignore[valid-type]
    catalog = "; ".join(f"{s.id}: {s.meaning}" for s in SOURCES.values())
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
            Field(
                default=None,
                description=(
                    "routine_agent: its daily time, HH:MM (24h). assistant_agent, optional: a "
                    "daily time at which it checks by itself and messages the person"
                ),
            ),
        ),
        every=(
            Minutes,
            Field(
                default=None,
                description=(
                    "assistant_agent only, optional: check by itself every this many minutes "
                    f"({WATCH_MIN}-{WATCH_MAX}; '10분마다' 10, '매시간' 60) and message the person "
                    "when there is something worth telling; never together with `at`"
                ),
            ),
        ),
        command=(
            Literal["TURN_ON", "TURN_OFF"] | None,
            Field(default=None, description="routine_agent only: what to ask for the devices"),
        ),
        sources=(
            Annotated[list[sources], BeforeValidator(known_sources)],
            Field(
                default_factory=list,
                description=(
                    "assistant_agent only: the person's own data the agent must use, only from "
                    f"this list ({catalog}); empty when it needs none"
                ),
            ),
        ),
        question=(
            Text,
            Field(default=None, description="clarify: one short Korean question"),
        ),
        options=(
            ShortList,
            Field(
                default_factory=list,
                description=(
                    f"clarify: 2-{OPTIONS_MAX} short Korean choices the person can tap "
                    "(e.g. Gmail, Outlook, 네이버 메일)"
                ),
            ),
        ),
        outside=(
            ShortList,
            Field(
                default_factory=list,
                description=(
                    "unsupported: the services, data or actions the request needs that are not "
                    "in the sources list (e.g. Slack, Outlook, 웹 검색), by name"
                ),
            ),
        ),
        reason=(
            Text,
            Field(
                default=None,
                description="unsupported: a short Korean reason naming exactly what is missing",
            ),
        ),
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
    every: Minutes = None
    command: str | None = None
    sources: SourceIds = []
    question: Text = None
    options: ShortList = []
    outside: ShortList = []
    reason: Text = None
