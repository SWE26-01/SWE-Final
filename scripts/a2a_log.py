"""Draws the A2A wire log as a sequence diagram in plain text (scripts/a2a_log.sh pipes the
services' log lines here).

`A2A-WIRE {json}` lines are the messages as they went over the wire (services/agenthub/wire.py,
partners/partners/wire.py). The agents stand in boxes along the top, each with its line down the
page, and every message is an arrow from its sender's line to its receiver's: solid for a request,
dotted for an answer. Beside the arrow: its time, kind (SendMessage, Task COMPLETED, ...), its A2A
messageId or taskId and the text that was sent (‹…› where the services masked it: every account not
in the Hub's A2A_WIRE_TEXT, and photos and records always); a DataPart as its type and fields.

LG Home Agent sends a cloud agent (workout, diet, health) the person's question itself, with the
Agent Hub's pass for that agent and turn: the agent writes what it got and answered (src = the
agent), drawn as LG Home Agent → agent; getting the pass and reading the A2A cards are notes on LG
Home Agent's line. The Hub carries the person's chat, and the asks whose answer goes to the person
as it is (their own records, Studio's agents), so those are drawn as what it carries: the person
talking to LG Home Agent, LG Home Agent asking the agent, the agent answering the person. The JSON
is the wire's own (`--json`; long lists and texts fold unless `--full`). Lines come in the order of
their own time (the two log groups arrive in batches, so a line waits a few seconds for earlier
ones). scripts/a2a_view.py draws the same in a browser page. Standard library only; no colours.
"""

from __future__ import annotations

import heapq
import html
import json
import queue
import re
import shutil
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, TextIO

FULL = "--full" in sys.argv[1:]
JSON = "--json" in sys.argv[1:]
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
BOX = {  # two lines in a participant's box
    "user": ("나", "(폰)"),
    "root": ("LG Home", "Agent"),
    "hub": ("Agent", "Hub"),
    "workout": ("운동", "에이전트"),
    "diet": ("식단", "에이전트"),
    "health": ("건강", "에이전트"),
}
ORDER = ["user", "root", "workout", "diet", "health"]  # always drawn, in this order
LIST_MAX, TEXT_MAX = 3, 160
HOLD = 5.0  # seconds a line waits for earlier ones from the other log group
STATES = {
    "TASK_STATE_COMPLETED": "COMPLETED",
    "TASK_STATE_WORKING": "WORKING",
    "TASK_STATE_INPUT_REQUIRED": "INPUT_REQUIRED",
    "TASK_STATE_FAILED": "FAILED",
    "TASK_STATE_REJECTED": "REJECTED",
    "TASK_STATE_CANCELED": "CANCELED",
    "TASK_STATE_SUBMITTED": "SUBMITTED",
    "TASK_STATE_AUTH_REQUIRED": "AUTH_REQUIRED",
}


# --- reading ------------------------------------------------------------------------------------


def when(entry: dict) -> float:
    try:
        stamp = datetime.fromisoformat(entry.get("t"))
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).timestamp()
    except (TypeError, ValueError):
        return time.time()


def clock(stamp: str | None) -> str:
    try:
        moment = datetime.fromisoformat(stamp)
        moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        return moment.astimezone().strftime("%H:%M:%S.%f")[:12]
    except (TypeError, ValueError):
        return "--:--:--"


def _reader(stream: TextIO, lines: queue.Queue[str | None]) -> None:
    for raw in stream:
        lines.put(raw)
    lines.put(None)


def ordered(stream: TextIO = sys.stdin, hold: float = HOLD) -> Iterator[dict]:
    """The wire entries of `stream` in the order of their own time: the two log groups arrive in
    batches, so an entry waits `hold` seconds for earlier ones (none once the stream ended)."""
    lines: queue.Queue[str | None] = queue.Queue()
    threading.Thread(target=_reader, args=(stream, lines), daemon=True).start()
    held: list[tuple[float, int, dict]] = []
    count, ended = 0, False
    while True:
        try:
            raw = lines.get(timeout=0.5)
            if raw is None:
                ended = True
            elif "A2A-WIRE " in raw:
                try:
                    entry = json.loads(raw.split("A2A-WIRE ", 1)[1])
                    if isinstance(entry, dict):
                        count += 1
                        heapq.heappush(held, (when(entry), count, entry))
                except ValueError:
                    pass
        except queue.Empty:
            pass
        limit = float("inf") if ended else time.time() - hold
        while held and held[0][0] <= limit:
            yield heapq.heappop(held)[2]
        if ended and not held:
            return


