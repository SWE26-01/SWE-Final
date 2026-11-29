"""The platform agents (config/agents.yaml) and the devices they own (config/devices.yaml), kept in
line with config.

At startup (`seed_platform_agents`) the database may come from an older home: the six agents and
thirteen devices before LG Home Agent took them all, say. Then
- a platform agent no longer in config is removed and its connection revoked (audit `remove`);
- an active connection naming a device no longer in devices.yaml is revoked (audit `reconcile`);
- a platform agent in config gets its name, space, owned devices and permissions from config (and
  its Agent Card later), and its active connection the `device:` permissions config gives it,
  except a device another active connection holds (audit `reconcile` when they change);
- a platform agent in config that was removed is restored (audit `restore`), and a new one is
  registered (audit `register`); both are connected with their free devices.
What a person decided stays: a platform agent someone disconnected stays disconnected, and a
device handed to a Studio agent stays with it.

While running, connecting a Studio agent that asks for some of LG Home Agent's devices moves just
those devices (`hand_over`, audit `handover`, docs/evening-scenario.md 5.2) instead of refusing;
when that agent is disconnected or removed they go back (`hand_back`, audit `handback`).
"""

from __future__ import annotations

import logging
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from agenthub.store import AgentRow, ConnectionRow, active_connection, audit, now, owners
from homeconfig import HomeConfig
from homeconfig.models import Caller

log = logging.getLogger("agenthub")

PLATFORM = "platform"  # the actor of what the Hub does by itself


def devices_named(permissions: list[str]) -> list[str]:
    """Devices a connection owns (device:) or may ask for (request:)."""
    return [p.split(":", 1)[1] for p in permissions if p.startswith(("device:", "request:"))]


def owned_devices(permissions: list[str]) -> list[str]:
    return [p.removeprefix("device:") for p in permissions if p.startswith("device:")]


def _with_devices(permissions: list[str], devices: list[str]) -> list[str]:
    """`permissions` with its device: entries replaced by `devices`, other entries kept."""
    return [p for p in permissions if not p.startswith("device:")] + [
        f"device:{d}" for d in devices
    ]


def _revoke(conn: ConnectionRow, by: str = PLATFORM) -> None:
    conn.active, conn.revoked_at, conn.revoked_by = False, now(), by


def _change(added: list[str], dropped: list[str]) -> str:
    parts = []
    if dropped:
        parts.append("-" + ", ".join(dropped))
    if added:
        parts.append("+" + ", ".join(added))
    return "config/devices.yaml: " + "; ".join(parts)


def _latest(db: Session, agent_id: str) -> ConnectionRow | None:
    return db.scalars(
        select(ConnectionRow)
        .where(ConnectionRow.agent_id == agent_id)
        .order_by(ConnectionRow.created_at.desc())
    ).first()


def seed_platform_agents(db: Session, config: HomeConfig) -> None:
    configured = {c.id: c for c in config.agents()}

    # Platform agents no longer in config/agents.yaml.
    stale = select(AgentRow).where(AgentRow.origin == PLATFORM, AgentRow.removed.is_(False))
    for row in db.scalars(stale).all():
        if row.id in configured:
            continue
        for conn in db.scalars(
            select(ConnectionRow).where(ConnectionRow.agent_id == row.id, ConnectionRow.active)
        ):
            _revoke(conn)
        row.removed, row.updated_at = True, now()
        audit(db, PLATFORM, "remove", row.id, detail="no longer in config/agents.yaml")

    # Other agents' connections naming devices that are gone.
    for conn in db.scalars(select(ConnectionRow).where(ConnectionRow.active)).all():
        if conn.agent_id in configured:
            continue
        gone = [d for d in devices_named(conn.permissions) if d not in config.devices]
        if gone:
            _revoke(conn)
            audit(
                db,
                PLATFORM,
                "reconcile",
                conn.agent_id,
                conn.id,
                detail="revoked: no longer in config/devices.yaml: " + ", ".join(gone),
            )
    db.flush()

    # The configured platform agents themselves.
    rows: dict[str, AgentRow] = {}
    for caller in configured.values():
        row = _platform_row(db, config, caller)
        if row is not None:
            rows[caller.id] = row
    db.flush()

    # Their connections: first let go of what config no longer gives them, then take the rest.
    conns = {i: active_connection(db, i) for i in rows}
    before = {i: owned_devices(c.permissions) for i, c in conns.items() if c is not None}
    for agent_id, conn in conns.items():
        if conn is not None:
            keep = [d for d in owned_devices(conn.permissions) if d in rows[agent_id].owned_devices]
            conn.permissions = _with_devices(conn.permissions, keep)
    db.flush()
    for agent_id, row in rows.items():
        conn = conns[agent_id]
        free = _free(db, row)
        if conn is None:
            if _reconnect(db, agent_id):
                _connect(db, row, configured[agent_id], free)
            continue
        conn.permissions = _with_devices(conn.permissions, free)
        conn.space = row.space
        added = [d for d in free if d not in before[agent_id]]
        dropped = [d for d in before[agent_id] if d not in free]
        if added or dropped:
            audit(db, PLATFORM, "reconcile", agent_id, conn.id, detail=_change(added, dropped))
        db.flush()
    db.commit()


