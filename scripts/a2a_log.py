"""Draws the A2A wire log (scripts/a2a_log.sh pipes the services' log lines here).

`A2A-WIRE {json}` lines are the messages as they went over the wire (services/agenthub/wire.py,
partners/partners/wire.py): each is shown with its time, sender → receiver, method and URL, then the
JSON body, coloured, in the order of their own time (the two log groups arrive in batches, so a line
waits a few seconds for earlier ones). The Hub's request to LG Home Agent's runner (/chat) opens a
chat message and its answer closes it. Long lists and texts fold unless `--full`. Standard library
only.
"""

import heapq
import json
import os
import queue
import sys
import threading
import time
from datetime import UTC, datetime

FULL = "--full" in sys.argv[1:]
ON = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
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
COLOURS = {"root": "34", "hub": "37", "workout": "33", "diet": "32", "health": "31"}
LIST_MAX, TEXT_MAX, ONE_LINE = 3, 160, 96
HOLD = 5.0  # seconds a line waits for earlier ones from the other log group


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if ON else text


def name(agent: str) -> str:
    return paint(NAMES.get(agent, agent), f"1;{COLOURS.get(agent, '36')}")


def clock(stamp: str) -> str:
    try:
        when = datetime.fromisoformat(stamp)
        when = when if when.tzinfo else when.replace(tzinfo=UTC)
        return when.astimezone().strftime("%H:%M:%S.%f")[:12]
    except (TypeError, ValueError):
        return "--:--:--"


def fold(value):
    """Long lists and texts shortened (unless --full)."""
    if FULL:
        return value
    if isinstance(value, list):
        kept = [fold(v) for v in value[:LIST_MAX]]
        return kept + ([f"… 외 {len(value) - LIST_MAX}개"] if len(value) > LIST_MAX else [])
    if isinstance(value, dict):
        return {k: fold(v) for k, v in value.items()}
    if isinstance(value, str) and len(value) > TEXT_MAX:
        return value[:TEXT_MAX] + "…"
    return value


def scalar(value) -> str:
    text = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        masked = value.startswith("‹") or value.startswith("… 외")
        return paint(text, "35" if masked else "32")
    return paint(text, "33")


def render(value, indent: int = 0) -> list[str]:
    """Pretty JSON: small objects on one line, the rest indented, keys in cyan."""
    pad = "  " * indent
    if isinstance(value, (dict, list)):
        flat = json.dumps(value, ensure_ascii=False)
        if len(flat) + len(pad) <= ONE_LINE:
            if isinstance(value, dict):
                inner = ", ".join(f"{paint(json.dumps(k, ensure_ascii=False), '36')}: {render(v)[0].strip()}" for k, v in value.items())
                return [f"{pad}{{{inner}}}"]
            return [f"{pad}[{', '.join(render(v)[0].strip() for v in value)}]"]
        lines = [pad + ("{" if isinstance(value, dict) else "[")]
        items = list(value.items()) if isinstance(value, dict) else [(None, v) for v in value]
        for i, (key, v) in enumerate(items):
            sub = render(v, indent + 1)
            if key is not None:
                sub[0] = f"{'  ' * (indent + 1)}{paint(json.dumps(key, ensure_ascii=False), '36')}: {sub[0].strip()}"
            if i < len(items) - 1:
                sub[-1] += ","
            lines += sub
        return lines + [pad + ("}" if isinstance(value, dict) else "]")]
    return [pad + scalar(value)]


def what(entry: dict) -> str:
    """One line above the body: the JSON-RPC method and DataPart types, or the Task's state."""
    body = entry.get("body") if isinstance(entry.get("body"), dict) else {}
    if entry.get("dir") == "request" and body.get("method"):
        message = (body.get("params") or {}).get("message") or {}
        kinds = []
        for part in message.get("parts") or []:
            if isinstance(part, dict):
                data = part.get("data")
                kinds.append(f"DataPart {data.get('type')}" if isinstance(data, dict) and data.get("type") else
                             "DataPart" if data is not None else "TextPart" if "text" in part else "FilePart")
        meta = message.get("metadata")
        return f"JSON-RPC {body['method']} · {' + '.join(kinds) or 'no parts'}" + (f" · metadata {json.dumps(meta, ensure_ascii=False)}" if meta else "")
    task = (body.get("result") or {}).get("task") if isinstance(body.get("result"), dict) else None
    if isinstance(task, dict):
        return f"Task {(task.get('status') or {}).get('state', '?')}"
    if body.get("error"):
        return f"JSON-RPC error {body['error'].get('code') if isinstance(body['error'], dict) else ''}"
    return ""


def show(entry: dict) -> None:
    request = entry.get("dir") == "request"
    sender, to = entry.get("from", "?"), entry.get("to", "?")
    url = entry.get("url") or ""
    where = f"Agent Hub API {url}" if url.startswith("/turns/") else url
    head = f"{entry.get('method', 'POST')} {where}" if request else f"{entry.get('status', '')} {where}"
    tag = paint(" 요청 " if request else " 응답 ", "1;30;46" if request else "1;30;43")
    print(f"\n{paint(clock(entry.get('t')), '2')} {tag} {name(sender)} {paint('─▶', '1')} {name(to)}  {paint(head, '2')}")
    line = what(entry)
    if line:
        print(f"             {paint(line, '1;35')}")
    if entry.get("body") is not None:
        for row in render(fold(entry["body"]), 6):
            print(row)


def when(entry: dict) -> float:
    try:
        stamp = datetime.fromisoformat(entry.get("t"))
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).timestamp()
    except (TypeError, ValueError):
        return time.time()


def reader(lines: "queue.Queue[str | None]") -> None:
    for raw in sys.stdin:
        lines.put(raw)
    lines.put(None)


def main() -> None:
    print(paint("A2A 실제 통신 · 폰 채팅에 메시지를 보내면 오간 메시지가 그대로 나와요 (Ctrl-C로 끝)", "2"))
    print(paint(f"  ‹…›는 로그에 남기지 않는 사람의 말·답·사진·기록이에요 · 시간순으로 {HOLD:.0f}초 늦게 보여요", "2"))
    lines: queue.Queue[str | None] = queue.Queue()
    threading.Thread(target=reader, args=(lines,), daemon=True).start()
    held: list[tuple[float, int, dict]] = []  # the two log groups arrive in batches: order by time
    count, opened, ended = 0, {}, False
    while True:
        try:
            raw = lines.get(timeout=0.5)
            if raw is None:
                ended = True
            elif "A2A-WIRE " in raw:
                try:
                    entry = json.loads(raw.split("A2A-WIRE ", 1)[1])
                    count += 1
                    heapq.heappush(held, (when(entry), count, entry))
                except ValueError:
                    pass
        except queue.Empty:
            pass
        limit = float("inf") if ended else time.time() - HOLD
        while held and held[0][0] <= limit:
            stamp, _, entry = heapq.heappop(held)
            chat = str(entry.get("url", "")).endswith("/chat")
            if chat and entry.get("dir") == "request":
                opened[entry.get("turn")] = stamp
                print("\n" + paint(f"━━━ 새 메시지 · {clock(entry.get('t'))} " + "━" * 40, "1"))
            show(entry)
            if chat and entry.get("dir") == "response":
                took = stamp - opened.pop(entry.get("turn"), stamp)
                print("\n" + paint(f"━━━ LG Home Agent가 사람에게 답함 · {took:.1f}초 " + "━" * 36, "1"))
        if ended and not held:
            return


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
