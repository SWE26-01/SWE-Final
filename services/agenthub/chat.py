"""People's chats with connected agents (Hub POST /agents/{id}/chat), one turn at a time.

- The home's own agents (LG Home Agent, `root`): the home runner's POST /chat
  (HUB_HOME_RUNNER_URL), which alone talks to them; each person has their own session there.
- Agents made in Studio: the runtime that runs them (HUB_LAUNCHER_URL, POST /chat). When it no
  longer runs a connected agent (a restart of the cloud runtime), the Hub launches it again with a
  new token once and retries.
Photos the person adds (data: URLs, at most 3) go with the words: in the runner's /chat body as
`images`, and to external agents as A2A v1.0 file parts (`raw` bytes with their `mediaType`).
They are never stored or logged, like the words.
- External A2A agents: A2A v1.0 `SendMessage` with one TextPart to the JSON-RPC interface their
  card advertises (stored as `a2a_url`; not always `<base>/a2a/v1`), header `A2A-Version: 1.0`,
  with the credentials their card asks for from the connection's settings; an agent the Hub
  handed its token to (HUB_PARTNER_HOSTS) gets `Bearer hub_key` instead. The `contextId` they
  answer with is kept per connection and person, so a conversation continues; a task that asks
  for more input is continued with its `taskId`. A task still SUBMITTED or WORKING is polled with
  `GetTask` for at most 90 seconds. The reply is the TextParts of the Message, or of the Task's
  artifacts, or of its status message (a question when it needs more input). A DataPart of the
  answer may carry the agent's own steps (`trace`: [{from, to, kind, label}]); `agent_steps`
  keeps only well-formed, short ones between known agents (the routed chat shows them).
Chat text is never stored or logged by the Hub.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, Session, mapped_column

from agenthub import wire
from agenthub.cards import card_location
from agenthub.context import problem
from agenthub.oauth import GoogleError
from agenthub.settings import card_credentials, schema_from_card
from agenthub.store import AgentRow, Base, ConnectionRow, now
from homeconfig.loader import _on_host as on_host

log = logging.getLogger("agenthub.chat")

A2A_HEADERS = {"A2A-Version": "1.0", "Accept": "application/json"}
WORKING = {"TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"}
ASKING = {"TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED"}
NO_TEXT = {
    "TASK_STATE_FAILED": "에이전트가 요청을 처리하지 못했어요.",
    "TASK_STATE_REJECTED": "에이전트가 요청을 거절했어요.",
    "TASK_STATE_CANCELED": "요청이 취소됐어요.",
    "TASK_STATE_INPUT_REQUIRED": "에이전트가 더 알려 달라고 해요.",
    "TASK_STATE_AUTH_REQUIRED": "에이전트가 추가 인증을 요구해요.",
}
NO_REPLY = "(에이전트가 글로 된 답을 보내지 않았어요)"
REPLY_MAX = 8000
STEPS_MAX = 8  # an agent's own trace steps the Hub keeps
STEP_KIND = re.compile(r"^[a-z][a-z0-9_.]{0,23}$")
STEP_LABEL_MAX = 80


class ChatContextRow(Base):
    """Where a person's conversation with an external agent stands (ids only, never text)."""

    __tablename__ = "chat_contexts"

    connection_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    context_id: Mapped[str | None] = mapped_column(String(200), default=None)
    task_id: Mapped[str | None] = mapped_column(String(200), default=None)  # asks for input
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def a2a_endpoint(card: dict[str, Any] | None) -> str | None:
    """The JSON-RPC URL of the card's A2A 1.0 interface (`supportedInterfaces[].url`)."""
    for i in (card or {}).get("supportedInterfaces") or []:
        if not isinstance(i, dict) or not isinstance(i.get("url"), str):
            continue
        version = str(i.get("protocolVersion"))
        binding = str(i.get("protocolBinding") or "JSONRPC").upper()
        if (version == "1.0" or version.startswith("1.0.")) and binding == "JSONRPC":
            return i["url"]
    return None


