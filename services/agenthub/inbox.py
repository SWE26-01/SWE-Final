"""The Hub inbox: what agents tell people, and the proposals people accept or decline
(spec/home-a2a.md 5, docs/evening-scenario.md 5.1).

    POST /inbox                      an agent (config or Hub-issued token) -> 201 InboxItem
    GET  /inbox?run=&limit=50        people and operators: the latest items, oldest first
    POST /inbox/{id}/accept|decline  people -> InboxItem; 409 ALREADY_DECIDED, 410 PROPOSAL_EXPIRED,
                                     502 AGENT_UNREACHABLE (the proposal stays pending)

A decision continues the agent's proposal Task: the Hub sends A2A v1.0 `SendMessage` with the
Task's ids and one DataPart `{"type": "user.decision", "proposal_id", "decision"}` to the agent's
A2A endpoint, signed `Bearer <hub_key>` (agenthub/partners.py), and keeps the result DataPart
`{accepted, reason_code, message}` of the Task it gets back. The first person to decide wins.

Texts are what agents wrote for people (conclusions, no raw records); the Hub stores them only
here and never logs them.

An agent made in Studio writes to the person who added it to the home (`account`: the account of
its active connection); only that person (and config callers) sees it. What the home's other
agents write (the evening scenario) is for every person of the home (`account` empty)."""

# No `from __future__ import annotations`: FastAPI reads the route annotations at runtime.
import logging
import re
import secrets
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import JSON, DateTime, String, or_, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from agenthub.callers import Callers
from agenthub.partners import Partners
from agenthub.store import AgentRow, Base, active_connection, now

log = logging.getLogger("agenthub")

TEXT_LIMIT = 400
CLAIM_SECONDS = 90  # a decision in flight blocks other decisions on the same proposal this long
RUN = r"^[a-z0-9]{1,32}$"  # a scenario run id, e.g. evc0ffee
CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"
REQUEST_ID = r"^[A-Za-z0-9_.:/-]{1,128}$"
TASK_ID = r"^[A-Za-z0-9_.:-]{1,128}$"
REASON = r"^[A-Z][A-Z_]{0,39}$"


class InboxRow(Base):
    __tablename__ = "inbox"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    run: Mapped[str | None] = mapped_column(String(32), index=True)
    clock: Mapped[str | None] = mapped_column(String(5))
    agent: Mapped[str] = mapped_column(String(64), index=True)  # who wrote it (`from`)
    # The one person it is for (a Studio agent's own person); None: every person of the home.
    account: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    text: Mapped[str] = mapped_column(String(TEXT_LIMIT))
    request_id: Mapped[str | None] = mapped_column(String(128))
    # A proposal (all None for a plain message):
    proposal_id: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(String(80))
    steps: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    task_id: Mapped[str | None] = mapped_column(String(128))
    context_id: Mapped[str | None] = mapped_column(String(128))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str | None] = mapped_column(String(16))  # pending accepted declined expired
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- what agents post ----------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore")  # unknown fields are dropped, never stored


class ProposalIn(_Body):
    proposal_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
    title: Annotated[str, Field(min_length=1, max_length=80)]
    steps: Annotated[list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=6)]
    task_id: Annotated[str, Field(pattern=TASK_ID)]
    context_id: Annotated[str, Field(pattern=TASK_ID)]
    expires_at: AwareDatetime | None = None


class InboxPost(_Body):
    text: Annotated[str, Field(min_length=1, max_length=TEXT_LIMIT)]
    run: Annotated[str, Field(pattern=RUN)] | None = None
    clock: Annotated[str, Field(pattern=CLOCK)] | None = None
    request_id: Annotated[str, Field(pattern=REQUEST_ID)] | None = None
    proposal: ProposalIn | None = None


# --- what people see -----------------------------------------------------------------------------


class DecisionResult(BaseModel):
    accepted: bool
    reason_code: str
    message: str


class ProposalOut(BaseModel):
    proposal_id: str
    title: str
    steps: list[str]
    status: Literal["pending", "accepted", "declined", "expired"]
    decided_by: str | None
    decided_at: datetime | None
    result: DecisionResult | None


class InboxItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    ts: datetime
    run: str | None
    clock: str | None
    from_: str = Field(alias="from", description="the agent that wrote it")
    text: str
    request_id: str | None
    proposal: ProposalOut | None = Field(default=None, description="absent for a plain message")


def _aware(ts: datetime | None) -> datetime | None:
    if ts is not None and ts.tzinfo is None:  # SQLite gives naive datetimes back
        return ts.replace(tzinfo=UTC)
    return ts