# --- what a message said ------------------------------------------------------------------------


def compact(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX] + "…"


QUIET = {"type", "action", "target", "requester", "subject", "trace"}  # said in the head or noise
ANSWER_NOISE = {"request_id", "sequence", "expires_at", "device"}


def masked(value: Any) -> bool:
    """A value the services masked (‹…›): it says nothing in a one-line summary."""
    return isinstance(value, str) and value.startswith("‹") and value.endswith("›")


def change(item: Any) -> str:
    """One device change: `living_tv TURN_ON`, `living_tv_content SET stretching` (+ refusal)."""
    if not isinstance(item, dict):
        return str(item)
    device = str(item.get("device") or item.get("entity_id") or "?").split(".", 1)[-1]
    text = " ".join(str(v) for v in (device, item.get("command"), item.get("value")) if v)
    if item.get("accepted") is False:
        text += f" (거절 {item.get('reason_code', '')})".rstrip()
    return text


def describe(data: dict) -> str:
    """A DataPart in one line: its type and the fields that say something."""
    kind = data.get("type") or "결과"  # an answer's DataPart carries no type
    action = data.get("action") if isinstance(data.get("action"), dict) else None
    head = str(kind)
    if action:
        target = action.get("device") or data.get("target") or ""
        head += f" {action.get('command', '?')} {target}".rstrip()
        if action.get("value") is not None:
            head += f" = {action['value']}"
    bits = []
    answer = "type" not in data  # an answer repeats its request's ids; its values are what count
    for key, value in data.items():
        if key in QUIET or value in (None, "", [], {}, "chat", "context snapshot") or masked(value):
            continue
        if answer and (key in ANSWER_NOISE or (key == "granted" and "values" in data)):
            continue
        if key == "home" and isinstance(value, list):  # the device changes it asked LG Home Agent
            bits.append(f"기기 요청 {len(value)}개: " + ", ".join(map(change, value)))
            continue
        if key == "accepted" and "reason_code" in data:
            continue  # reason_code says it
        bits.append(f"{key}={value if isinstance(value, str) else compact(value)}")
    if isinstance(data.get("trace"), list):
        bits.append(f"trace {len(data['trace'])}단계")
    return " · ".join([head, *bits])


def _parts(parts: Any) -> tuple[list[str], list[str], list[str]]:
    """The text parts, DataParts (described) and files of an A2A message or artifact."""
    texts, datas, files = [], [], []
    for part in parts if isinstance(parts, list) else []:
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif isinstance(part.get("data"), dict):
            datas.append(describe(part["data"]))
        elif "raw" in part or "url" in part:
            kind = part.get("mediaType") or "file"
            files.append(f"{kind} {part.get('raw') or part.get('url')}")
    return texts, datas, files


def _ids(*pairs: tuple[str, Any]) -> list[list[str]]:
    return [[label, str(value)] for label, value in pairs if value]


