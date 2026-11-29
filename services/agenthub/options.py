"""Settings of the Hub's evening-scenario features (docs/evening-scenario.md 8), from the root .env.

HUB_SECRET          hub_key = HMAC-SHA256(HUB_SECRET, connection_id) (spec/home-a2a.md 6)
HUB_PARTNER_HOSTS   agent hosts the Hub hands tokens to and plays the scenario with (comma list)
SCENARIO_TOKEN      the scenario runner -> those agents' POST /sim/*
HUB_SIGNUP_CODE     not empty: POST /auth/signup needs this `code`
HUB_DISCOVER_HOSTS  not empty: POST /agents/discover reads cards from these hosts only
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


def _hosts(raw: str | None) -> frozenset[str]:
    return frozenset(h.strip().lower() for h in (raw or "").split(",") if h.strip())


def host_in(url: str | None, hosts: frozenset[str]) -> bool:
    """The URL's host (or host:port) is one of `hosts`."""
    try:
        parts = urlsplit((url or "").strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    return host in hosts or (port is not None and f"{host}:{port}" in hosts)


@dataclass(frozen=True)
class HubOptions:
    secret: str = ""
    partner_hosts: frozenset[str] = frozenset()
    scenario_token: str = ""
    signup_code: str = ""
    discover_hosts: frozenset[str] = frozenset()
    # Tests: an httpx transport (sync and async) for the Hub's calls to agents (token handoff,
    # decisions, /sim/*, /health).
    agent_transport: Any = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> HubOptions:
        env = os.environ if env is None else env
        return cls(
            secret=env.get("HUB_SECRET", ""),
            partner_hosts=_hosts(env.get("HUB_PARTNER_HOSTS")),
            scenario_token=env.get("SCENARIO_TOKEN", ""),
            signup_code=env.get("HUB_SIGNUP_CODE", ""),
            discover_hosts=_hosts(env.get("HUB_DISCOVER_HOSTS")),
        )

    def hub_key(self, connection_id: str) -> str:
        """The Hub's key for one connection of a partner agent; computed, never stored."""
        if not self.secret:
            raise ValueError("HUB_SECRET is not set")
        return hmac.new(self.secret.encode(), connection_id.encode(), hashlib.sha256).hexdigest()

    def is_partner(self, url: str | None) -> bool:
        """An agent whose A2A base URL is on a partner host (and the Hub can sign as itself)."""
        return bool(self.secret) and host_in(url, self.partner_hosts)

    def may_discover(self, card_url: str) -> bool:
        return not self.discover_hosts or host_in(card_url, self.discover_hosts)

    def signup_allowed(self, code: str | None) -> bool:
        if not self.signup_code:
            return True
        return hmac.compare_digest((code or "").encode(), self.signup_code.encode())
