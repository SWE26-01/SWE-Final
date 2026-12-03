"""Draws the A2A wire log (scripts/a2a_log.sh pipes the services' log lines here).

`A2A-WIRE {json}` lines are the messages as they went over the wire (services/agenthub/wire.py,
partners/partners/wire.py). Each is shown as what was sent: its time, sender → receiver, the kind of
message with its id (the A2A messageId, a Task's id, a chat's turn) and what it said: the text parts
as they were sent (‹…› where the services masked them: every account not in A2A_WIRE_TEXT, and
photos and records always) and a DataPart as its type and fields. `--json` adds the whole JSON body
(long lists and texts fold unless `--full`). Lines come in the order of their own time (the two log
groups arrive in batches, so a line waits a few seconds for earlier ones). The Hub's request to LG
Home Agent's runner (/chat) opens a chat message and its answer closes it. scripts/a2a_view.py shows
the same in a browser page (`summarize` and `ordered` are shared). Standard library only.
"""

from __future__ import annotations

import heapq
import json
import os
import queue
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, TextIO

FULL = "--full" in sys.argv[1:]
JSON = "--json" in sys.argv[1:]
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


# Said in the head, or bookkeeping that says nothing on a slide: a summary keeps what was asked
# (fields, the device command), what came back (values, denied) and why it was refused.
QUIET = {
    "type",
    "action",
    "target",
    "requester",
    "subject",
    "trace",
    "sequence",
    "expires_at",
    "request_id",
    "granted",
    "accepted",
    "reason_code",
    "message",
}


def masked(value: Any) -> bool:
    """A value the services masked (‹…›): it says nothing in a one-line summary."""
    return isinstance(value, str) and value.startswith("‹") and value.endswith("›")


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
    code = data.get("reason_code")
    refused = data.get("accepted") is False or (isinstance(code, str) and code not in ("", "OK"))
    if refused:  # why it was refused is the point of the line
        bits.append(f"reason_code={code or 'REFUSED'}")
        if isinstance(data.get("message"), str) and not masked(data["message"]):
            bits.append(data["message"])
    for key, value in data.items():
        if key in QUIET or value in (None, "", [], {}) or masked(value):
            continue
        bits.append(f"{key}={value if isinstance(value, str) else compact(value)}")
    if not bits and kind == "결과":
        return ""  # an answer with nothing to say beyond its text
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
            line = describe(part["data"])
            if line:
                datas.append(line)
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
        out["ids"] = _ids(("turn", entry.get("turn") or body.get("turn")))
        if request:
            out["kind"] = "사용자 쿼리"
            out["texts"] = [body["message"]] if isinstance(body.get("message"), str) else []
            images = body.get("images")
            if images:
                out["files"] = [images if isinstance(images, str) else f"사진 {len(images)}장"]
        else:
            out["kind"] = "LG Home Agent의 답"
            out["texts"] = [body["reply"]] if isinstance(body.get("reply"), str) else []
        return out

    if url.startswith("/turns/"):  # LG Home Agent's door tools at the Hub
        out["ids"] = _ids(("turn", entry.get("turn")))
        if url.endswith("/cards"):
            out["kind"] = "list_agent_cards" if request else "A2A 카드"
            agents = body.get("agents") if isinstance(body.get("agents"), list) else []
            if not request:
                out["data"] = [
                    f"카드 {len(agents)}개 · "
                    + ", ".join(str(a.get("id")) for a in agents if isinstance(a, dict))
                ]
        elif url.endswith("/pass"):  # the Hub checks the person may use that agent: one line
            agent = NAMES.get(body.get("agent_id"), body.get("agent_id"))
            out["kind"] = "권한 검사 요청" if request else "권한 검사"
            if body.get("direct"):
                out["note"] = f"{agent} 통과"
            elif body.get("reason"):
                out["note"] = f"{agent} 거절: {body['reason']}"
            else:
                out["note"] = f"{agent}: Agent Hub가 전달"
        elif url.endswith("/answered"):
            out["kind"] = "결과 알림"
        elif request:
            out["kind"] = "ask_agent"
            out["texts"] = [body["request"]] if isinstance(body.get("request"), str) else []
            out["note"] = f"→ {NAMES.get(body.get('agent_id'), body.get('agent_id'))}" + (
                " · 사용자에게 바로 (for_person)" if body.get("for_person") else ""
            )
        else:
            out["kind"] = "ask_agent 결과"
            out["texts"] = [body["reply"]] if isinstance(body.get("reply"), str) else []
            home = body.get("home") or []
            out["note"] = ("답함" if body.get("answered") else f"답 없음: {body.get('reason')}") + (
                f" · 기기 요청 {len(home)}개" if home else ""
            )
        return out

    method = body.get("method")
    if request and method:  # A2A JSON-RPC
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        message = params.get("message") if isinstance(params.get("message"), dict) else {}
        out["kind"] = method
        out["ids"] = _ids(
            ("msg", message.get("messageId")),
            (
                "task",
                message.get("taskId") or (params.get("id") if method != "SendMessage" else ""),
            ),
            ("context", message.get("contextId")),
        )
        out["texts"], out["data"], out["files"] = _parts(message.get("parts"))
        meta = message.get("metadata")
        if isinstance(meta, dict) and meta.get("audience") == "home":
            out["note"] = "audience=home · 답은 LG Home Agent에게"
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
            out["ids"] = _ids(("task", task.get("id")), ("msg", said.get("messageId")))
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
        out["ids"] = _ids(("msg", message.get("messageId")), ("context", message.get("contextId")))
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
    """Ties each answer to its request (JSON-RPC id, or a door call's turn and path) and marks where
    a chat message opens and closes, so a view can say how long each took."""

    def __init__(self) -> None:
        self.sent: dict[tuple, tuple[float, str]] = {}
        self.chats: dict[str | None, float] = {}

    @staticmethod
    def _key(entry: dict) -> tuple:
        body = entry.get("body") if isinstance(entry.get("body"), dict) else {}
        rpc = body.get("jsonrpc") or body.get("method") or "result" in body or "error" in body
        if rpc and body.get("id") is not None:
            return (entry.get("src"), "rpc", str(body["id"]))
        return (entry.get("src"), "url", str(entry.get("url")), entry.get("turn"))

    def read(self, entry: dict) -> dict:
        """summarize(entry) with `took` (seconds since its request), `reply_to` (the request's
        message id), `opens` and `closes` (a chat message: its turn and, on close, its duration)."""
        seen = summarize(entry)
        stamp = when(entry)
        key = self._key(entry)
        chat = str(entry.get("url", "")).endswith("/chat")
        if entry.get("dir") == "request":
            mine = next((v for label, v in seen["ids"] if label == "msg"), "")
            self.sent[key] = (stamp, mine)
            if len(self.sent) > 500:
                self.sent.pop(next(iter(self.sent)))
            if chat:
                self.chats[entry.get("turn")] = stamp
                seen["opens"] = entry.get("turn") or ""
        else:
            asked = self.sent.pop(key, None)
            if asked is not None:
                seen["took"] = round(stamp - asked[0], 2)
                if asked[1]:
                    seen["reply_to"] = asked[1]
            if chat:
                began = self.chats.pop(entry.get("turn"), stamp)
                seen["closes"] = round(stamp - began, 1)
        return seen


