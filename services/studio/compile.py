"""Slots -> AgentSpec: the code half of "structure first, then fill in".

Studio makes two kinds of agents, and neither owns a device (LG Home Agent, `root`, owns them all):
- routine_agent: at a time of day it asks LG Home Agent to turn devices of one space on or off. The
  LLM picked the space, the on/off device kinds, the command and the time; the space's real devices
  and the `request:<entity>` permissions come from config/devices.yaml here.
- assistant_agent: a conversational helper. The LLM's one-line instructions go into its guide
  (AGENTS.md) after the harness checked every line. Its data sources (templates.SOURCES: the
  person's own Google calendar, their Gmail) come from code rules on the request, never from the
  LLM: each gives it the Google login setting with the source's read-only scope and the source's
  read-only tools. The LLM may only add text settings from a fixed list.
Before any LLM call, `gate` applies the rules that need no LLM: which mail service (only Gmail
connects), and a request that needs an outside service Studio cannot connect (or would send or
delete mail) is `unsupported`, so no assistant ever pretends to read data it cannot reach.
Nothing the LLM wrote reaches the files except through these lookups and checks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel

from homeconfig import HomeConfig
from studio.harness import check_text
from studio.slots import Slots
from studio.templates import (
    CALENDAR,
    GMAIL_ONLY_REASON,
    GOOGLE_CALENDAR_ONLY_REASON,
    KIND_NAMES,
    MAIL,
    MAIL_OPTIONS,
    MAIL_QUESTION,
    MAIL_READ_ONLY_REASON,
    SOURCES,
    SPACE_NAMES,
    TEMPLATES,
    TEXT_SETTINGS,
    Source,
    chosen,
    google_setting,
    outside_reason,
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
    tools: list[str] = []  # an assistant's data sources' read-only tools (templates.SOURCES)


# --- data sources: rules on the person's own words, never the LLM's ---------------------------

# The person's own calendar or schedule ("내 구글 캘린더", "오늘 일정 알려 줘", "my calendar"):
# only then does an assistant get the calendar. Planning a workout ("운동 일정을 짜 줘") is not.
_CALENDAR = re.compile(
    r"(구글|google)\s*(의\s*)?(캘린더|calendar|일정|스케줄)"
    r"|캘린더|\bcalendar\b"
    r"|(내|제|나의|저의|오늘|내일|모레|이번\s*주|다음\s*주|주간)\s*(의\s*)?(일정|스케줄|약속)"
    r"|(일정|스케줄)\s*(을|를)?\s*(알려|브리핑|확인|읽어|보여|챙겨)"
    r"|\bmy\s+(schedule|agenda|appointments)\b",
    re.IGNORECASE,
)
# The person's own mailbox ("최근 메일을 확인", "받은편지함", "check my email"), or a mail service
# named. Writing mail as a topic ("이메일 쓰는 법", "업무 메일 작성", "write an email") is not.
_MAIL = re.compile(
    r"메일함|편지함|받은\s*편지|\binbox\b|\bmailbox\b"
    r"|(?:내|제|나의|저의|최근|요즘|새로\s*온|새로\s*들어온|새|안\s*읽은|읽지\s*않은|받은|들어온"
    r"|도착한|오늘|어제|이번\s*주|지난\s*주|중요한|최신|밀린|쌓인)\s*(?:의\s*)?(?:이)?메일"
    r"|메일\s*(?:을|를|이|도|들|만|에서|좀)?\s*(?:좀\s*)?(?:확인|체크|읽|요약|정리|분류|찾|검색"
    r"|보여|살펴|훑|브리핑|모니터|감시|알려)"
    r"|메일(?:로|에서)\s*(?:받은|온|들어온)|메일\s*(?:비서|관리|에이전트)"
    r"|\b(?:my|recent|unread|latest|incoming|received)\s+(?:e-?)?mails?\b"
    r"|\b(?:read|check|summari[sz]e|search|scan|go\s+through|triage|sort|monitor)\s+"
    r"(?:(?:my|the|recent|new|unread|latest|incoming|all)\s+)*(?:e-?)?mails?\b",
    re.IGNORECASE,
)
_GMAIL = re.compile(
    r"gmail|지메일|g\s*메일|구글\s*(?:계정\s*)?(?:의\s*)?(?:이)?메일|google\s*mail", re.IGNORECASE
)
# Mail services Studio cannot connect (yet): only Gmail is.
_OTHER_MAIL = re.compile(
    r"outlook|아웃룩|hotmail|핫메일|네이버\s*(?:의\s*)?(?:이)?메일|naver\s*mail|다음메일|한메일"
    r"|hanmail|daum\s*mail|카카오\s*(?:의\s*)?메일|kakao\s*mail|yahoo\s*mail|야후\s*메일"
    r"|icloud\s*mail|아이클라우드\s*메일|네이트\s*메일|nate\s*mail",
    re.IGNORECASE,
)
# Calendars Studio cannot connect (yet): only the Google calendar is.
_OTHER_CALENDAR = re.compile(
    r"(?:outlook|아웃룩|네이버|naver|애플|apple|icloud|아이클라우드|삼성|samsung|카카오|kakao|톡"
    r"|네이트)\s*(?:의\s*)?(?:캘린더|calendar)",
    re.IGNORECASE,
)
# Sending, deleting or changing mail: the Gmail tools only read.
_MAIL_WRITE = re.compile(
    r"메일\s*(?:을|를|로|도|들)?\s*(?:대신\s*)?(?:보내|발송|전송|삭제|지워|지우)|메일로\s*알려"
    r"|답장\s*(?:을|도)?\s*(?:대신\s*)?(?:보내|발송)"
    r"|\b(?:send|reply\s+to|forward|delete|archive|trash)\s+(?:(?:an?|the|my|all)\s+)?"
    r"(?:e-?)?mails?\b",
    re.IGNORECASE,
)
# Outside services an agent would need but Studio cannot connect (yet). Apps by name (not as a
# style: "카톡 말투로" is fine); live data only when the request asks to read it ("TV 켜서 뉴스
# 틀어 줘" is a routine, "오늘 뉴스 요약해 줘" needs the news).
_STYLE = r"(?!\s*(?:말투|스타일|처럼|느낌|같이|같은|투로))"
_READ = (
    r"\s*(?:을|를|이|가|도|에서|에|의)?\s*(?:좀\s*)?"
    r"(?:알려|확인|요약|정리|읽|찾|모아|검색|보여|브리핑|체크|분석|맞춰|따라|보고)"
)
OUTSIDE: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in [
        ("Slack", rf"(?:slack|슬랙){_STYLE}"),
        ("카카오톡", rf"(?:카카오\s*톡|카톡|kakao\s*talk){_STYLE}"),
        ("Notion", rf"(?:notion|노션){_STYLE}"),
        ("Google Drive", r"google\s*(?:drive|docs|sheets)|구글\s*(?:드라이브|문서|시트|독스)"),
        ("Dropbox", r"dropbox|드롭박스"),
        ("OneDrive", r"one\s*drive|원드라이브"),
        ("Evernote", r"evernote|에버노트"),
        ("텔레그램", rf"(?:telegram|텔레그램){_STYLE}"),
        ("디스코드", rf"(?:discord|디스코드){_STYLE}"),
        ("Microsoft Teams", r"(?:ms|microsoft)\s*teams|팀즈"),
        ("GitHub", r"github|깃허브|깃헙"),
        ("Jira", r"\bjira\b"),
        ("YouTube", r"youtube|유튜브"),
        ("Instagram", rf"(?:instagram|인스타그램|인스타){_STYLE}"),
        ("Facebook", r"facebook|페이스북"),
        ("트위터", r"twitter|트위터"),
        (
            "SMS 문자",
            r"\bsms\b|\bmms\b|문자\s*메시지|받은\s*문자"
            r"|문자\s*(?:를|을|로|도)?\s*(?:보내|받|확인|읽|알려)|text\s+messages?",
        ),
        (
            "웹 검색",
            r"(?:웹|인터넷)\s*검색|(?:웹|인터넷)에서\s*(?:찾|검색)|구글링|(?:구글|네이버)\s*검색"
            r"|검색\s*엔진|web\s*search|search\s+the\s+(?:web|internet)|google\s+search"
            r"|browse\s+the\s+web",
        ),
        (
            "뉴스",
            rf"뉴스(?!레터){_READ}|(?:최신|오늘|어제|실시간|주요|속보)\s*뉴스(?!레터)|\bnews\b",
        ),
        ("날씨", rf"날씨{_READ}|(?:일기|기상)\s*예보|미세\s*먼지|\bweather\b"),
        (
            "주가·환율",
            r"(?<![가-힣])주가(?=\s*(?:를|을|가|정보|알려|확인|변동|흐름|추이))"
            r"|(?:주식|코인)\s*시세|실시간\s*시세|환율|stock\s+prices?|exchange\s+rates?",
        ),
    ]
]


def wants_calendar(request: str) -> bool:
    """Does the request ask for the person's own calendar? A deterministic rule on the request."""
    return bool(_CALENDAR.search(request))


