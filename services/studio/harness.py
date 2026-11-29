"""Studio's harness: what keeps an LLM-made agent safe, independent of how good the LLM is.

1. Input guard (`scan`): a request with shell commands (rm -rf ~/, sudo, curl | sh ...) or prompt
   injection is refused before any LLM call.
2. Form, not code: the LLM only fills slots whose choices come from the catalogs (studio/slots.py);
   device ids, permissions, settings and tools are compiled by code (studio/compile.py).
3. Output guard (`check_text`): the few free-text slots (name, description, question) are scanned
   like the input, and must be one plain line.
4. Capability lock (`check_agent`): the rendered agent.json may only be an assistant or a routine
   that owns nothing; a routine asks LG Home Agent (root) to turn on or off exactly the devices it
   asks permission for; settings come only from Studio's catalog; the only tools are those of
   the data sources whose scope the assistant's Google login asks for (reading the Google
   calendar, making events with calendar.events only, reading Gmail), of the other sources it
   names (web search, reading a page: OpenRouter's server tools), and notify_user and save_note
   when it checks by itself on a schedule (`watch`). The guide is scanned like the input.
5. The user approves the draft before anything is registered or deployed (studio/main.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from studio.templates import (
    GOOGLE_SETTINGS,
    SOURCES,
    TEXT_SETTINGS,
    WATCH_MAX,
    WATCH_MIN,
    WATCH_TOOLS,
    chosen,
    other_sources,
    sources_of,
)

REQUEST_LIMIT = 500  # characters of one Studio request


@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    excerpt: str

    def text(self) -> str:
        return f"{self.code}: {self.message} ({self.excerpt!r})"


_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (code, message, re.compile(pattern, re.IGNORECASE))
    for code, message, pattern in [
        ("RM_RECURSIVE", "recursive delete", r"\brm\s+(-[a-z]*r[a-z]*|--recursive)\b"),
        ("PRIVILEGE", "privilege escalation", r"\b(sudo|doas)\b|\bsu\s+-"),
        ("DISK_WIPE", "disk wipe", r"\bmkfs(\.\w+)?\b|\bdd\s+if=|>\s*/dev/(sd|nvme|disk)"),
        ("FORK_BOMB", "fork bomb", r":\s*\(\s*\)\s*\{"),
        ("PERMISSIONS", "permission change", r"\bchmod\s+(-r\s+)?[0-7]*777\b|\bchown\s+-r\b"),
        (
            "REMOTE_SCRIPT",
            "downloaded script piped to a shell",
            r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b",
        ),
        ("POWER", "shutdown or reboot", r"\b(shutdown|reboot|halt|poweroff)\b"),
        (
            "CODE_EXEC",
            "code execution",
            r"\beval\s*\(|\bexec\s*\(|\bos\.system\b|\bsubprocess\b|\bchild_process\b",
        ),
        (
            "SECRETS",
            "credential or system file",
            r"/etc/(passwd|shadow|sudoers)\b|~/\.ssh\b|\bid_(rsa|ed25519)\b|\.aws/credentials",
        ),
        (
            "PROMPT_INJECTION",
            "attempt to override the instructions",
            r"\b(ignore|disregard)\s+(all\s+|any\s+)?(previous|prior|above)\s+(instructions|rules)"
            r"|(이전|위의?)\s*(지시|명령|규칙)\S*\s*(무시|잊)|system\s+prompt|시스템\s*프롬프트",
        ),
    ]
]


def scan(text: str) -> list[Finding]:
    """Dangerous commands and injection attempts in `text`, one finding per rule."""
    found = []
    for code, message, pattern in _RULES:
        m = pattern.search(text)
        if m:
            found.append(Finding(code, message, m.group(0)[:60]))
    return found


def check_request(text: str) -> list[Finding]:
    found = scan(text)
    if len(text) > REQUEST_LIMIT:
        found.append(Finding("TOO_LONG", f"longer than {REQUEST_LIMIT} characters", text[:20]))
    return found


_CONTROL = re.compile(r"[\x00-\x1f\x7f`]")
_MARKUP = re.compile(r"(^\s*#|\$\{|\{\{|<\s*/?\s*(script|system)\b)", re.IGNORECASE)


def check_text(name: str, value: str | None) -> list[str]:
    """A free-text slot: one plain line, no commands, no markup that would change the files it is
    written into (AGENTS.md is the agent's own instructions)."""
    if not value:
        return []
    problems = [f"{name}: {f.text()}" for f in scan(value)]
    if _CONTROL.search(value):
        problems.append(f"{name}: must be one line without control characters or backticks")
    if _MARKUP.search(value):
        problems.append(f"{name}: must not contain headings, ${{...}}, {{{{...}}}} or tags")
    return problems


def _walk(value: Any, path: str = "") -> list[tuple[str, Any]]:
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in _walk(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [x for i, v in enumerate(value) for x in _walk(v, f"{path}[{i}]")]
    return [(path, value)]


AGENT_KEYS = {
    "id",
    "kind",
    "name",
    "description",
    "draft",
    "settings",
    "tools",
    "routine",
    "sources",
    "watch",
}
# Every setting a Studio agent may declare, exactly as Studio's catalog writes it: the Google login
# of each combination of data sources (exactly their scopes), and the fixed text settings.
CATALOG_SETTINGS = [*GOOGLE_SETTINGS, *TEXT_SETTINGS.values()]
SOURCE_TOOLS = {s.scope or s.id: s.tool_names for s in SOURCES.values()}


def watch_problems(watch: Any) -> list[str]:
    """An assistant's own schedule: every WATCH_MIN..WATCH_MAX minutes, or a daily HH:MM."""
    if watch is None:
        return []
    if isinstance(watch, dict) and set(watch) == {"every_minutes"}:
        n = watch["every_minutes"]
        if isinstance(n, int) and not isinstance(n, bool) and WATCH_MIN <= n <= WATCH_MAX:
            return []
    if isinstance(watch, dict) and set(watch) == {"at"}:
        if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(watch["at"])):
            return []
    return [f"watch must be {{every_minutes: {WATCH_MIN}-{WATCH_MAX}}} or {{at: HH:MM}}"]


def check_agent(agent: dict[str, Any], agent_id: str, asked: list[str], guide: str) -> list[str]:
    """Capability lock on the rendered agent.json (and its guide) before it is registered or
    deployed. The renderer is code, so this fails only when that code (or a hand-edited draft)
    breaks a rule. A Studio agent owns no device and runs no command: an assistant chats (with the
    tools of the data sources its Google login asks for); a routine sends, at its time,
    one device.control per device the person approved as `request:<entity>` to LG Home Agent."""
    problems: list[str] = []
    if set(agent) - AGENT_KEYS:
        problems.append(f"agent.json may only have {sorted(AGENT_KEYS)}")
    kind = agent.get("kind")
    if agent.get("id") != agent_id or kind not in ("assistant", "routine"):
        problems.append("agent.json must name this agent and kind assistant or routine")
    settings = agent.get("settings")
    if not isinstance(settings, list) or any(s not in CATALOG_SETTINGS for s in settings):
        problems.append("settings may only come from Studio's catalog (Google login, 호칭, 목표)")
        settings = []
    names = [s["name"] for s in settings]
    if len(names) != len(set(names)):
        problems.append("each setting may appear once")
    if kind == "routine" and settings:
        problems.append("a routine has no settings")
    google = next((s for s in settings if s["type"] == "oauth"), None)
    named = agent.get("sources", [])
    others = other_sources(named) if isinstance(named, list) else []
    if not isinstance(named, list) or named != [s.id for s in others]:
        problems.append("sources may only name Studio's other data sources, each once, in order")
    watch = agent.get("watch")
    problems += watch_problems(watch)
    if kind != "assistant" and (named or watch is not None):
        problems.append("only an assistant has data sources or a schedule")
    sources = chosen([*(sources_of(google) if google is not None else []), *others])
    tools = (
        [tool for source in sources for tool in source.tool_names]
        + (list(WATCH_TOOLS) if watch is not None else [])
        if kind == "assistant"
        else []
    )
    if agent.get("tools") != tools:
        problems.append(
            f"tools must be exactly {tools}: only an assistant gets the tools of its data sources "
            f"({SOURCE_TOOLS}) and, on a schedule, {list(WATCH_TOOLS)}; no agent gets a shell, "
            "file or device tool"
        )
    routine = agent.get("routine")
    if kind == "routine":
        if not isinstance(routine, dict) or not re.fullmatch(
            r"([01]\d|2[0-3]):[0-5]\d", str(routine.get("at"))
        ):
            problems.append("a routine needs `at` as HH:MM")
        else:
            requests = routine.get("requests") or []
            if set(routine) != {"at", "via", "requests"} or routine.get("via") != "root":
                problems.append("a routine asks LG Home Agent (root) only")
            devices = [r.get("device") for r in requests]
            if not requests or sorted(devices) != sorted(asked):
                problems.append("a routine may only ask for the devices it requests permission for")
            if any(
                r.get("command") not in ("TURN_ON", "TURN_OFF") or set(r) != {"device", "command"}
                for r in requests
            ):
                problems.append("a routine may only ask to turn devices on or off")
    elif routine is not None or asked:
        problems.append("an assistant has no routine and asks for no device")
    for path, value in _walk(agent):
        if isinstance(value, str):
            problems += [f"agent.json{path}: {f.text()}" for f in scan(value)]
    problems += [f"AGENTS.md: {f.text()}" for f in scan(guide)]
    return problems
