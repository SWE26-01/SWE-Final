"""Registering an agent under an id whose earlier registration was removed.

A removed agent keeps its row: its old connections (revoked when it was removed) and stars refer to
it by foreign key, so deleting the row breaks on PostgreSQL. A new registration under the same id
therefore takes the old row over and fills it like a fresh one."""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.orm import Session

from agenthub.store import AgentRow, StarRow, now


def _default(column) -> object:  # noqa: ANN001 (a Column)
    default = column.default
    if default is None:
        return None
    return default.arg(None) if default.is_callable else default.arg


def add_agent(db: Session, row: AgentRow) -> AgentRow:
    """Add a new (transient) agent row, or copy it onto the removed row with its id. Returns the
    row that is in the session. Stars of the earlier registration are dropped; its revoked
    connections stay as history."""
    old = db.get(AgentRow, row.id)
    if old is None:
        db.add(row)
        return row
    if not old.removed:
        raise ValueError(f"agent {row.id!r} is registered")
    for column in AgentRow.__table__.columns:
        if column.key == "id":
            continue
        value = getattr(row, column.key)
        setattr(old, column.key, _default(column) if value is None else value)
    old.removed = False
    old.created_at = old.updated_at = now()
    db.execute(delete(StarRow).where(StarRow.agent_id == old.id))
    return old