def apply_external_card(row: AgentRow, card: dict[str, Any], card_url: str | None = None) -> None:
    """An external agent's card: where the card and its A2A endpoint are, and what credentials it
    asks for (its securitySchemes) as the settings its person fills in."""
    if card_url:
        row.card_url = card_location(card_url)
    row.a2a_url = a2a_endpoint(card)
    row.settings_schema = schema_from_card(card) or None


def photo_parts(images: list[str]) -> list[dict[str, str]]:
    """data:image/<kind>;base64,<bytes> -> A2A v1.0 file parts: {raw, mediaType, filename}."""
    parts = []
    for i, url in enumerate(images, 1):
        head, _, raw = url.partition(",")
        kind = head.removeprefix("data:").removesuffix(";base64")
        ext = kind.split("/")[-1].replace("jpeg", "jpg")
        parts.append({"raw": raw, "mediaType": kind, "filename": f"photo-{i}.{ext}"})
    return parts


def _texts(parts: Any) -> list[str]:
    """The TextParts as they are (multi-line text and small tables included); empty ones skipped."""
    return [
        p["text"]
        for p in parts or []
        if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip()
    ]


def _raw_steps(parts: Any) -> list[Any]:
    """The `trace` lists of the DataParts among `parts` (not checked yet)."""
    found: list[Any] = []
    for p in parts or []:
        data = p.get("data") if isinstance(p, dict) else None
        if isinstance(data, dict) and isinstance(data.get("trace"), list):
            found += data["trace"]
    return found


def _raw_home(parts: Any) -> list[Any]:
    """The `home` lists of the DataParts among `parts`: the device changes an agent asked LG Home
    Agent for while answering (not checked yet)."""
    found: list[Any] = []
    for p in parts or []:
        data = p.get("data") if isinstance(p, dict) else None
        if isinstance(data, dict) and isinstance(data.get("home"), list):
            found += data["home"]
    return found


def task_home(task: dict[str, Any]) -> list[Any]:
    status = task.get("status") if isinstance(task.get("status"), dict) else {}
    found = _raw_home((status.get("message") or {}).get("parts"))
    for a in task.get("artifacts") or []:
        if isinstance(a, dict):
            found += _raw_home(a.get("parts"))
    return found


HOME_MAX = 6
_DEVICE = re.compile(r"^input_(boolean|select|number)\.[a-z0-9_]{1,64}$")
_OPTION = re.compile(r"^[a-z0-9_.-]{1,32}$")
_REASON = re.compile(r"^[A-Z][A-Z_]{0,39}$")


def home_changes(raw: list[Any]) -> list[dict[str, Any]]:
    """What an agent says it asked LG Home Agent to change, as the Hub passes it on: device ids,
    commands, values (an option name or a number) and the results; nothing else, at most
    HOME_MAX."""
    out: list[dict[str, Any]] = []
    for c in raw:
        if len(out) == HOME_MAX:
            break
        if not isinstance(c, dict):
            continue
        device, command, value = c.get("device"), c.get("command"), c.get("value")
        if not (isinstance(device, str) and _DEVICE.match(device)):
            continue
        if command not in ("TURN_ON", "TURN_OFF", "SET"):
            continue
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if (
            value is not None
            and not number
            and not (isinstance(value, str) and _OPTION.match(value))
        ):
            continue
        code = c.get("reason_code")
        out.append(
            {
                "device": device,
                "command": command,
                **({"value": value} if value is not None else {}),
                "accepted": c.get("accepted") is True,
                "reason_code": code if isinstance(code, str) and _REASON.match(code) else None,
            }
        )
    return out


def task_steps(task: dict[str, Any]) -> list[Any]:
    status = task.get("status") if isinstance(task.get("status"), dict) else {}
    found = _raw_steps((status.get("message") or {}).get("parts"))
    for a in task.get("artifacts") or []:
        if isinstance(a, dict):
            found += _raw_steps(a.get("parts"))
    return found


