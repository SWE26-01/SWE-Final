"""Slots -> AgentSpec: the code half of "structure first, then fill in".

Studio makes two kinds of agents, and neither owns a device (LG Home Agent, `root`, owns them all):
- routine_agent: at a time of day it asks LG Home Agent to turn devices of one space on or off. The
  LLM picked the space, the on/off device kinds, the command and the time; the space's real devices
  and the `request:<entity>` permissions come from config/devices.yaml here.
- assistant_agent: a conversational helper. The LLM's one-line instructions go into its guide
  (AGENTS.md) after the harness checked every line. The LLM decides which data sources it needs,
  only by id from the fixed list (templates.SOURCES: reading the person's Google calendar, making
  events in it, reading their Gmail, web search, reading a web page; slots.py
  drops any other id). Code maps them: one Google login setting with exactly the Google ones'
  scopes, their tools, the draft's `needs`, the summary and the guide's rules. With `every`
  (minutes) or `at` (a daily time) it also checks by itself on that schedule (`watch`) and gets
  notify_user and save_note for it. The LLM may only add text settings from a fixed list.
Whether to ask first (`clarify` with `options`) or refuse (`unsupported`: an outside service it
names in `outside`) is the LLM's decision too, made in main.py's pipeline before anything compiles.
Nothing the LLM wrote reaches the files except through these lookups and checks."""

from __future__ import annotations

from pydantic import BaseModel