def wants_mail(request: str) -> bool:
    """Does the request ask for the person's own mail (or name a mail service)?"""
    return bool(_MAIL.search(request) or _GMAIL.search(request) or _OTHER_MAIL.search(request))


def mail_service(request: str) -> str | None:
    """The mail service the request names: "gmail", "other" (one Studio cannot connect, even when
    Gmail is named too), or None."""
    if _OTHER_MAIL.search(request):
        return "other"
    return "gmail" if _GMAIL.search(request) else None


def mail_answer(answer: str) -> str:
    """An answer to MAIL_QUESTION as the request will carry it: "Gmail" when it picks Gmail
    ("구글", "google", "지메일" ...), otherwise as typed."""
    picks_google = re.search(r"gmail|지메일|g\s*메일|구글|google", answer, re.IGNORECASE)
    if picks_google and not _OTHER_MAIL.search(answer):
        return "Gmail"
    return answer


def outside_services(request: str) -> list[str]:
    """The outside services the request needs that Studio cannot connect, by name."""
    return [name for name, pattern in OUTSIDE if pattern.search(request)]


def data_sources(request: str) -> list[Source]:
    """The data sources an assistant made from this request reads (templates.SOURCES order)."""
    wanted = [CALENDAR] if wants_calendar(request) else []
    return chosen(wanted + ([MAIL] if wants_mail(request) else []))