# --- the terminal ----------------------------------------------------------------------------


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if ON else text


def name(agent: str) -> str:
    return paint(NAMES.get(agent, agent), f"1;{COLOURS.get(agent, '36')}")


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
        return paint(text, "35" if value.startswith(("‹", "… 외")) else "32")
    return paint(text, "33")


def render(value, indent: int = 0) -> list[str]:
    """Pretty JSON: small objects on one line, the rest indented, keys in cyan."""
    pad = "  " * indent
    if isinstance(value, (dict, list)):
        flat = json.dumps(value, ensure_ascii=False)
        if len(flat) + len(pad) <= ONE_LINE:
            if isinstance(value, dict):
                inner = ", ".join(
                    f"{paint(json.dumps(k, ensure_ascii=False), '36')}: {render(v)[0].strip()}"
                    for k, v in value.items()
                )
                return [f"{pad}{{{inner}}}"]
            return [f"{pad}[{', '.join(render(v)[0].strip() for v in value)}]"]
        lines = [pad + ("{" if isinstance(value, dict) else "[")]
        items = list(value.items()) if isinstance(value, dict) else [(None, v) for v in value]
        for i, (key, v) in enumerate(items):
            sub = render(v, indent + 1)
            if key is not None:
                label = paint(json.dumps(key, ensure_ascii=False), "36")
                sub[0] = f"{'  ' * (indent + 1)}{label}: {sub[0].strip()}"
            if i < len(items) - 1:
                sub[-1] += ","
            lines += sub
        return lines + [pad + ("}" if isinstance(value, dict) else "]")]
    return [pad + scalar(value)]


def said(text: str) -> str:
    return paint(text, "35") if masked(text) else paint(f"“{text}”", "1;32")


def show(entry: dict, seen: dict) -> None:
    pad = " " * 14
    if seen["kind"] == "권한 검사 요청":
        return  # its answer says it
    if seen["kind"] == "권한 검사":
        check = paint("─── 권한 검사 ───", "2")
        print(f"\n{paint(clock(entry.get('t')), '2')}  {check} {seen['note']}")
        return
    ids = "  ".join(f"{label} {value}" for label, value in seen["ids"])
    took = f" · {seen['took']:.1f}초" if "took" in seen else ""
    print(
        f"\n{paint(clock(entry.get('t')), '2')}  {name(entry.get('from', '?'))} "
        f"{paint('─▶', '1')} {name(entry.get('to', '?'))}  {paint(seen['kind'], '1;35')}"
        f"{paint(took, '2')}"
    )
    if ids:
        print(pad + paint(ids, "2"))
    if seen.get("reply_to"):
        print(pad + paint(f"↩ msg {seen['reply_to']}에 대한 답", "2"))
    for text in seen["texts"]:
        for line in said(text).splitlines() or [""]:
            print(pad + line)
    for line in seen["data"]:
        print(pad + paint(line, "36"))
    for line in seen["files"]:
        print(pad + paint(line, "35"))
    if seen["note"]:
        print(pad + paint(seen["note"], "2"))
    if JSON and entry.get("body") is not None:
        for row in render(fold(entry["body"]), 7):
            print(row)


def main() -> None:
    print(
        paint("A2A 실제 통신 · 폰 채팅에 메시지를 보내면 오간 메시지가 나와요 (Ctrl-C로 끝)", "2")
    )
    print(
        paint(
            f"  ‹…›는 로그에 남기지 않은 말·사진·기록이에요 · 시간순으로 {HOLD:.0f}초 늦게 보여요"
            + ("" if JSON else " · --json이면 JSON 본문까지"),
            "2",
        )
    )
    story = Story()
    for entry in ordered():
        seen = story.read(entry)
        if "opens" in seen:
            print("\n" + paint(f"━━━ 새 메시지 · {clock(entry.get('t'))} " + "━" * 48, "1"))
        show(entry, seen)
        if "closes" in seen:
            closing = f"━━━ LG Home Agent가 사용자에게 답함 · {seen['closes']:.1f}초 "
            print("\n" + paint(closing + "━" * 36, "1"))


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
