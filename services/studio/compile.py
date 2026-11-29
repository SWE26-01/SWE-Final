"""Slots -> AgentSpec: the code half of "structure first, then fill in".

Studio makes two kinds of agents, and neither owns a device (LG Home Agent, `root`, owns them all):
- routine_agent: at a time of day it asks LG Home Agent to turn devices of one space on or off. The
  LLM picked the space, the on/off device kinds, the command and the time; the space's real devices
  and the `request:<entity>` permissions come from config/devices.yaml here.
- assistant_agent: a conversational helper. The LLM's one-line instructions go into its guide
  (AGENTS.md) after the harness checked every line. When the request asks for the person's own
  calendar, code (not the LLM) gives it the Google login setting and the read-only
  `google_calendar_events` tool; the LLM may only add text settings from a fixed list.
Nothing the LLM wrote reaches the files except through these lookups and checks."""

from __future__ import annotations

import re

from pydantic import BaseModel

from homeconfig import HomeConfig
from studio.harness import check_text
from studio.slots import Slots
from studio.templates import (
    CALENDAR_TOOL,
    GOOGLE_SETTING,
    KIND_NAMES,
    SPACE_NAMES,
    TEMPLATES,
    TEXT_SETTINGS,
)

ASSISTANT = "assistant_agent"
ROUTINE = "routine_agent"
COMMAND_WORDS = {"TURN_ON": "켜기", "TURN_OFF": "끄기"}


class AgentSpec(BaseModel):
    """A checked agent, ready to render (studio/render.py) and register in the Hub."""

    agent_id: str
    template: str
    role: str
    display_name: str
    description: str
    space: str | None = None
    permissions: list[str] = []  # request:<entity> grants a routine asks for; nothing else
    instructions: list[str] = []
    routine: dict | None = None  # routine_agent: {"at": "HH:MM", "requests": [{device, command}]}
    settings: list[dict] = []  # Hub settings_schema: the person fills these in when connecting
    tools: list[str] = []  # [CALENDAR_TOOL] for an assistant with the Google login, else none


# The person's own calendar or schedule ("내 구글 캘린더", "오늘 일정 알려 줘", "my calendar"):
# only then does an assistant get the Google login. Planning a workout ("운동 일정을 짜 줘") is not.
_CALENDAR = re.compile(
    r"(구글|google)\s*(의\s*)?(캘린더|calendar|일정|스케줄)"
    r"|캘린더|\bcalendar\b"
    r"|(내|제|나의|저의|오늘|내일|모레|이번\s*주|다음\s*주|주간)\s*(의\s*)?(일정|스케줄|약속)"
    r"|(일정|스케줄)\s*(을|를)?\s*(알려|브리핑|확인|읽어|보여|챙겨)"
    r"|\bmy\s+(schedule|agenda|appointments)\b",
    re.IGNORECASE,
)


def wants_calendar(request: str) -> bool:
    """Does the request ask for the person's own calendar? A deterministic rule on the request."""
    return bool(_CALENDAR.search(request))


def compile_routine(
    slots: Slots, config: HomeConfig, suffix: str
) -> tuple[AgentSpec | None, list[str]]:
    errors: list[str] = []
    if slots.space not in config.spaces:
        errors.append(f"space: choose one of {', '.join(config.spaces)}")
    if not slots.at:
        errors.append("at: the daily time, HH:MM")
    if not slots.devices:
        errors.append("devices: the device kinds to ask for")
    if not slots.display_name:
        errors.append("display_name: give the agent a short name")
    errors += check_text("display_name", slots.display_name)
    errors += check_text("description", slots.description)
    if errors:
        return None, errors
    where = SPACE_NAMES.get(slots.space, slots.space)
    targets = [d for d in config.devices_in(slots.space) if d.kind in slots.devices]
    missing = [k for k in slots.devices if k not in {d.kind for d in targets}]
    if missing:
        names = ", ".join(f"{KIND_NAMES.get(k, k)} ({k})" for k in missing)
        return None, [f"devices: {where} has no {names}"]
    # A routine only turns devices on or off (harness.check_agent); values are not its job.
    valued = list(dict.fromkeys(d.kind for d in targets if d.domain != "input_boolean"))
    if valued:
        names = ", ".join(f"{KIND_NAMES.get(k or '', k)} ({k})" for k in valued)
        return None, [f"devices: a routine only turns devices on or off, not {names}"]
    command = slots.command or "TURN_ON"
    requests = [{"device": d.entity, "command": command} for d in targets]
    kinds = ", ".join(dict.fromkeys(KIND_NAMES.get(d.kind or "", d.entity) for d in targets))
    template = TEMPLATES[ROUTINE]
    return AgentSpec(
        agent_id=f"routine-{suffix}",
        template=template.id,
        role=template.role,
        display_name=slots.display_name or "",
        description=slots.description or "",
        space=slots.space,
        permissions=[f"request:{r['device']}" for r in requests],
        instructions=[
            f"매일 {slots.at}에 LG Home Agent에게 {where} {kinds} "
            f"{COMMAND_WORDS[command]}를 부탁한다",
            "기기의 주인인 LG Home Agent가 정책을 확인하고 실행 여부를 정한다",
        ],
        routine={"at": slots.at, "requests": requests},
    ), []