def summarize(entry: dict) -> dict:
    """What one wire entry said: {kind, ids [[label, id]], texts, data, files, note}."""
    body = entry.get("body")
    body = body if isinstance(body, dict) else {"value": body} if body is not None else {}
    url = str(entry.get("url") or "")
    request = entry.get("dir") == "request"
    out: dict[str, Any] = {"kind": "", "ids": [], "texts": [], "data": [], "files": [], "note": ""}

    if url.endswith("/chat"):  # the Hub and LG Home Agent's runner: a person's words, its answer
        out["ids"] = _ids(("turn", str(entry.get("turn") or body.get("turn") or "")[:8]))
        if request:
            out["kind"] = "사람의 말"
            out["texts"] = [body["message"]] if isinstance(body.get("message"), str) else []
            images = body.get("images")
            if images:
                out["files"] = [images if isinstance(images, str) else f"사진 {len(images)}장"]
        else:
            out["kind"] = "LG Home Agent의 답"
            out["texts"] = [body["reply"]] if isinstance(body.get("reply"), str) else []
        return out

    if url.startswith("/turns/"):  # LG Home Agent's door tools at the Hub
        if url.endswith("/cards"):
            agents = body.get("agents") if isinstance(body.get("agents"), list) else []
            out["kind"] = f"A2A 카드 {len(agents)}개 읽음 (Agent Hub)"
            out["data"] = [", ".join(str(a.get("id")) for a in agents if isinstance(a, dict))]
        elif url.endswith("/pass"):
            name = NAMES.get(str(body.get("agent_id")), str(body.get("agent_id")))
            out["kind"] = "출입증 받음 (Agent Hub)"
            out["data"] = [f"{name}에게 직접 보냄 · 이번 대화만"]
            if body.get("url"):
                out["data"].append(str(body["url"]))
        elif request:
            out["kind"] = "ask_agent"
            out["texts"] = [body["request"]] if isinstance(body.get("request"), str) else []
        else:
            out["kind"] = "ask_agent 결과"
            out["texts"] = [body["reply"]] if isinstance(body.get("reply"), str) else []
            out["note"] = "답함" if body.get("answered") else f"답 없음: {body.get('reason')}"
        return out

    method = body.get("method")
    if request and method:  # A2A JSON-RPC
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        message = params.get("message") if isinstance(params.get("message"), dict) else {}
        out["kind"] = method
        out["ids"] = _ids(
            ("messageId", message.get("messageId")),
            (
                "taskId",
                message.get("taskId") or (params.get("id") if method != "SendMessage" else ""),
            ),
        )
        out["texts"], out["data"], out["files"] = _parts(message.get("parts"))
        meta = message.get("metadata")
        if isinstance(meta, dict) and meta.get("audience") == "home":
            out["note"] = "audience=home (답은 LG Home Agent에게)"
        elif meta:
            out["note"] = f"metadata {compact(meta)}"
        return out

    result = body.get("result") if isinstance(body.get("result"), dict) else None
    if result is not None:
        task = result.get("task") if isinstance(result.get("task"), dict) else None
        if task is None and isinstance(result.get("status"), dict):
            task = result  # GetTask answers with the Task itself
        if task is not None:
            status = task.get("status") if isinstance(task.get("status"), dict) else {}
            said = status.get("message") if isinstance(status.get("message"), dict) else {}
            state = status.get("state", "?")
            out["kind"] = f"Task {STATES.get(state, state)}"
            out["ids"] = _ids(("taskId", task.get("id")), ("messageId", said.get("messageId")))
            texts, datas, files = _parts(said.get("parts"))
            for artifact in task.get("artifacts") or []:
                if isinstance(artifact, dict):
                    more = _parts(artifact.get("parts"))
                    texts, datas, files = texts + more[0], datas + more[1], files + more[2]
            # the answer is often both the status message and an artifact: once is enough
            out["texts"], out["data"], out["files"] = (
                list(dict.fromkeys(texts)),
                list(dict.fromkeys(datas)),
                list(dict.fromkeys(files)),
            )
            return out
        message = result.get("message") if isinstance(result.get("message"), dict) else result
        out["kind"] = "Message"
        out["ids"] = _ids(("messageId", message.get("messageId")))
        out["texts"], out["data"], out["files"] = _parts(message.get("parts"))
        return out

    error = body.get("error")
    if isinstance(error, dict):
        out["kind"] = f"JSON-RPC error {error.get('code', '')}".strip()
        out["note"] = str(error.get("message") or "")
        return out
    status = entry.get("status")
    out["kind"] = f"{entry.get('method', '')} {url}".strip() if request else f"HTTP {status}"
    if body.get("detail"):
        out["note"] = str(body["detail"])
    elif body:
        out["data"] = [compact(body)]
    return out