def agent_steps(raw: list[Any], known: set[str]) -> list[dict[str, str]]:
    """An agent's own steps as the Hub shows them: `from` and `to` known agent ids (or hub,
    root, user), a short `kind`, a one-line `label` of at most 80 characters; nothing else is
    copied. At most 8."""
    steps: list[dict[str, str]] = []
    for s in raw:
        if len(steps) == STEPS_MAX:
            break
        if not isinstance(s, dict):
            continue
        sender, to, kind, label = (s.get(k) for k in ("from", "to", "kind", "label"))
        if not all(isinstance(v, str) for v in (sender, to, kind, label)):
            continue
        label = " ".join(label.split())[:STEP_LABEL_MAX]
        if sender in known and to in known and STEP_KIND.match(kind) and label:
            steps.append({"from": sender, "to": to, "kind": kind, "label": label})
    return steps


def task_reply(task: dict[str, Any]) -> str:
    status = task.get("status") if isinstance(task.get("status"), dict) else {}
    state = str(status.get("state") or "")
    asked = _texts((status.get("message") or {}).get("parts"))
    made = [
        t
        for a in task.get("artifacts") or []
        if isinstance(a, dict)
        for t in _texts(a.get("parts"))
    ]
    texts = (asked or made) if state in ASKING else (made or asked)
    if not texts:
        agent_said = [
            m
            for m in task.get("history") or []
            if isinstance(m, dict) and m.get("role") == "ROLE_AGENT"
        ]
        texts = _texts(agent_said[-1].get("parts")) if agent_said else []
    return "\n".join(texts) or NO_TEXT.get(state, NO_REPLY)


class RpcError(Exception):
    def __init__(self, code: Any) -> None:
        super().__init__(f"JSON-RPC error {code}")
        self.code = code