from homeconfig import HomeConfig
from studio.harness import check_text
from studio.slots import Slots
from studio.templates import (
    KIND_NAMES,
    NOTE_TOOL,
    NOTIFY_TOOL,
    SOURCES,
    SPACE_NAMES,
    TEMPLATES,
    TEXT_SETTINGS,
    WATCH_TOOLS,
    Source,
    chosen,
    google_setting,
    other_sources,
    rights,
    sources_of,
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
    tools: list[
        str
    ] = []  # an assistant's data sources' tools (templates.SOURCES), then WATCH_TOOLS
    sources: list[str] = []  # an assistant's sources without a Google login (web search, pages)
    # an assistant that checks by itself: {"every_minutes": N} or {"at": "HH:MM"} (Asia/Seoul)
    watch: dict | None = None
    # the schedule the request asked for while scheduled checks are off (SCHEDULED_CHECKS): it
    # only answers when asked, and its summary says so
    watch_off: dict | None = None


def data_sources(slots: Slots) -> list[Source]:
    """The data sources the LLM picked, as code knows them (unknown ids never got this far)."""
    return chosen(SOURCES[s] for s in slots.sources if s in SOURCES)


def needs_of(spec: dict | None) -> list[dict]:
    """What has to be there before the agent works (DraftOut.needs): the person's Google login,
    one entry per Google data source. Web search and reading pages need nothing (OpenRouter)."""
    return login_needs((spec or {}).get("settings") or [])


def login_needs(settings: list[dict]) -> list[dict]:
    """The Google login part of `needs_of`: one entry per data source, with its scope and why."""
    google = next((s for s in settings if s.get("type") == "oauth"), None)
    if google is None or google.get("provider") != "google":
        return []
    return [
        {
            "kind": "login",
            "provider": "google",
            "service": source.service,
            "scopes": [source.scope],
            "why": source.why,
        }
        for source in sources_of(google)
    ]


def spec_sources(spec: AgentSpec) -> list[Source]:
    """The agent's data sources: those of its Google login, then the others it names."""
    google = next((s for s in spec.settings if s.get("type") == "oauth"), None)
    return chosen(
        [*(sources_of(google) if google is not None else []), *other_sources(spec.sources)]
    )


def source_tools(sources: list[Source], watch: dict | None) -> list[str]:
    """Exactly the tools of these sources (SOURCES order), then the scheduled ones."""
    return [t for s in chosen(sources) for t in s.tool_names] + (list(WATCH_TOOLS) if watch else [])


def watch_words(watch: dict | None) -> str:
    """ "10분마다", "2시간마다", "매일 08:00에": when an assistant checks by itself."""
    if not watch:
        return ""
    if watch.get("at"):
        return f"매일 {watch['at']}에"
    n = int(watch.get("every_minutes") or 0)
    return f"{n // 60}시간마다" if n >= 60 and n % 60 == 0 else f"{n}분마다"


def outdated(spec: AgentSpec) -> bool:
    """A draft compiled before data sources: its Google login names no scopes."""
    return any(s.get("type") == "oauth" and "scopes" not in s for s in spec.settings)


def decision_problems(slots: Slots) -> list[str]:
    """The LLM's own words on a decision (its question and choices, its reason and the outside
    services it names) through the harness, like every free-text slot."""
    problems = check_text("question", slots.question) + check_text("reason", slots.reason)
    for i, option in enumerate(slots.options):
        problems += check_text(f"options[{i}]", option)
    for i, name in enumerate(slots.outside):
        problems += check_text(f"outside[{i}]", name)
    return problems


def answer_hint(question: str | None) -> str:
    """Told to the filler after the request when the person answered Studio's question (the
    request's last line): the question was the LLM's own, checked by the harness."""
    if not question:
        return ""
    return f"\n\n(Studio가 물은 질문: {question} 요청의 마지막 줄이 그 질문에 대한 답이에요.)"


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
    slots: Slots, suffix: str, schedules: bool = False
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
    sources = data_sources(slots)
    google = [s for s in sources if s.provider == "google"]
    settings = [google_setting(google)] if google else []
    settings += [dict(TEXT_SETTINGS[s]) for s in dict.fromkeys(slots.settings)]
    # Its own schedule: every N minutes, else a daily time (the LLM sets one of them). Scheduled
    # checks cost an LLM call each time: they run only when the platform turned them on.
    asked = (
        {"every_minutes": slots.every} if slots.every else {"at": slots.at} if slots.at else None
    )
    watch = asked if schedules else None
    template = TEMPLATES[ASSISTANT]
    return AgentSpec(
        agent_id=f"assistant-{suffix}",
        template=template.id,
        role=template.role,
        display_name=slots.display_name or "",
        description=slots.description or "",
        instructions=lines,
        settings=settings,
        tools=source_tools(sources, watch),
        sources=[s.id for s in sources if s.provider != "google"],
        watch=watch,
        watch_off=None if schedules else asked,
    ), []


def compile_spec(
    slots: Slots, config: HomeConfig, suffix: str, schedules: bool = False
) -> tuple[AgentSpec | None, list[str]]:
    """The spec, or the problems to send back to the LLM (and to show the user). `schedules`:
    an assistant may check by itself on a schedule (SCHEDULED_CHECKS=on)."""
    if slots.template == ASSISTANT:
        return compile_assistant(slots, suffix, schedules)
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
    sources = spec_sources(spec)
    google = [s for s in sources if s.provider == "google"]
    for source in sources:
        lines += source.summary
    if spec.watch:
        lines.append(
            f"{watch_words(spec.watch)} 스스로 확인하고, 알려 줄 만한 게 있으면 스마트홈 앱 "
            "채팅으로 알려 줘요. 지난번에 본 것은 메모로 남겨 다음 확인 때 비교해요"
        )
    elif spec.watch_off:
        lines.append(
            f"{watch_words(spec.watch_off)} 스스로 확인하는 기능은 지금 꺼져 있어요. 물어볼 때 "
            "찾아서 알려 줘요"
        )
    if google:
        lines.append(f"추가할 때 Google 계정으로 로그인해요 ({rights(google)} 권한)")
    asked = [s["label"] for s in spec.settings if s["type"] != "oauth"]
    if asked:
        lines.append(f"추가할 때 입력하는 설정: {', '.join(asked)} (나중에 바꿀 수 있어요)")
    if sources:  # exactly the tools it has
        named = [pair for s in sources for pair in s.tools] + (
            [(NOTIFY_TOOL, "채팅으로 알리기"), (NOTE_TOOL, "메모 남기기")] if spec.watch else []
        )
        tools = ", ".join(f"{name}({what})" for name, what in named)
        # Read-only unless a source changes something or it messages its person on a schedule.
        kind = "" if spec.watch or any(s.right for s in sources) else "읽기 전용인 "
        web = any(s.provider != "google" for s in sources)
        lines.append(
            f"쓸 수 있는 도구는 {kind}{tools}뿐이에요. "
            f"셸, 파일{'' if web else ', 웹'} 도구는 없어요"
        )
    else:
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
