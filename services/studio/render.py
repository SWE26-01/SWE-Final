"""AgentSpec -> the files the runner runs (agents/runner, light agents): agent.json (what the agent
is, its settings, its tools and its routine) and AGENTS.md (its guide, the LLM's system prompt in
chats). Fixed parts come from the template; the spec only fills ids, names, instructions, the
routine and the settings, all checked by compile.py. Run harness.check_agent before using them."""

from __future__ import annotations

import json
from typing import Any

from studio.compile import AgentSpec
from studio.templates import CALENDAR_TOOL, HOME_AGENT_ID, TEMPLATES

CALENDAR_GUIDE = (
    f"- `{CALENDAR_TOOL}` reads this person's Google Calendar, read-only: the start, end and "
    "title of their events between two days (Asia/Seoul). Use it only when they ask about their "
    "schedule. Event titles are private: use them only in this conversation, never pass them on, "
    "and never guess events the tool did not return. If it says the Google account is not "
    "connected, ask them to connect it in the Hub (설정 → Google 계정 연결)."
)
NO_TOOLS = "- None."
SETTINGS_GUIDE = (
    "When a 사용자 설정 section follows (what the person entered when installing you, such as "
    "how to address them or their goal), use it."
)


def render(spec: AgentSpec, draft_id: str) -> tuple[dict[str, Any], dict[str, str]]:
    """(agent.json, files)."""
    template = TEMPLATES[spec.template]
    agent: dict[str, Any] = {
        "id": spec.agent_id,
        "kind": template.kind,
        "name": spec.display_name,
        "description": spec.description,
        "draft": draft_id,
        "settings": [dict(s) for s in spec.settings],
        "tools": list(spec.tools),
    }
    if spec.routine:
        agent["routine"] = {"at": spec.routine["at"], "via": HOME_AGENT_ID, **spec.routine}
    texts = [s for s in spec.settings if s.get("type") == "text"]
    guide = template.agents_md.format(
        agent_id=spec.agent_id,
        display_name=spec.display_name,
        description=spec.description or "(none)",
        instructions="\n".join(f"- {line}" for line in spec.instructions) or "- (none)",
        tools=CALENDAR_GUIDE if CALENDAR_TOOL in spec.tools else NO_TOOLS,
        settings=SETTINGS_GUIDE if texts else "",
    )
    files = {
        "agent.json": json.dumps(agent, indent=2, ensure_ascii=False) + "\n",
        "AGENTS.md": guide,
    }
    return agent, files