class Chats:
    def __init__(
        self,
        *,
        home_runner: Any,
        runtime: Any,
        a2a: httpx.Client,
        settings: Any,
        google: Any,
        agents_host: str | None,
        revive: Callable[[Session, AgentRow, ConnectionRow], bool] | None = None,
        sign: Callable[[AgentRow, ConnectionRow], str | None] | None = None,
        poll_every: float = 1.0,
        budget: float = 90.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.home_runner, self.runtime, self.a2a = home_runner, runtime, a2a
        self.settings, self.google, self.agents_host = settings, google, agents_host
        self.revive, self.sign = revive, sign
        self.poll_every, self.budget, self.sleep, self.clock = poll_every, budget, sleep, clock

    def turn(
        self,
        db: Session,
        row: AgentRow,
        conn: ConnectionRow,
        user: str,
        message: str,
        images: list[str] | None = None,
        timeout: float = 180,
        turn: str | None = None,
        audience: str | None = None,
    ) -> tuple[str, str | None, list[Any], list[dict[str, Any]]]:
        """(reply, A2A task state for external agents, the agent's own trace steps unchecked:
        `agent_steps` filters them, the device changes it asked LG Home Agent for: `home_changes`
        checked them). `timeout`: how long a runner may take (the home's or the Studio runtime)."""
        if row.origin == "external":
            return self._external(db, row, conn, user, message, images or [], audience)
        runner = self.home_runner if row.origin == "platform" else self.runtime
        if runner is None:
            raise problem(
                503, "CHAT_UNAVAILABLE", "no runner to reach the agent (HUB_LAUNCHER_URL)"
            )
        body: dict[str, Any] = {"id": row.id, "session": f"hub-{user}", "message": message}
        port = _port(row.url)
        if port is not None:
            body = {"id": row.id, "port": port, "session": f"hub-{user}", "message": message}
        if images:
            body["images"] = list(images)
        if turn:  # LG Home Agent's door tools ask the Hub within this turn
            body["turn"] = turn
        where = f"{getattr(runner, 'base_url', '')}/chat"
        shown = wire.reveals(user)
        wire.request("hub", row.id, "POST", where, body, turn, shown)
        for again in (True, False):
            try:
                reply = runner.chat(body, timeout=timeout)
                wire.response(row.id, "hub", 200, where, {"reply": reply}, turn, shown)
                return reply, None, [], []
            except httpx.TimeoutException as e:
                raise problem(504, "AGENT_TIMEOUT", f"{row.id} did not answer in time") from e
            except httpx.HTTPStatusError as e:
                lost = e.response.status_code in (404, 409) and row.origin == "studio"
                if lost and again and self.revive is not None and self.revive(db, row, conn):
                    continue  # the runtime had lost it: launched again, ask once more
                log.warning("chat with %s failed: HTTP %s", row.id, e.response.status_code)
                if lost:
                    raise problem(
                        502, "AGENT_NOT_RUNNING", f"{row.id} is not running; connect it again"
                    ) from e
                raise problem(502, "AGENT_UNREACHABLE", f"{row.id} did not answer") from e
            except (httpx.HTTPError, ValueError) as e:
                log.warning("chat with %s failed: %s", row.id, e.__class__.__name__)
                raise problem(502, "AGENT_UNREACHABLE", f"{row.id} did not answer") from e
        raise AssertionError("unreachable")

    # --- external agents over A2A v1.0 ------------------------------------------------------------

    def _external(
        self,
        db: Session,
        row: AgentRow,
        conn: ConnectionRow,
        user: str,
        message: str,
        images: list[str],
        audience: str | None = None,
    ) -> tuple[str, str | None, list[Any], list[dict[str, Any]]]:
        url = row.a2a_url or a2a_endpoint(row.card)
        if not url:
            raise problem(
                422, "CHAT_UNAVAILABLE", f"{row.id}'s card offers no A2A 1.0 JSON-RPC interface"
            )
        url = on_host(url, self.agents_host) or url
        missing = self.settings.missing(row, conn)
        if missing:
            raise problem(
                409,
                "SETTINGS_MISSING",
                f"먼저 설정을 입력해 주세요: {', '.join(s.label for s in missing)}",
                names=[s.name for s in missing],
            )
        values = self.settings.values(conn)
        headers, params = card_credentials(row.card, values, lambda: self._google(conn, values))
        key = self.sign(row, conn) if self.sign is not None else None
        if key:  # a partner that got its token from the Hub: the Hub signs as itself
            headers["Authorization"] = f"Bearer {key}"
        ctx = db.get(ChatContextRow, (conn.id, user))
        if ctx is None:
            ctx = ChatContextRow(connection_id=conn.id, user_id=user)
            db.add(ctx)
        try:
            reply, state, context_id, task_id, steps, home = self._send(
                row.id, url, message, headers, params, ctx, images, audience
            )
        except RpcError as e:
            if not (ctx.context_id or ctx.task_id):
                raise problem(502, "AGENT_ERROR", f"{row.id} answered A2A error {e.code}") from e
            ctx.context_id = ctx.task_id = None  # its context is gone (a restart?): start afresh
            try:
                reply, state, context_id, task_id, steps, home = self._send(
                    row.id, url, message, headers, params, ctx, images, audience
                )
            except RpcError as again:
                raise problem(
                    502, "AGENT_ERROR", f"{row.id} answered A2A error {again.code}"
                ) from again
        ctx.context_id = context_id or ctx.context_id
        ctx.task_id = task_id
        ctx.updated_at = now()
        db.commit()
        return reply[:REPLY_MAX], state, steps, home_changes(home)

    def _google(self, conn: ConnectionRow, values: dict[str, Any]) -> str:
        login = next(
            (v for v in values.values() if isinstance(v, dict) and v.get("refresh_token")), None
        )
        if self.google is None or login is None:
            raise problem(409, "GOOGLE_NOT_CONNECTED", "Google 계정이 연결되지 않았어요")
        try:
            return self.google.access_token(conn.id, login["refresh_token"])[0]
        except GoogleError as e:
            raise problem(e.status, e.reason_code, e.message) from e

    def _send(
        self,
        agent: str,
        url: str,
        text: str,
        headers: dict[str, str],
        params: dict[str, str],
        ctx: ChatContextRow,
        images: list[str] | None = None,
        audience: str | None = None,
    ) -> tuple[str, str | None, str | None, str | None, list[Any], list[Any]]:
        """(reply, state, contextId, taskId to continue next time, the agent's trace steps, the
        device changes it asked LG Home Agent for). `audience` "home" (metadata): LG Home Agent
        asked, and the cloud agent answers it with conclusions and no record."""
        deadline = self.clock() + self.budget
        message: dict[str, Any] = {
            "messageId": uuid.uuid4().hex,
            "role": "ROLE_USER",
            "parts": [{"text": text}, *photo_parts(images or [])],
        }
        if ctx.context_id:
            message["contextId"] = ctx.context_id
        if ctx.task_id:
            message["taskId"] = ctx.task_id
        if audience:
            message["metadata"] = {"audience": audience}
        result = self._rpc(
            agent,
            url,
            "SendMessage",
            {"message": message},
            headers,
            params,
            self.budget,
            wire.reveals(ctx.user_id),
        )
        if isinstance(result.get("message"), dict):
            answer = result["message"]
            reply = "\n".join(_texts(answer.get("parts"))) or NO_REPLY
            parts = answer.get("parts")
            return reply, None, answer.get("contextId"), None, _raw_steps(parts), _raw_home(parts)
        task = result.get("task")
        if not isinstance(task, dict):
            raise problem(
                502, "AGENT_UNREACHABLE", f"{agent} answered neither a task nor a message"
            )
        delay = self.poll_every
        while _state(task) in WORKING:
            left = deadline - self.clock()
            if left <= 0 or not task.get("id"):
                raise problem(504, "AGENT_TIMEOUT", f"{agent} is still working after 90 seconds")
            self.sleep(min(delay, left))
            delay = min(delay * 2, 5.0)
            task = self._rpc(
                agent,
                url,
                "GetTask",
                {"id": task["id"]},
                headers,
                params,
                min(15.0, left + 1),
                wire.reveals(ctx.user_id),
            )
        state = _state(task) or None
        return (
            task_reply(task),
            state,
            task.get("contextId"),
            task.get("id") if state in ASKING else None,
            task_steps(task),
            task_home(task),
        )

    def _rpc(
        self,
        agent: str,
        url: str,
        method: str,
        params: dict[str, Any],
        headers: dict[str, str],
        query: dict[str, str],
        timeout: float,
        reveal: bool = False,
    ) -> dict[str, Any]:
        body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}
        wire.request("hub", agent, "POST", url, body, reveal=reveal)
        try:
            r = self.a2a.post(
                url,
                json=body,
                headers=A2A_HEADERS | headers,
                params=query or None,
                timeout=timeout,
                follow_redirects=False,
            )
        except httpx.TimeoutException as e:
            raise problem(504, "AGENT_TIMEOUT", f"{agent} did not answer in time") from e
        except httpx.HTTPError as e:
            log.warning("A2A %s to %s failed: %s", method, agent, e.__class__.__name__)
            raise problem(502, "AGENT_UNREACHABLE", f"{agent} did not answer") from e
        if r.status_code in (401, 403):
            raise problem(
                502, "AGENT_UNAUTHORIZED", f"{agent} refused the Hub's call: check its settings"
            )
        try:
            data = r.json() if r.status_code == 200 else None
        except ValueError:
            data = None
        wire.response(agent, "hub", r.status_code, url, data, reveal=reveal)
        if not isinstance(data, dict):
            log.warning("A2A %s to %s: HTTP %s, not JSON-RPC", method, agent, r.status_code)
            raise problem(502, "AGENT_UNREACHABLE", f"{agent} did not answer over A2A")
        if data.get("error") is not None:
            error = data["error"]
            code = error.get("code") if isinstance(error, dict) else None
            log.warning("A2A %s to %s: error %s", method, agent, code)
            raise RpcError(code)
        result = data.get("result")
        if not isinstance(result, dict):
            raise problem(502, "AGENT_UNREACHABLE", f"{agent} answered no result")
        return result


def _state(task: dict[str, Any]) -> str:
    status = task.get("status")
    return str(status.get("state") or "") if isinstance(status, dict) else ""


def _port(url: str | None) -> int | None:
    try:
        return urlparse(url or "").port
    except ValueError:
        return None
