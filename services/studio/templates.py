"""Agent templates: the fixed skeleton of every agent Studio makes. The LLM fills slots; the rest of
the agent (tools, paths, guide text) is written here once and reviewed like any code."""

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
    "temperature": "온도 센서",  # no room has one (skills.yaml temperature_monitoring)
}
SPACE_NAMES = {
    "living_room": "거실",
    "bedroom": "침실",
}


def _guide(name: str) -> str:
    """studio/guides/<name>.md: the agent's guide, with {slots} for render.py."""
    return (Path(__file__).parent / "guides" / f"{name}.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    description: str
    role: str  # role in the plugin config (room, home, external)
    agents_md: str  # the agent's guide (OpenClaw AGENTS.md) with {slots} for render.py


ROOM_AGENT = Template(
    id="room_agent",
    name="Room agent",
    description=(
        "Owns the devices of one room and runs the chosen skills. LG Home Agent passes it the "
        "requests for those devices; its own policies decide."
    ),
    role="room",
    agents_md=_guide("room_agent"),
)

ASSISTANT_AGENT = Template(
    id="assistant_agent",
    name="Assistant agent",
    description=(
        "A conversational helper for anything that is not controlling this home's devices: "
        "coaching, explaining, planning, studying, recipes, habits. People chat with it from the "
        "Hub. It owns no device and has no shell, file or web tools; it answers from its own "
        "knowledge, following the instructions written for it."
    ),
    role="external",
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
    agents_md=_guide("routine_agent"),
)

TEMPLATES = {t.id: t for t in [ROOM_AGENT, ASSISTANT_AGENT, ROUTINE_AGENT]}
# Run inside the launcher (scripts/launcher.mjs) instead of an OpenClaw gateway of their own: they
# need no device plugin, only an LLM call (OpenRouter) and, for routines, a clock and one A2A call.
LIGHT_TEMPLATES = {ASSISTANT_AGENT.id, ROUTINE_AGENT.id}
