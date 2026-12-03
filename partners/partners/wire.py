"""The A2A wire log (../scripts/a2a_log.sh): every A2A request this agent sends and the answer it
gets, as the JSON-RPC that went over the wire, one `A2A-WIRE {json}` line each.

The A2A client's traffic (agent.py `a2a_http`: context.query to the other agents, device.control
to LG Home Agent) and the messages LG Home Agent sends this agent itself in a chat turn, with the
Task that answers them (server.py, `inbound`); never the Hub's, the Collector's or the LLM's. What
may not be logged is masked before the line is written: text parts (people's words, answers),
files (photos) and records become their size; a DataPart keeps its type, the conclusion labels
other agents may read and the device commands. LG Home Agent's messages keep their words when the
Hub says the person's are shown (its pass check's `wire_text`, the Hub's A2A_WIRE_TEXT); files and
records stay masked. Headers (the tokens) are never logged.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("partners.wire")
LINE_MAX = 8000  # characters of one line's JSON
RECORD_KEYS = {"records", "record", "rows"}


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
        if key == "text" and isinstance(v, str) and not reveal:
            out[key] = f"‹텍스트 {len(v)}자›"
        elif key == "raw" and isinstance(v, str):
            out[key] = f"‹파일 {len(v) * 3 // 4}B›"
        elif key in RECORD_KEYS:
            out[key] = f"‹기록 {len(v) if isinstance(v, list) else 1}건›"
        else:
            out[key] = mask(v, reveal)
    return out


def emit(**fields: Any) -> None:
    line = json.dumps({"t": datetime.now(UTC).isoformat(), **fields}, ensure_ascii=False)
    log.info("A2A-WIRE %s", line[:LINE_MAX])


def _json(content: bytes) -> Any:
    try:
        return json.loads(content or b"null")
    except ValueError:
        return f"‹JSON이 아닌 본문 {len(content)}B›"


def hooks(agent_id: str, root_url: str, ports: dict[int, str]) -> dict[str, list[Any]]:
    """httpx event hooks for the A2A client: the request and its answer, masked, as lines."""

    def peer(url: httpx.URL) -> str:
        if str(url).startswith(root_url.rstrip("/")):
            return "root"
        return ports.get(urlsplit(str(url)).port or 0, url.host)

    async def on_request(request: httpx.Request) -> None:
        try:
            if request.url.path.endswith("/a2a/v1"):
                to = peer(request.url)
                emit(
                    src=agent_id,
                    dir="request",
                    **{"from": agent_id},
                    to=to,
                    method=request.method,
                    url=str(request.url),
                    body=mask(_json(request.content)),
                )
        except Exception:  # noqa: BLE001 - the log never stops a message
            pass

    async def on_response(response: httpx.Response) -> None:
        try:
            if response.request.url.path.endswith("/a2a/v1"):
                await response.aread()
                emit(
                    src=agent_id,
                    dir="response",
                    **{"from": peer(response.request.url)},
                    to=agent_id,
                    status=response.status_code,
                    url=str(response.request.url),
                    body=mask(_json(response.content)),
                )
        except Exception:  # noqa: BLE001
            pass

    return {"request": [on_request], "response": [on_response]}


def inbound(agent_id: str, url: str, turn: Any, body: bytes, status: int | None = None) -> None:
    """LG Home Agent's own A2A message to this agent in a chat turn (`status` None), or this
    agent's answer to it, as one line. `turn`: the pass check's {turn_id, wire_text}."""
    try:
        shown = bool(turn.get("wire_text")) if isinstance(turn, dict) else False
        common = {
            "src": agent_id,
            "url": url,
            "body": mask(_json(body), shown),
            "turn": turn.get("turn_id") if isinstance(turn, dict) else None,
        }
        if status is None:
            emit(dir="request", **{"from": "root"}, to=agent_id, method="POST", **common)
        else:
            emit(dir="response", **{"from": agent_id}, to="root", status=status, **common)
    except Exception:  # noqa: BLE001 - the log never stops a message
        pass