@dataclass(frozen=True)
class Gate:
    """What code answers before any LLM call: a question with choices, or a refusal."""

    status: str  # clarify | unsupported
    question: str | None = None
    options: tuple[str, ...] | None = None
    reason: str | None = None


def gate(request: str, answered: str | None = None) -> Gate | None:
    """The rules on the request that need no LLM, or None to go on. `answered` is the question
    code asked last (the draft's), so an answer to MAIL_QUESTION that is not Gmail is final."""
    needed = outside_services(request)
    if needed:
        return Gate("unsupported", reason=outside_reason(needed))
    if _MAIL_WRITE.search(request):
        return Gate("unsupported", reason=MAIL_READ_ONLY_REASON)
    if _OTHER_CALENDAR.search(request):
        return Gate("unsupported", reason=GOOGLE_CALENDAR_ONLY_REASON)
    if not (wants_mail(request) or answered == MAIL_QUESTION):
        return None
    service = mail_service(request)
    if service == "gmail":
        return None
    if service == "other" or answered == MAIL_QUESTION:
        return Gate("unsupported", reason=GMAIL_ONLY_REASON)
    return Gate("clarify", question=MAIL_QUESTION, options=tuple(MAIL_OPTIONS))


def login_needs(settings: list[dict]) -> list[dict]:
    """What the person does before the agent works (DraftOut.needs): a Google login, one entry per
    data source, with its read-only scope and why."""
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
    """The data sources whose tools the agent has."""
    return [s for s in SOURCES.values() if set(s.tool_names) & set(spec.tools)]


def outdated(spec: AgentSpec) -> bool:
    """A draft compiled before data sources: its Google login names no scopes."""
    return any(s.get("type") == "oauth" and "scopes" not in s for s in spec.settings)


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
    sources = data_sources(request)
    settings = [google_setting(sources)] if sources else []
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
        tools=[tool for source in sources for tool in source.tool_names],
    ), []


def compile_spec(
    slots: Slots, config: HomeConfig, suffix: str, request: str = ""
) -> tuple[AgentSpec | None, list[str]]:
    """The spec, or the problems to send back to the LLM (and to show the user). `request` is the
    person's own text, for the rules code applies itself (the data sources)."""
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
    sources = spec_sources(spec)
    for source in sources:
        lines += source.summary
    if sources:
        rights = "·".join(s.short for s in sources)
        lines.append(f"추가할 때 Google 계정으로 로그인해요 ({rights} 읽기 권한)")
    asked = [s["label"] for s in spec.settings if s["type"] != "oauth"]
    if asked:
        lines.append(f"추가할 때 입력하는 설정: {', '.join(asked)} (나중에 바꿀 수 있어요)")
    if sources:  # exactly the tools it has, all read-only
        tools = ", ".join(f"{name}({what})" for s in sources for name, what in s.tools)
        lines.append(f"쓸 수 있는 도구는 읽기 전용인 {tools}뿐이에요. 셸, 파일, 웹 도구는 없어요")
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
