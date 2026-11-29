"""The Hub's side of the cloud partner agents (spec/home-a2a.md 6, docs/evening-scenario.md 5.2).

An agent whose A2A base URL is on a host in HUB_PARTNER_HOSTS gets its Hub-issued token from the
Hub itself: `POST <base>/hub/connection {agent_id, token, hub_key}` right after the connection is
committed (the agent checks the token with POST /tokens/verify, using that token). The person's
screen then gets `token: null` and `launch: "handed_over"`; a failed handoff keeps the connection
and says why (`handover_failed: ...`). Disconnecting sends `DELETE <base>/hub/connection` with
`Bearer <hub_key>`. hub_key = HMAC-SHA256(HUB_SECRET, connection_id): computed, never stored; the
Hub signs its own calls to the agent with it (user.decision, agenthub/inbox.py).

Tokens and keys never reach a log line."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from agenthub.options import HubOptions
from agenthub.store import AgentRow
from homeconfig.loader import _on_host as on_host

log = logging.getLogger("agenthub")

HANDED_OVER = "handed_over"


class Partners:
    def __init__(self, options: HubOptions, agents_host: str | None = None) -> None:
        self.options = options
        self.agents_host = agents_host
        self._http: httpx.Client | None = None

    @property
    def http(self) -> httpx.Client:
        if self._http is None or self._http.is_closed:
            self._http = httpx.Client(transport=self.options.agent_transport, timeout=10)
        return self._http

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def is_partner(self, row: AgentRow | None) -> bool:
        return row is not None and self.options.is_partner(row.url)

    def base(self, row: AgentRow) -> str:
        return (on_host(row.url, self.agents_host) or "").rstrip("/")

    def a2a_url(self, row: AgentRow) -> str:
        """The agent's JSON-RPC endpoint: its card's A2A 1.0 interface, else <base>/a2a/v1."""
        for i in (row.card or {}).get("supportedInterfaces") or []:
            if (
                isinstance(i, dict)
                and str(i.get("protocolVersion")) == "1.0"
                and i.get("protocolBinding", "JSONRPC") == "JSONRPC"
                and isinstance(i.get("url"), str)
            ):
                return on_host(i["url"], self.agents_host) or i["url"]
        return f"{self.base(row)}/a2a/v1"

    def hand_over(self, row: AgentRow, connection_id: str, token: str | None) -> str | None:
        """Give a partner agent its token. None: not a partner agent (show the token as usual)."""
        if token is None or not self.is_partner(row):
            return None
        body = {
            "agent_id": row.id,
            "token": token,
            "hub_key": self.options.hub_key(connection_id),
        }
        try:
            r = self.http.post(f"{self.base(row)}/hub/connection", json=body)
        except httpx.HTTPError as e:
            log.warning("handover to %s failed: %s", row.id, e.__class__.__name__)
            return f"handover_failed: {e.__class__.__name__}"
        if r.status_code >= 400:
            log.warning("handover to %s failed: HTTP %d", row.id, r.status_code)
            return f"handover_failed: HTTP {r.status_code}"
        return HANDED_OVER

    def take_back(self, row: AgentRow | None, connection_id: str) -> None:
        """Tell a partner agent its connection is gone. Best effort: the token is revoked anyway."""
        if row is None or not self.is_partner(row):
            return
        headers = {"Authorization": f"Bearer {self.options.hub_key(connection_id)}"}
        try:
            r = self.http.delete(f"{self.base(row)}/hub/connection", headers=headers, timeout=5)
            if r.status_code >= 400:
                log.info("take back from %s: HTTP %d", row.id, r.status_code)
        except httpx.HTTPError as e:
            log.info("take back from %s failed: %s", row.id, e.__class__.__name__)

    def send(self, row: AgentRow, connection_id: str, message: dict[str, Any]) -> dict[str, Any]:
        """One A2A v1.0 SendMessage from the Hub to the agent, signed with its hub_key. Returns the
        JSON-RPC response object. Raises httpx.HTTPError or ValueError."""
        body = {
            "jsonrpc": "2.0",
            "id": message["messageId"],
            "method": "SendMessage",
            "params": {"message": message},  # blocking by default: the answer is the final Task
        }
        headers = {
            "Authorization": f"Bearer {self.options.hub_key(connection_id)}",
            "A2A-Version": "1.0",
        }
        r = self.http.post(self.a2a_url(row), json=body, headers=headers, timeout=60)
        r.raise_for_status()
        found = r.json()
        if not isinstance(found, dict):
            raise ValueError("not a JSON-RPC response")
        return found