class Story:
    """Turns wire entries into what the diagram draws (`read` → views): the Hub's hops become the
    agents it carries them for, answers get their request's time and messageId, and a chat
    message (the Hub's /chat to LG Home Agent's runner) opens and closes a section."""

    def __init__(self) -> None:
        self.sent: dict[tuple, tuple[float, str]] = {}
        self.chats: dict[str | None, float] = {}
        self.asks: dict[str, list[bool]] = {}  # agent id -> LG Home Agent's open asks (for_person)

    @staticmethod
    def _key(entry: dict) -> tuple:
        body = entry.get("body") if isinstance(entry.get("body"), dict) else {}
        rpc = body.get("jsonrpc") or body.get("method") or "result" in body or "error" in body
        if rpc and body.get("id") is not None:
            return (entry.get("src"), "rpc", str(body["id"]))
        return (entry.get("src"), "url", str(entry.get("url")), entry.get("turn"))

    def _pair(self, entry: dict, seen: dict) -> None:
        stamp, key = when(entry), self._key(entry)
        seen["pair"] = "|".join(str(k) for k in key)  # a request and its answer share it
        if entry.get("dir") == "request":
            mine = next((v for label, v in seen["ids"] if label == "messageId"), "")
            self.sent[key] = (stamp, mine)
            if len(self.sent) > 500:
                self.sent.pop(next(iter(self.sent)))
        else:
            asked = self.sent.pop(key, None)
            if asked is not None:
                seen["took"] = round(stamp - asked[0], 2)
                if asked[1]:
                    seen["reply_to"] = asked[1]

    def read(self, entry: dict) -> list[dict]:
        seen = summarize(entry)
        self._pair(entry, seen)
        url, body = str(entry.get("url") or ""), entry.get("body")
        body = body if isinstance(body, dict) else {}
        request = entry.get("dir") == "request"
        view = {
            "type": "message",
            "t": entry.get("t"),
            "clock": clock(entry.get("t")),
            "dir": entry.get("dir"),
            "from": entry.get("from") or "?",
            "to": entry.get("to") or "?",
            "body": entry.get("body"),
            **seen,
        }
        if url.endswith("/chat"):  # the person ↔ LG Home Agent (the Hub only carries it)
            turn = entry.get("turn")
            if request:
                self.chats[turn] = when(entry)
                view.update({"from": "user", "to": "root"})
                return [{"type": "open", "clock": view["clock"], "turn": str(turn or "")}, view]
            began = self.chats.pop(turn, when(entry))
            view.update({"from": "root", "to": "user"})
            return [view, {"type": "close", "took": round(when(entry) - began, 1)}]
        if url.startswith("/turns/"):  # LG Home Agent's door tools
            if url.endswith("/cards"):
                return [] if request else [{**view, "type": "note", "at": "root"}]
            if url.endswith("/pass"):  # LG Home Agent sends that agent the message itself
                if request or not body.get("direct"):
                    return []  # without a pass the Hub carries the ask (POST /ask follows)
                return [{**view, "type": "note", "at": "root"}]
            if not url.endswith("/ask"):
                return []
            agent = str(body.get("agent_id") or "")
            if request:
                self.asks.setdefault(agent, []).append(bool(body.get("for_person")))
                return []
            if self.asks.get(agent):
                self.asks[agent].pop(0)
            if body.get("answered") is False:  # said nowhere else
                name = NAMES.get(agent, agent)
                return [{**view, "type": "note", "at": "root", "kind": f"{name} 답 없음"}]
            return []
        if entry.get("src") == "hub" and view["from"] == "hub":  # the Hub sends A2A for someone
            asking = self.asks.get(view["to"])
            view["from"] = "root" if asking else "user"
            view["via"] = "Agent Hub 경유"
        elif entry.get("src") == "hub" and view["to"] == "hub":
            asking = self.asks.get(view["from"])
            view["to"] = "root" if asking and not asking[0] else "user"
            view["via"] = "Agent Hub 경유" + (" · 사람에게 바로" if asking and asking[0] else "")
        return [view]


# --- the drawing ------------------------------------------------------------------------------


