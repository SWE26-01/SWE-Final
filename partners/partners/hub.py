"""The Agent Hub and the Event Collector, as a partner agent uses them.

Hub (spec/home-a2a.md §6, docs/evening-scenario.md §5): the Hub hands this agent its token with
`POST /hub/connection`; with that token the agent verifies callers (`POST /tokens/verify`) and
LG Home Agent's pass for one chat turn (`POST /turns/verify`: LG Home Agent sends the person's
question itself), reads which agents may see which of its fields (`GET /runtime/acl/<self>`),
finds peers (`GET /runtime/peers`) and posts chat messages and proposals (`POST /inbox`).

Collector: one event per message, with the fields of services/collector/events.py only: never a
text, never a context value. Events are posted in the background; the Collector being down never
breaks the agent.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx

log = logging.getLogger(__name__)

VERIFY_TTL = 10.0  # seconds a verified caller token is trusted without asking the Hub again
ACL_TTL = 5.0
EVENT_KEYS = (
    "dir",
    "to",
    "from",
    "type",
    "request_id",
    "on_behalf_of",
    "action",
    "fields",
    "accepted",
    "reason_code",
    "rule",
)  # services/collector/events.py, minus the free-text `message` and `error`


class HubError(Exception):
    """The Hub could not be asked (down, or this agent has no token yet)."""


class HubRefused(HubError):
    """The Hub answered 401/403: the token used to ask is not (or no longer) valid."""


class HubLink:
    def __init__(self, base_url: str | None, agent_id: str, http: httpx.AsyncClient) -> None:
        self.base_url = base_url
        self.agent_id = agent_id
        self.http = http
        self.token: str | None = None
        self.hub_key: str | None = None
        self.connection_id: str | None = None
        self._verified: dict[str, tuple[str | None, float]] = {}
        self._passes: dict[str, tuple[dict[str, Any] | None, float]] = {}
        self._acl: dict[str, list[str]] = {}
        self._acl_at = 0.0

    @property
    def ready(self) -> bool:
        return self.token is not None

    def is_hub(self, bearer: str) -> bool:
        return self.hub_key is not None and hmac.compare_digest(
            bearer.encode(), self.hub_key.encode()
        )

    async def _call(self, method: str, path: str, token: str, body: Any = None) -> Any:
        if not self.base_url:
            raise HubError("no HUB_URL")
        try:
            res = await self.http.request(
                method,
                f"{self.base_url}{path}",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=5.0,
            )
        except httpx.HTTPError as e:
            raise HubError(f"{path}: {e.__class__.__name__}") from None
        if res.status_code in (401, 403):
            raise HubRefused(f"{path}: HTTP {res.status_code}")
        if res.status_code >= 400:
            raise HubError(f"{path}: HTTP {res.status_code}")
        return res.json()

    # --- the token handoff -------------------------------------------------------------------

    async def accept_handoff(self, agent_id: str, token: str, hub_key: str) -> None:
        """Keep the token only if the Hub says it is an active token of this agent."""
        if agent_id != self.agent_id:
            raise PermissionError("agent_id is not this agent")
        try:  # the token authenticates its own check (the Hub accepts its tokens as callers)
            found = await self._call("POST", "/tokens/verify", token, {"token": token})
        except HubRefused:
            raise PermissionError("the Hub does not accept this token") from None
        if not found.get("active") or found.get("agent_id") != self.agent_id:
            raise PermissionError("the Hub does not know this token for this agent")
        self.token, self.hub_key = token, hub_key
        self.connection_id = found.get("connection_id")
        self._verified.clear()
        self._passes.clear()
        self._acl, self._acl_at = {}, 0.0

    def drop(self) -> None:
        self.token = self.hub_key = self.connection_id = None
        self._verified.clear()
        self._passes.clear()
        self._acl, self._acl_at = {}, 0.0

    # --- runtime -----------------------------------------------------------------------------

    async def verify(self, bearer: str) -> str | None:
        """Agent id of an active Hub-issued token, else None. Raises HubError if it cannot ask."""
        hit = self._verified.get(bearer)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        if self.token is None:
            raise HubError("not connected to the Hub")
        found = await self._call("POST", "/tokens/verify", self.token, {"token": bearer})
        agent = found.get("agent_id") if found.get("active") else None
        self._verified[bearer] = (agent, time.monotonic() + (VERIFY_TTL if agent else 2.0))
        if len(self._verified) > 256:
            self._verified.pop(next(iter(self._verified)))
        return agent

    async def verify_pass(self, bearer: str) -> dict[str, Any] | None:
        """LG Home Agent's pass for one chat turn, made out to this agent ({turn_id, wire_text}),
        else None. Raises HubError if it cannot ask."""
        hit = self._passes.get(bearer)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        if self.token is None:
            raise HubError("not connected to the Hub")
        found = await self._call("POST", "/turns/verify", self.token, {"token": bearer})
        turn = None
        if isinstance(found, dict) and found.get("active") and found.get("agent_id") == "root":
            turn = {"turn_id": found.get("turn_id"), "wire_text": found.get("wire_text") is True}
        self._passes[bearer] = (turn, time.monotonic() + (VERIFY_TTL if turn else 2.0))
        if len(self._passes) > 64:
            self._passes.pop(next(iter(self._passes)))
        return turn

    async def acl(self) -> dict[str, list[str]]:
        """Who may read which of this agent's fields; the last answer if the Hub is down."""
        if time.monotonic() - self._acl_at < ACL_TTL or self.token is None:
            return self._acl
        try:
            found = await self._call("GET", f"/runtime/acl/{self.agent_id}", self.token)
        except HubError as e:
            log.warning("acl: %s (keeping the last answer)", e)
            return self._acl
        if isinstance(found, dict):
            self._acl = {
                k: [f for f in v if isinstance(f, str)]
                for k, v in found.items()
                if isinstance(v, list)
            }
            self._acl_at = time.monotonic()
        return self._acl

    async def peers(self) -> dict[str, str]:
        if self.token is None:
            return {}
        try:
            found = await self._call("GET", "/runtime/peers", self.token)
        except HubError:
            return {}
        return (
            {k: v for k, v in found.items() if isinstance(v, str)}
            if isinstance(found, dict)
            else {}
        )

    async def post_inbox(self, item: dict[str, Any]) -> dict[str, Any]:
        if self.token is None:
            raise HubError("not connected to the Hub")
        return await self._call("POST", "/inbox", self.token, item)


