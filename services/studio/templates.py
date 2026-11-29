"""Agent templates: the fixed skeleton of every agent Studio makes. The LLM fills slots; the rest of
the agent (guide text, settings, tools) is written here once and reviewed like any code.

Studio agents own no device: LG Home Agent (`root`) owns every device of the home. A routine asks it
at a time of day, with the `request:<entity>` grants the person approved when connecting it. An
assistant only talks with its person; when the request asks for that person's own calendar, code
gives it a Google login setting and the read-only calendar tool (compile.py `wants_calendar`)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# LG Home Agent (agents/shared.json5): it owns the home's devices, so every device request goes to
# it; it passes a request on only for a device the Hub handed to another agent.
HOME_AGENT_ID = "root"

# Plain words for the user-facing summary and the offline filler (config/devices.yaml kinds).
KIND_NAMES = {
    "light": "조명",
    "light_scene": "조명 장면",
    "tv": "TV",
    "tv_content": "TV 콘텐츠",
    "playback_speed": "재생 속도",
    "music": "음악",
    "announcement": "안내 방송",
    "ac": "에어컨",
    "ac_temperature": "에어컨 온도",
    "sleep_mode": "수면 모드",
    "temperature": "온도 센서",
}
SPACE_NAMES = {
    "living_room": "거실",
    "bedroom": "침실",
}

# What Studio says when a request needs an agent that owns devices (it never makes one).
DEVICE_OWNER_REASON = (
    "기기는 LG Home Agent가 맡아요. 정해진 시각에 기기를 켜고 끄는 일은 루틴으로 만들어 주세요."
)

# The one tool a Studio agent can get (agents/runner google.ts): read-only, an assistant only, and
# only with the Google login below.
CALENDAR_TOOL = "google_calendar_events"
# Per-install settings (Hub `settings_schema`): the person fills them in when connecting the agent.
# The LLM never writes one: code adds the Google login, and the LLM may only pick TEXT_SETTINGS ids.
GOOGLE_SETTING = {
    "name": "google",
    "label": "Google 계정",
    "type": "oauth",
    "provider": "google",
    "required": True,
    "help": "일정을 읽기 전용으로 보려면 Google 계정을 연결해 주세요",
}
TEXT_SETTINGS = {
    "nickname": {
        "name": "nickname",
        "label": "호칭",
        "type": "text",
        "required": False,
        "help": "에이전트가 부를 이름이나 호칭 (예: 민수 님)",
    },
    "goal": {
        "name": "goal",
        "label": "목표",
        "type": "text",
        "required": False,
        "help": "에이전트와 함께 이루고 싶은 목표 (예: 하루 30분 걷기)",
    },
}


def _guide(name: str) -> str:
    """studio/guides/<name>.md: the agent's guide, with {slots} for render.py."""
    return (Path(__file__).parent / "guides" / f"{name}.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    description: str
    role: str  # Agent Card role tag (external: owns nothing in this home)
    kind: str  # agent.json `kind` the runner reads
    agents_md: str  # the agent's guide (AGENTS.md) with {slots} for render.py


ASSISTANT_AGENT = Template(
    id="assistant_agent",
    name="Assistant agent",
    description=(
        "A conversational helper for anything that is not controlling this home's devices: "
        "coaching, explaining, planning, studying, recipes, habits, a briefing of the person's "
        "own schedule. People chat with it from the Hub. It owns no device and has no shell, file "
        "or web tools; it answers from its own knowledge, following the instructions written for "
        "it. When the request asks for the person's calendar, Studio connects it to their Google "
        "Calendar (read-only) by itself."
    ),
    role="external",
    kind="assistant",
    agents_md=_guide("assistant_agent"),
)

ROUTINE_AGENT = Template(
    id="routine_agent",
    name="Routine agent",
    description=(
        "Turns devices on or off at a time of day, every day (e.g. the bedroom light off at "
        "22:30). It owns no device: at that time it asks LG Home Agent, the devices' owner, whose "
        "policies decide. Choose the space, the on/off device kinds, the command and the time "
        "`at` (HH:MM)."
    ),
    role="external",
    kind="routine",
    agents_md=_guide("routine_agent"),
)

TEMPLATES = {t.id: t for t in [ASSISTANT_AGENT, ROUTINE_AGENT]}
