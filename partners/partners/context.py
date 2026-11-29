"""Context sharing (spec/home-a2a.md §3, §4.1-4.2), the same rules as the home agent's plugin
(agents/home-a2a-plugin/src/core.ts `Publisher`, `ContextStore`).

Publisher side: only the agent's shared fields (`provides`) ever leave it, and of those only the
fields the person approved for the requester in the Hub (`context:<self>.<field>`, read from
`GET /runtime/acl/<self>`). Receiver side: an update whose sequence does not grow per source, or
that has expired, is refused as STALE.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any


def now_ms() -> int:
    return int(time.time() * 1000)


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def result(accepted: bool, reason_code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"accepted": accepted, "reason_code": reason_code, "message": message, **extra}


@dataclass
class Publisher:
    agent_id: str
    subject: str
    provides: tuple[str, ...]
    ttl_sec: int = 3600
    acl: dict[str, list[str]] = field(default_factory=dict)  # requester -> fields (from the Hub)
    subscribers: dict[str, list[str]] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)  # last published values
    # Clock-seeded so a restarted publisher keeps sending sequences its subscribers accept.
    sequence: int = field(default_factory=now_ms)
    expires_at: str = field(default_factory=lambda: iso(datetime.fromtimestamp(0, UTC)))

    def allowed(self, requester: str, fields: list[str]) -> tuple[list[str], list[str]]:
        mine = set(self.acl.get(requester, ())) & set(self.provides)
        granted = [f for f in fields if f in mine]
        return granted, [f for f in fields if f not in mine]

    def subscribe(self, requester: str, fields: list[str]) -> dict[str, Any]:
        granted, denied = self.allowed(requester, fields)
        if granted:
            self.subscribers[requester] = granted
        else:
            self.subscribers.pop(requester, None)
        code = "FIELD_NOT_ALLOWED" if denied else "OK"
        return result(
            bool(granted),
            code,
            f"granted {','.join(granted) or 'nothing'}",
            granted_fields=granted,
            denied_fields=denied,
        )

    def unsubscribe(self, requester: str) -> dict[str, Any]:
        self.subscribers.pop(requester, None)
        return result(True, "OK", "unsubscribed")

    def query(self, requester: str, fields: list[str], values: dict[str, Any]) -> dict[str, Any]:
        """`values` are this agent's current conclusions; only granted fields are answered."""
        granted, denied = self.allowed(requester, fields)
        expires = iso(datetime.now(UTC) + timedelta(seconds=self.ttl_sec))
        return result(
            bool(granted),
            "FIELD_NOT_ALLOWED" if denied else "OK",
            "context snapshot",
            values={f: values.get(f) for f in granted},
            granted=granted,
            denied=denied,
            sequence=self.sequence,
            expires_at=expires,
        )

    def changes(self, values: dict[str, Any]) -> dict[str, Any]:
        """Fields whose value differs from what was last published (unknown values skipped)."""
        return {
            k: v
            for k, v in values.items()
            if k in self.provides and v is not None and self.state.get(k) != v
        }

    def publish(self, changes: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """One context.update per subscriber, with its granted ∩ changed fields only."""
        unknown = [k for k in changes if k not in self.provides]
        if unknown:
            raise ValueError(f"not a shared field: {unknown}")
        self.state.update(changes)
        self.sequence = max(self.sequence + 1, now_ms())
        self.expires_at = iso(datetime.now(UTC) + timedelta(seconds=self.ttl_sec))
        out: dict[str, dict[str, Any]] = {}
        for requester, subscribed in sorted(self.subscribers.items()):
            granted, _ = self.allowed(requester, subscribed)  # re-checked: grants can be revoked
            data = {f: changes[f] for f in granted if f in changes}
            if data:
                out[requester] = {
                    "type": "context.update",
                    "source": self.agent_id,
                    "subject": self.subject,
                    "sequence": self.sequence,
                    "expires_at": self.expires_at,
                    "data": data,
                }
        return out


@dataclass
class ContextStore:
    """Fields received from other agents, kept only for the `reads` this agent asked for."""

    reads: tuple[str, ...]  # "<agent>.<field>"
    last: dict[str, int] = field(default_factory=dict)  # source -> last accepted sequence
    values: dict[str, tuple[Any, datetime]] = field(default_factory=dict)  # "<a>.<f>" -> value

    def accept(self, update: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        source, sequence = update.get("source"), update.get("sequence")
        expires = parse_time(update.get("expires_at"))
        data = update.get("data")
        if not isinstance(sequence, int) or expires is None or not isinstance(data, dict):
            return result(False, "BAD_REQUEST", "sequence, expires_at and data are required")
        previous = self.last.get(source)
        if previous is not None and sequence <= previous:
            return result(False, "STALE", "sequence did not grow")
        if expires <= now:
            return result(False, "STALE", "expired")
        self.last[source] = sequence
        for name, value in data.items():
            key = f"{source}.{name}"
            if key in self.reads:
                self.values[key] = (value, expires)
        return result(True, "OK", "accepted")

    def put(self, source: str, values: dict[str, Any], expires_at: Any) -> None:
        """Answers of a context.query this agent asked for."""
        expires = parse_time(expires_at) or datetime.now(UTC)
        for name, value in values.items():
            key = f"{source}.{name}"
            if key in self.reads and value is not None:
                self.values[key] = (value, expires)

    def get(self, key: str, now: datetime | None = None) -> Any:
        hit = self.values.get(key)
        if hit is None or hit[1] <= (now or datetime.now(UTC)):
            return None
        return hit[0]

    def clear(self) -> None:
        """A new run forgets the values but keeps the sequences (they only grow)."""
        self.values.clear()