class EventLog:
    """Collector events, posted in the background with this agent's own Hub token."""

    def __init__(
        self, base_url: str | None, agent_id: str, http: httpx.AsyncClient, hub: HubLink
    ) -> None:
        self.base_url = base_url
        self.agent_id = agent_id
        self.http = http
        self.hub = hub
        self._pending: set[asyncio.Task[None]] = set()

    def emit(self, **event: Any) -> None:
        line = {k: v for k, v in event.items() if k in EVENT_KEYS and v not in (None, [], {})}
        line["ts"] = datetime.now(UTC).isoformat()
        line["agent"] = self.agent_id
        log.info(
            "%s %s %s %s %s",
            line["dir"],
            line.get("to") or line.get("from") or "-",
            line.get("type") or line.get("rule") or "-",
            line.get("request_id") or "-",
            line.get("reason_code") or "",
        )
        if not self.base_url or self.hub.token is None:
            return
        task = asyncio.create_task(self._post(line, self.hub.token))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _post(self, line: dict[str, Any], token: str) -> None:
        try:
            await self.http.post(
                f"{self.base_url}/events",
                json=line,
                headers={"Authorization": f"Bearer {token}"},
                timeout=2.0,
            )
        except httpx.HTTPError:
            pass  # the Collector being down must never break the agent

    async def drain(self, timeout: float = 2.0) -> None:
        """Wait for the events posted so far (so a scene's flow is complete when it returns)."""
        if self._pending:
            await asyncio.wait(set(self._pending), timeout=timeout)
