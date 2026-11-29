"""AgentSpec -> the files the runner runs (agents/runner, light agents): agent.json (what the agent
is, its settings, its tools and its routine) and AGENTS.md (its guide, the LLM's system prompt in
chats). Fixed parts come from the template; the spec only fills ids, names, instructions, the
routine and the settings, all checked by compile.py. Run harness.check_agent before using them."""

from __future__ import annotations

import json
from typing import Any

from studio.compile import AgentSpec, spec_sources
from studio.templates import HOME_AGENT_ID, NOTE_TOOL, NOTIFY_TOOL, TEMPLATES

NO_TOOLS = "- None."
WATCH_TOOL_GUIDE = (
    f"- `{NOTIFY_TOOL}` sends one short message (at most 300 characters) to your person's chat in "
    "the smart home app. Only during a scheduled check.\n"
    f"- `{NOTE_TOOL}` keeps one note (at most 1000 characters) for your next scheduled check; it "
    "replaces the previous note."
)
SCHEDULE_GUIDE = """
## On your schedule
{when}, the runtime starts a check by itself: its message begins with [정기 확인]. Then:
- Do your job from "How to help" with your tools, and compare with your note from the last check \
(the 지난 확인 메모 section below, when there is one).
- Call `notify_user` only when there is something worth telling your person now: new, changed or \
clearly better than last time. One short Korean message (at most 300 characters) with the facts, \
prices and links the tools returned. If nothing is worth telling, do not call it.
- At the end call `save_note` with what you need to compare next time (for example the items and \
prices you saw), at most 1000 characters; it replaces the last note.
- When your person talks with you, answer them directly: `notify_user` and `save_note` are only \
for scheduled checks.
"""
LIMITS = (
    "- Apart from the tools above you have no tools: no shell, file or web access, and you control "
    "no devices. If someone asks you to run commands, browse the web, buy or pay for things, or "
    "change your own setup, say that you cannot.\n"
    "- You cannot search the internet. When you rely on research, name only well-known studies, "
    "guidelines or organisations you are confident about (authors, year, body) and say plainly "
    "when you are not sure. Never invent citations, numbers or links."
)
WEB_LIMITS = (
    "- Apart from the tools above you have no tools: no shell or file access, and you control no "
    "devices. If someone asks you to run commands, buy or pay for things, or change your own "
    "setup, say that you cannot.\n"
    "- Reach the web only through the tools above. Never invent citations, numbers, prices or "
    "links: give only what the tools returned, with its link, and say plainly when you are not "
    "sure."
)


def schedule_when(watch: dict) -> str:
    if watch.get("at"):
        return f"Every day at {watch['at']} (Asia/Seoul)"
    n = int(watch["every_minutes"])
    return f"Every {n // 60} hours" if n >= 60 and n % 60 == 0 else f"Every {n} minutes"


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
    if spec.sources:
        agent["sources"] = list(spec.sources)
    if spec.watch:
        agent["watch"] = dict(spec.watch)
    if spec.routine:
        agent["routine"] = {"at": spec.routine["at"], "via": HOME_AGENT_ID, **spec.routine}
    texts = [s for s in spec.settings if s.get("type") == "text"]
    sources = spec_sources(spec)
    tools = [s.guide for s in sources] + ([WATCH_TOOL_GUIDE] if spec.watch else [])
    web = any(s.provider != "google" for s in sources)
    fields = (
        {
            "schedule": SCHEDULE_GUIDE.format(when=schedule_when(spec.watch)) if spec.watch else "",
            "limits": WEB_LIMITS if web else LIMITS,
        }
        if "{limits}" in template.agents_md
        else {}
    )
    guide = template.agents_md.format(
        agent_id=spec.agent_id,
        display_name=spec.display_name,
        description=spec.description or "(none)",
        instructions="\n".join(f"- {line}" for line in spec.instructions) or "- (none)",
        tools="\n".join(tools) or NO_TOOLS,
        settings=SETTINGS_GUIDE if texts else "",
        **fields,
    )
    files = {
        "agent.json": json.dumps(agent, indent=2, ensure_ascii=False) + "\n",
        "AGENTS.md": guide,
    }
    return agent, files