def cells(ch: str) -> int:
    """Terminal cells a character takes: two for Hangul and other wide ones."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width(text: str) -> int:
    return sum(cells(ch) for ch in text)


def take(text: str, room: int) -> str:
    """The longest start of `text` that fits in `room` cells."""
    used, out = 0, []
    for ch in text:
        if used + cells(ch) > room:
            break
        used += cells(ch)
        out.append(ch)
    return "".join(out)


def cut(text: str, room: int) -> str:
    return text if width(text) <= room else take(text, room - 1) + "…"


def wrap(text: str, room: int) -> list[str]:
    """`text` in lines of at most `room` cells, broken at spaces where it can."""
    out: list[str] = []
    for para in str(text).split("\n"):
        line = ""
        for word in re.split(r"(\s+)", para):
            if not word:
                continue
            if width(line + word) <= room:
                line += word
                continue
            if line.strip():
                out.append(line.rstrip())
            line = word.lstrip()
            while width(line) > room:
                head = take(line, room)
                out.append(head)
                line = line[len(head) :]
        out.append(line.rstrip())
    return out


class Canvas:
    """One row of the drawing, a cell at a time (a wide character takes two)."""

    def __init__(self, size: int) -> None:
        self.cells = [" "] * size

    def put(self, x: int, text: str) -> None:
        for ch in text:
            w = cells(ch)
            if x < 0 or x + w > len(self.cells):
                return
            self.cells[x] = ch
            if w == 2:
                self.cells[x + 1] = ""
            x += w

    def text(self) -> str:
        return "".join(self.cells)


class Diagram:
    """The sequence diagram, drawn line by line: `render(view)` gives blocks of lines, each with
    the JSON body it shows (None for the boxes and rules)."""

    WIDE = 15  # cells per participant: a box of 13 and a gap (odd: the lifeline sits mid-box)
    GAP = 3  # cells between the drawing and the words beside it
    BESIDE = 34  # the fewest cells the words get beside the drawing; else they go under it

    def __init__(self, columns: int | None = None) -> None:
        self.columns = columns or shutil.get_terminal_size((120, 40)).columns
        self.who: list[str] = list(ORDER)
        self.boxed = False  # the boxes are drawn above the lines now running

    @property
    def COL(self) -> int:  # a width, like WIDE
        """Cells per participant: WIDE, or narrower (odd, at least 9) so a narrow screen fits."""
        if self.columns >= len(self.who) * self.WIDE + self.GAP + self.BESIDE:
            return self.WIDE
        fit = (self.columns - 1) // len(self.who)
        return max(9, min(self.WIDE, fit if fit % 2 else fit - 1))

    @property
    def span(self) -> int:
        return len(self.who) * self.COL

    @property
    def room(self) -> int:
        """Cells for the words beside the drawing (below it on a narrow screen)."""
        beside = self.columns - self.span - self.GAP
        return beside if beside >= self.BESIDE else max(20, self.columns - 2)

    @property
    def beside(self) -> bool:
        return self.columns - self.span - self.GAP >= self.BESIDE

    def x(self, who: str) -> int:
        return self.who.index(who) * self.COL + self.COL // 2

    def lifelines(self) -> Canvas:
        row = Canvas(self.span)
        for who in self.who:
            row.put(self.x(who), "│")
        return row

    def line(self, row: Canvas, words: str = "") -> str:
        if not words:
            return row.text().rstrip()
        return (row.text() + " " * self.GAP + words).rstrip()

    def boxes(self) -> list[str]:
        inner = self.COL - 4  # odd, so the lifeline is in the middle
        top, one, two, bottom = (Canvas(self.span) for _ in range(4))
        for i, who in enumerate(self.who):
            start = i * self.COL
            first, second = BOX.get(who) or self._split(NAMES.get(who, who), inner)
            if who in BOX and width(second) > inner:
                second = ""  # "운동" says it in a narrow box
            top.put(start + 1, "┌" + "─" * inner + "┐")
            for row, name in ((one, first), (two, second)):
                name = cut(name, inner)
                left = (inner - width(name)) // 2
                row.put(start + 1, "│" + " " * inner + "│")
                row.put(start + 2 + left, name)
            bottom.put(start + 1, "└" + "─" * inner + "┘")
            bottom.put(self.x(who), "┬")
        return [r.text().rstrip() for r in (top, one, two, bottom)] + [self.line(self.lifelines())]

    @staticmethod
    def _split(name: str, inner: int) -> tuple[str, str]:
        if width(name) <= inner:
            return name, ""
        for sep in (" ", "-"):
            if sep in name:
                head, tail = name.split(sep, 1)
                return head, (sep if sep == "-" else "") + tail
        return take(name, inner), name[len(take(name, inner)) :]

    def rule(self, words: str, heavy: bool = True) -> str:
        bar = "━" if heavy else "─"
        head = f"{bar * 2} {words} "
        return head + bar * max(4, self.columns - width(head) - 1)

    def words(self, view: dict) -> list[str]:
        """What is written beside a message's arrow."""
        room = self.room
        head = f"{view['clock']}  {view['kind']}"
        if "took" in view and view["type"] != "note":
            head += f"  ({view['took']:.1f}초)"
        lines = wrap(head, room)
        for label, value in view.get("ids") or []:
            lines += wrap(f"{label} {value}", room)
        if view.get("reply_to"):
            lines += wrap(f"↩ {view['reply_to'][:8]}…의 답", room)
        for text in view.get("texts") or []:
            lines += wrap(text if masked(text) else f"“{text}”", room)
        for line in (view.get("data") or []) + (view.get("files") or []):
            lines += wrap(line, room)
        notes = [n for n in (view.get("via"), view.get("note")) if n]
        if notes:
            lines += wrap(" · ".join(notes), room)
        if JSON and view.get("body") is not None:
            for raw in json.dumps(fold(view["body"]), ensure_ascii=False, indent=2).splitlines():
                lines += wrap(raw, room)
        return lines

    def arrow(self, sender: str, receiver: str, answer: bool) -> Canvas:
        row = self.lifelines()
        a, b = self.x(sender), self.x(receiver)
        dash = "┄" if answer else "─"
        if a < b:
            row.put(a, "├" + dash * (b - a - 2) + "▶")
        else:
            row.put(b + 1, "◀" + dash * (a - b - 2) + "┤")
        return row

    def loop(self, at: str) -> tuple[Canvas, Canvas]:
        first, second = self.lifelines(), self.lifelines()
        x = self.x(at)
        first.put(x, "├──┐")
        second.put(x, "│◀─┘")
        return first, second

    def render(self, view: dict) -> list[tuple[list[str], Any]]:
        if view["type"] == "open":
            self.boxed = True
            turn = f" · turn {view['turn'][:8]}" if view.get("turn") else ""
            return [([self.rule(f"새 메시지 · {view['clock']}{turn}"), "", *self.boxes()], None)]
        if view["type"] == "close":
            self.boxed = False
            return [([self.rule(f"LG Home Agent가 답함 · {view['took']:.1f}초"), ""], None)]
        out: list[tuple[list[str], Any]] = []
        drawn = [view["at"]] if view["type"] == "note" else [view.get("from"), view.get("to")]
        new = [w for w in drawn if w and w not in self.who]
        if new or not self.boxed:
            self.who += [w for w in dict.fromkeys(new)]
            title = (
                "에이전트끼리 (채팅 밖)"
                if not self.boxed
                else "새 참여자: " + ", ".join(NAMES.get(w, w) for w in dict.fromkeys(new))
            )
            self.boxed = True
            out.append(([self.rule(title, heavy=False), "", *self.boxes()], None))
        words = self.words(view)
        if view["type"] == "note":
            rows = list(self.loop(view["at"]))
        else:
            rows = [self.arrow(view["from"], view["to"], view.get("dir") != "request")]
        lines: list[str] = []
        if self.beside:
            rows += [self.lifelines() for _ in range(max(0, len(words) - len(rows)))]
            words += [""] * (len(rows) - len(words))
            lines = [self.line(row, w) for row, w in zip(rows, words, strict=True)]
        else:  # a narrow screen: the words under the arrow, across the width
            lines = [self.line(row) for row in rows] + ["  " + w for w in words]
        lines.append(self.line(self.lifelines()))
        out.append((lines, view.get("body")))
        return out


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