def item_out(row: InboxRow) -> InboxItem:
    item = InboxItem(
        id=row.id,
        ts=_aware(row.ts),
        run=row.run,
        clock=row.clock,
        from_=row.agent,
        text=row.text,
        request_id=row.request_id,
    )
    if row.proposal_id is not None:
        item.proposal = ProposalOut(
            proposal_id=row.proposal_id,
            title=row.title or "",
            steps=row.steps or [],
            status=row.status or "pending",
            decided_by=row.decided_by,
            decided_at=_aware(row.decided_at),
            result=DecisionResult(**row.result) if row.result else None,
        )
    return item


# --- used by the scenario runner -----------------------------------------------------------------


def expire_due(db: Session) -> None:
    """Pending proposals past their expires_at become expired (not committed)."""
    rows = db.scalars(
        select(InboxRow).where(InboxRow.status == "pending", InboxRow.expires_at.is_not(None))
    ).all()
    for row in rows:
        if _aware(row.expires_at) <= now():
            _expire(row)


def _expire(row: InboxRow, message: str = "") -> None:
    row.status, row.claimed_at = "expired", None
    row.result = {"accepted": False, "reason_code": "EXPIRED", "message": message}


def pending_proposal(db: Session, agent: str, run: str) -> InboxRow | None:
    """The latest pending proposal `agent` posted in `run`."""
    expire_due(db)
    db.commit()
    return db.scalars(
        select(InboxRow)
        .where(InboxRow.agent == agent, InboxRow.run == run, InboxRow.status == "pending")
        .order_by(InboxRow.ts.desc())
    ).first()


def expire_runs_except(db: Session, run: str) -> None:
    """A new run: the proposals of earlier runs can no longer be decided (committed)."""
    rows = db.scalars(
        select(InboxRow).where(InboxRow.status == "pending", InboxRow.run != run)
    ).all()
    for row in rows:
        _expire(row)
    db.commit()


# --- reading the agent's answer ------------------------------------------------------------------


class Unreachable(Exception):
    pass


def _data_parts(holder: Any) -> list[dict]:
    parts = holder.get("parts") if isinstance(holder, dict) else None
    return [
        p["data"] for p in parts or [] if isinstance(p, dict) and isinstance(p.get("data"), dict)
    ]


def read_answer(rpc: dict[str, Any], decision: str) -> tuple[str, DecisionResult]:
    """(new status, result) from the agent's JSON-RPC answer to a user.decision."""
    error = rpc.get("error")
    if isinstance(error, dict):
        if error.get("code") == -32001:  # TaskNotFound: the agent forgot the proposal
            return "expired", DecisionResult(accepted=False, reason_code="EXPIRED", message="")
        raise Unreachable(f"A2A error {error.get('code')}")
    result = rpc.get("result") if isinstance(rpc.get("result"), dict) else {}
    task = result.get("task") if isinstance(result.get("task"), dict) else None
    if task is None and "status" in result:
        task = result
    found: list[dict] = []
    state = None
    if task is not None:
        for artifact in task.get("artifacts") or []:
            found += _data_parts(artifact)
        status_ = task.get("status") if isinstance(task.get("status"), dict) else {}
        state = status_.get("state")
        found += _data_parts(status_.get("message"))
    found += _data_parts(result.get("message"))
    data = next((d for d in found if "reason_code" in d or "accepted" in d), {})
    reason = data.get("reason_code")
    if not isinstance(reason, str) or not _is_reason(reason):
        reason = None
    if state == "TASK_STATE_CANCELED" or reason == "EXPIRED":
        message = str(data.get("message") or "")[:300]
        return "expired", DecisionResult(accepted=False, reason_code="EXPIRED", message=message)
    if state == "TASK_STATE_INPUT_REQUIRED":
        raise Unreachable(f"the agent did not take the decision ({reason or 'no reason'})")
    if state not in (None, "TASK_STATE_COMPLETED"):
        raise Unreachable(f"the proposal Task ended {state}")
    if reason is None:
        reason = "OK" if decision == "accept" else "DECLINED"
    accepted = data.get("accepted")
    return (
        "accepted" if decision == "accept" else "declined",
        DecisionResult(
            accepted=accepted if isinstance(accepted, bool) else reason == "OK",
            reason_code=reason,
            message=str(data.get("message") or "")[:300],
        ),
    )


def _is_reason(code: str) -> bool:
    return re.fullmatch(REASON, code) is not None


# --- routes --------------------------------------------------------------------------------------


def _problem(code: int, reason_code: str, message: str) -> HTTPException:
    return HTTPException(code, {"reason_code": reason_code, "message": message})


