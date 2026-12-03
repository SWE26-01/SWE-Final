"""The Hub's part of the A2A wire log (../scripts/a2a_log.sh): what it sends and gets in a phone
chat, as the JSON that went over the wire, one `A2A-WIRE {json}` line each: the person's message
to LG Home Agent's runner and its answer, the cards and the asks of LG Home Agent's door tools, and
the A2A JSON-RPC to each agent with the Task that came back.

What no log may hold is masked before the line is written: people's words, answers and requests
become their length, photos their count, records their number. Only for the accounts listed in
`A2A_WIRE_TEXT` (login ids, comma separated, or `*` for every account: the demo shows them) the
words and answers are written as they were; photos and records stay masked for all.
A DataPart keeps its type, the conclusion labels agents may share and the device commands. Never
a header (the tokens). The lines go to the `agenthub.a2a` logger only (its handler:
main._a2a_lines).
"""

import json
import os
import re
from datetime import UTC, datetime
from typing import Any

from agenthub.turns import a2a_log

LINE_MAX = 8000  # characters of one line's JSON
WORDS = {"text", "reply", "request"}  # always someone's words
RECORD_KEYS = {"records", "record", "rows"}


def _said(value: str) -> bool:
    """A sentence rather than a code word ("advice", "OK"): words with spaces or Hangul."""
    return len(value) > 24 or re.search(r"[\s가-힣]", value) is not None


# What a DataPart may show in the log: the protocol's own keys (spec/home-a2a.md), the conclusion
# maps agents may share and the device commands; any other key, e.g. from an agent we do not know,
# is masked. A trace step keeps its four keys only.
DATA_KEYS = {
    # spec/home-a2a.md §3: the messages' fields (records and record stay masked, RECORD_KEYS)
    "type",
    "request_id",
    "requester",
    "subject",
    "fields",
    "granted_fields",
    "denied_fields",
    "values",
    "granted",
    "denied",
    "sequence",
    "expires_at",
    "source",
    "data",
    "accepted",
    "reason_code",
    "message",
    "target",
    "action",
    "device",
    "command",
    "value",
    "on_behalf_of",
    "results",
    "delegated_to",
    "proposal_id",
    "decision",
    "kind",
    "since",
    "limit",
    # the cloud agents' chat result: its trace (four keys a step) and the device changes it asked
    "trace",
    "home",
}
STEP_KEYS = ("from", "to", "kind", "label")


def _data(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, v in data.items():
        if key == "trace" and isinstance(v, list):
            out[key] = [{k: s.get(k) for k in STEP_KEYS} for s in v[:12] if isinstance(s, dict)]
        elif key in RECORD_KEYS:
            out[key] = f"‹기록 {len(v) if isinstance(v, list) else 1}건›"
        elif key in DATA_KEYS:
            out[key] = mask(v)
        else:
            out[key] = "‹데이터›"
    return out


def _parts(parts: list[Any], reveal: bool = False) -> list[Any]:
    return [
        {**mask({k: v for k, v in p.items() if k != "data"}, reveal), "data": _data(p["data"])}
        if isinstance(p, dict) and isinstance(p.get("data"), dict)
        else mask(p, reveal)
        for p in parts
    ]


def reveals(user: str | None) -> bool:
    """Whether this account's words may be written as they were (env A2A_WIRE_TEXT: login ids,
    or `*` for every account)."""
    listed = {u.strip() for u in os.environ.get("A2A_WIRE_TEXT", "").split(",") if u.strip()}
    return "*" in listed or (user is not None and user in listed)


def mask(value: Any, reveal: bool = False) -> Any:
    """`value` with what may not reach a log replaced by its size (with `reveal`, words stay)."""
    if isinstance(value, list):
        return [mask(v, reveal) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, v in value.items():
        if key == "parts" and isinstance(v, list):
            out[key] = _parts(v, reveal)
            continue
        if isinstance(v, str) and (key in WORDS or (key == "message" and _said(v))) and not reveal:
            out[key] = f"‹텍스트 {len(v)}자›"
        elif key == "raw" and isinstance(v, str):
            out[key] = f"‹파일 {len(v) * 3 // 4}B›"
        elif key == "images" and isinstance(v, list):
            out[key] = f"‹사진 {len(v)}장›"
        elif key in RECORD_KEYS:
            out[key] = f"‹기록 {len(v) if isinstance(v, list) else 1}건›"
        else:
            out[key] = mask(v, reveal)
    return out


def emit(**fields: Any) -> None:
    line = json.dumps(
        {"t": datetime.now(UTC).isoformat(), "src": "hub", **fields},
        ensure_ascii=False,
        default=str,
    )
    a2a_log.info("A2A-WIRE %s", line[:LINE_MAX])


def request(
    sender: str, to: str, method: str, url: str, body: Any, turn: str | None = None, reveal=False
):
    emit(
        dir="request",
        **{"from": sender},
        to=to,
        method=method,
        url=url,
        body=mask(body, reveal),
        turn=turn,
    )


def response(
    sender: str, to: str, status: int, url: str, body: Any, turn: str | None = None, reveal=False
):
    emit(
        dir="response",
        **{"from": sender},
        to=to,
        status=status,
        url=url,
        body=mask(body, reveal),
        turn=turn,
    )