def compile_assistant(
    slots: Slots, suffix: str, request: str = ""
) -> tuple[AgentSpec | None, list[str]]:
    errors: list[str] = []
    if not slots.display_name:
        errors.append("display_name: give the agent a short name")
    lines = [line.strip() for line in slots.instructions if line and line.strip()]
    if len(lines) < 2:
        errors.append("instructions: write 3-10 short lines on how the agent helps")
    errors += check_text("display_name", slots.display_name)
    errors += check_text("description", slots.description)
    for i, line in enumerate(lines):
        errors += check_text(f"instructions[{i}]", line)
    if errors:
        return None, errors
    calendar = wants_calendar(request)
    settings = [dict(GOOGLE_SETTING)] if calendar else []
    settings += [dict(TEXT_SETTINGS[s]) for s in dict.fromkeys(slots.settings)]
    template = TEMPLATES[ASSISTANT]
    return AgentSpec(
        agent_id=f"assistant-{suffix}",
        template=template.id,
        role=template.role,
        display_name=slots.display_name or "",
        description=slots.description or "",
        instructions=lines,
        settings=settings,
        tools=[CALENDAR_TOOL] if calendar else [],
    ), []


def compile_spec(
    slots: Slots, config: HomeConfig, suffix: str, request: str = ""
) -> tuple[AgentSpec | None, list[str]]:
    """The spec, or the problems to send back to the LLM (and to show the user). `request` is the
    person's own text, for the rules code applies itself (the Google calendar)."""
    if slots.template == ASSISTANT:
        return compile_assistant(slots, suffix, request)
    if slots.template == ROUTINE:
        return compile_routine(slots, config, suffix)
    return None, [f"template: choose one of {', '.join(TEMPLATES)}"]


def summarize(spec: AgentSpec) -> list[str]:
    """What the agent will do, in plain Korean, for the user's review. Written by code from the
    spec, so it always matches what will run."""
    if spec.template == ROUTINE:
        return [
            *spec.instructions,
            "기기를 직접 움직이지 않아요. 연결할 때 'LG Home Agent에게 요청' 권한만 승인해요",
            "승인하면 바로 배포되고, Hub에서 추가하면 일을 시작해요. "
            "Agent Cloud에서 '지금 실행'으로 바로 시험해 볼 수 있어요",
        ]
    lines = [
        "대화형 에이전트예요. Hub에서 추가한 뒤 '대화' 탭에서 이야기해요",
        *[f"지침: {line}" for line in spec.instructions],
        "집의 기기는 맡지 않고, 다른 에이전트의 정보도 읽지 않아요",
    ]
    if CALENDAR_TOOL in spec.tools:
        lines.append(
            "Google 계정을 연결하면 내 일정(시간과 제목)을 읽기 전용으로 봐요. "
            "일정은 나와의 대화에만 쓰이고 다른 에이전트나 기록으로 가지 않아요"
        )
    asked = [s["label"] for s in spec.settings if s["type"] != "oauth"]
    if asked:
        lines.append(f"추가할 때 입력하는 설정: {', '.join(asked)} (나중에 바꿀 수 있어요)")
    lines.append(
        "셸, 파일, 웹 도구는 없어요. 인터넷 검색 없이 알고 있는 지식으로 답하고, "
        "확실하지 않으면 그렇다고 말해요"
    )
    return lines


class Picks(BaseModel):
    """The room the user picked on screen. Applied by code after the filler, so the LLM cannot
    change it; compile and the harness still check it like any slot."""

    space: str | None = None

    def hint(self) -> str:
        """Told to the filler with the request (built from catalog values, never user text)."""
        if not self.space:
            return ""
        where = SPACE_NAMES.get(self.space, self.space)
        return f"\n\n(공간: {where} ({self.space}). 이 선택은 그대로 쓴다.)"


def apply_picks(slots: Slots, picks: Picks) -> Slots:
    """A picked room replaces the filler's in a routine draft (an assistant has no room)."""
    if picks.space is None or slots.outcome != "draft" or slots.template != ROUTINE:
        return slots
    return slots.model_copy(update={"space": picks.space})