def register_inbox(
    app: FastAPI,
    get_db: Callable[[], Iterator[Session]],
    callers: Callers,
    partners: Partners,
) -> None:
    DB = Annotated[Session, Depends(get_db)]
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a: FastAPI) -> AsyncIterator[Any]:
        async with inner(a) as state:
            try:
                yield state
            finally:
                partners.close()

    app.router.lifespan_context = lifespan

    @app.post("/inbox", status_code=status.HTTP_201_CREATED, response_model_exclude_unset=True)
    def post_inbox(body: InboxPost, db: DB, who: callers.agent) -> InboxItem:
        """An agent writes to the people of this home: a message, or a proposal to decide. An
        agent made in Studio writes to its own person only."""
        p = body.proposal
        made = db.get(AgentRow, who.id)
        conn = (
            active_connection(db, who.id) if made is not None and made.origin == "studio" else None
        )
        row = InboxRow(
            id=secrets.token_hex(8),
            ts=now(),
            run=body.run,
            clock=body.clock,
            agent=who.id,
            account=conn.created_by if conn is not None else None,
            text=body.text,
            request_id=body.request_id,
        )
        if p is not None:
            row.proposal_id, row.title, row.steps = p.proposal_id, p.title, list(p.steps)
            row.task_id, row.context_id, row.status = p.task_id, p.context_id, "pending"
            row.expires_at = p.expires_at.astimezone(UTC) if p.expires_at else None
        db.add(row)
        db.commit()
        return item_out(row)

    @app.get("/inbox", response_model_exclude_unset=True)
    def list_inbox(
        db: DB,
        who: callers.reader,
        run: Annotated[str | None, Query(pattern=RUN)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[InboxItem]:
        """The latest `limit` items (of one scenario run), oldest first: a person's own and the
        home's."""
        expire_due(db)
        db.commit()
        query = select(InboxRow).order_by(InboxRow.ts.desc(), InboxRow.id.desc()).limit(limit)
        if run is not None:
            query = query.where(InboxRow.run == run)
        if not callers.is_config(who):
            query = query.where(or_(InboxRow.account.is_(None), InboxRow.account == who.id))
        return [item_out(r) for r in reversed(db.scalars(query).all())]

    def decide(item_id: str, decision: str, db: Session, who_id: str, config: bool) -> InboxItem:
        row = db.get(InboxRow, item_id)
        if row is None or (row.account is not None and row.account != who_id and not config):
            raise _problem(404, "UNKNOWN_ITEM", f"no inbox item {item_id!r}")
        if row.proposal_id is None:
            raise _problem(409, "NOT_A_PROPOSAL", "this item is a message, not a proposal")
        expire_due(db)
        db.commit()
        if row.status == "expired":
            raise _problem(410, "PROPOSAL_EXPIRED", "the proposal expired")
        stale = now() - timedelta(seconds=CLAIM_SECONDS)
        claimed = db.execute(
            update(InboxRow)
            .where(
                InboxRow.id == row.id,
                InboxRow.status == "pending",
                (InboxRow.claimed_at.is_(None)) | (InboxRow.claimed_at < stale),
            )
            .values(claimed_at=now())
            .execution_options(synchronize_session=False)
        ).rowcount
        db.commit()
        if claimed != 1:
            raise _problem(409, "ALREADY_DECIDED", "someone already decided this proposal")
        try:
            new_status, result = _ask_agent(db, row, decision)
        except Unreachable as e:
            db.refresh(row)
            row.claimed_at = None
            db.commit()
            log.warning("decision for %s not delivered: %s", row.agent, e)
            raise _problem(502, "AGENT_UNREACHABLE", f"{row.agent}: {e}") from e
        db.refresh(row)
        row.status, row.result, row.claimed_at = new_status, result.model_dump(), None
        row.decided_by, row.decided_at = who_id, now()
        db.commit()
        if new_status == "expired":
            raise _problem(410, "PROPOSAL_EXPIRED", "the proposal expired")
        return item_out(row)

    def _ask_agent(db: Session, row: InboxRow, decision: str) -> tuple[str, DecisionResult]:
        agent = db.get(AgentRow, row.agent)
        conn = active_connection(db, row.agent)
        if agent is None or agent.removed or conn is None or not agent.url:
            raise Unreachable("not connected")
        if not partners.options.secret:
            raise Unreachable("HUB_SECRET is not set")
        message = {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "taskId": row.task_id,
            "contextId": row.context_id,
            "parts": [
                {
                    "data": {
                        "type": "user.decision",
                        "proposal_id": row.proposal_id,
                        "decision": decision,
                    }
                }
            ],
        }
        try:
            rpc = partners.send(agent, conn.id, message)
        except (httpx.HTTPError, ValueError) as e:
            raise Unreachable(e.__class__.__name__) from e
        return read_answer(rpc, decision)

    @app.post("/inbox/{item_id}/accept", response_model_exclude_unset=True)
    def accept(item_id: str, db: DB, who: callers.person) -> InboxItem:
        return decide(item_id, "accept", db, who.id, callers.is_config(who))

    @app.post("/inbox/{item_id}/decline", response_model_exclude_unset=True)
    def decline(item_id: str, db: DB, who: callers.person) -> InboxItem:
        return decide(item_id, "decline", db, who.id, callers.is_config(who))