DRAWN = set("│┌┐└┘├┤┬◀▶")  # a line with these is a row of the drawing


def html_line(line: str, drawing: int = 0) -> str:
    """A drawn line for the browser page. Non-ASCII characters of the drawing (its first `drawing`
    cells) sit in boxes of their cells, two for Hangul, so it lines up whatever font draws it (web
    fonts often lack box lines); the words beside it keep their own width (box lines still get one
    cell)."""
    limit = drawing if any(ch in DRAWN for ch in line) else 0
    out, used = [], 0
    for ch in line:
        w = cells(ch)
        if ord(ch) < 128 or (w == 2 and used >= limit):
            out.append(html.escape(ch))
        else:
            out.append(f'<i class="{"w" if w == 2 else "n"}">{html.escape(ch)}</i>')
        used += w
    return "".join(out)


def main() -> None:
    print("A2A 실제 통신 · 폰 채팅에 메시지를 보내면 오간 메시지가 그림으로 나와요 (Ctrl-C로 끝)")
    print(
        f"  ── 요청 · ┄┄ 답 · ‹…›는 로그에 남기지 않은 말·사진·기록 · 시간순으로 {HOLD:.0f}초 늦게"
        + ("" if JSON else " · --json이면 JSON 본문까지")
    )
    story, diagram = Story(), Diagram()
    for entry in ordered():
        for view in story.read(entry):
            for lines, _ in diagram.render(view):
                print("\n".join(lines), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
