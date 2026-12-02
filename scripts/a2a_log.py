"""Shows the Agent Hub's A2A step lines readably (scripts/a2a_log.sh pipes `aws logs tail` here).

A line comes as `<UTC time> A2A turn=<id> from=<agent> to=<agent> kind=<kind> | <label>`
(services/agenthub/turns.py `log_step`). Each chat message's steps get a heading; agents are named
and coloured; an agent's own work (its records, its LLM) is dimmed beside the messages between
agents. Standard library only.
"""

import os
import re
import sys
from datetime import UTC, datetime

LINE = re.compile(r"^(\S+)\s.*?A2A turn=(\S+) from=(\S+) to=(\S+) kind=(\S+) \| (.*)$")
NAMES = {
    "root": "LG Home Agent",
    "hub": "Agent Hub",
    "user": "나",
    "workout": "운동 에이전트",
    "diet": "식단 에이전트",
    "health": "건강 에이전트",
    "google-calendar-agent": "캘린더 에이전트",
    "n8n-agent": "워크플로 에이전트",
    "documentation-agent": "문서 검색 에이전트",
    "mock-agent": "테스트 에이전트",
}
COLOURS = {"root": "34", "hub": "90", "user": "97", "workout": "33", "diet": "32", "health": "31"}
KINDS = {
    "route": "받음",
    "catalog": "카드",
    "connect": "연결",
    "a2a": "A2A",
    "context": "A2A",
    "chat": "대화",
    "records": "기록",
    "llm": "LLM",
}
OWN = {"records", "llm"}  # an agent's own work, not a message


def paint(text: str, code: str, on: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if on else text


def name(agent: str, on: bool) -> str:
    return paint(NAMES.get(agent, agent), f"1;{COLOURS.get(agent, '36')}", on)


def clock(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).replace(tzinfo=UTC).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return stamp[-8:]


def main() -> None:
    on = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    print(paint("A2A 통신 로그 · 폰 채팅에 메시지를 보내면 순서대로 나와요 (Ctrl-C로 끝)", "2", on))
    turn = None
    for raw in sys.stdin:
        found = LINE.match(raw.strip())
        if not found:
            continue
        stamp, this, sender, to, kind, label = found.groups()
        if this != turn:
            turn = this
            print("\n" + paint(f"── 새 메시지 ({clock(stamp)}, turn {this}) ──", "1", on))
        tag = paint(f"[{KINDS.get(kind, kind):>3}]", "2" if kind in OWN else "35", on)
        when = paint(clock(stamp), "2", on)
        if sender == to or kind in OWN:
            print(f"{when} {tag} {name(sender, on)} {paint('· ' + label, '2', on)}")
        else:
            print(f"{when} {tag} {name(sender, on)} → {name(to, on)}  {label}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