def _platform_row(db: Session, config: HomeConfig, caller: Caller) -> AgentRow | None:
    owned = config.owned_by(caller.id)
    spaces = {config.devices[e].space for e in owned}
    space = spaces.pop() if len(spaces) == 1 else None
    perms = [f"device:{e}" for e in owned]
    row = db.get(AgentRow, caller.id)
    if row is None:
        row = AgentRow(
            id=caller.id,
            name=caller.name or caller.id,
            origin=PLATFORM,
            space=space,
            url=caller.url,
            owned_devices=owned,
            permissions=perms,
        )
        db.add(row)
        audit(db, PLATFORM, "register", caller.id, detail="platform agent (config/agents.yaml)")
        return row
    if row.origin != PLATFORM:
        log.warning(
            "%s is in config/agents.yaml but registered as %s: left as it is", row.id, row.origin
        )
        return None
    if row.removed:
        row.removed = False
        audit(db, PLATFORM, "restore", caller.id, detail="back in config/agents.yaml")
    row.name = caller.name or row.name or caller.id
    row.url, row.space, row.owned_devices, row.permissions = caller.url, space, owned, perms
    row.updated_at = now()
    return row


def _free(db: Session, row: AgentRow) -> list[str]:
    """The devices config gives `row` that no other active connection holds."""
    held = owners(db)
    return [d for d in row.owned_devices if held.get(d, row.id) == row.id]


def _reconnect(db: Session, agent_id: str) -> bool:
    """Connect a platform agent that has no active connection: unless a person disconnected it."""
    last = _latest(db, agent_id)
    return last is None or last.revoked_by == PLATFORM


def _connect(db: Session, row: AgentRow, caller: Caller, devices: list[str]) -> None:
    db.add(
        ConnectionRow(
            id=secrets.token_hex(8),
            agent_id=row.id,
            space=row.space,
            permissions=[f"device:{d}" for d in devices],
            token_hash=None,
            token_env=caller.token_env,
            created_by=PLATFORM,
        )
    )
    db.flush()


def hand_over(db: Session, row: AgentRow, devices: list[str], who: Caller) -> None:
    """Connecting a Studio agent: the platform agents' active connections let go of `devices`
    (only those) without being disconnected. Not committed: the caller's checks decide."""
    if row.origin != "studio" or not devices:
        return
    platform = select(AgentRow.id).where(AgentRow.origin == PLATFORM, AgentRow.id != row.id)
    query = select(ConnectionRow).where(ConnectionRow.active, ConnectionRow.agent_id.in_(platform))
    for conn in db.scalars(query).all():
        moving = [d for d in owned_devices(conn.permissions) if d in devices]
        if moving:
            keep = [d for d in owned_devices(conn.permissions) if d not in moving]
            conn.permissions = _with_devices(conn.permissions, keep)
            detail = f"{', '.join(moving)} -> {row.id}"
            audit(db, who.id, "handover", conn.agent_id, conn.id, detail=detail)
    db.flush()


def hand_back(db: Session, config: HomeConfig, conn: ConnectionRow, who: Caller) -> None:
    """A revoked connection's devices go back to the platform agent config gives them to, if it is
    connected and nobody else holds them now. Not committed."""
    db.flush()
    held = owners(db)
    back: dict[str, list[str]] = {}
    for device in owned_devices(conn.permissions):
        owner = config.owner_of(device)
        if owner is None or owner == conn.agent_id or device in held:
            continue
        row = db.get(AgentRow, owner)
        if row is not None and row.origin == PLATFORM and not row.removed:
            back.setdefault(owner, []).append(device)
    for owner, devices in back.items():
        target = active_connection(db, owner)
        if target is None:
            continue
        target.permissions = _with_devices(
            target.permissions, [*owned_devices(target.permissions), *devices]
        )
        detail = f"{', '.join(devices)} <- {conn.agent_id}"
        audit(db, who.id, "handback", owner, target.id, detail=detail)
    db.flush()
