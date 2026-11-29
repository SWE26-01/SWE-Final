"""Agent Studio (Main 2): a natural-language request becomes a checked agent, which the user
approves and Studio registers in the Agent Hub, which deploys it to the runtime.

POST /drafts runs "structure first, then fill in" (each step is in its own module):
1. input guard (harness.check_request): dangerous commands or injection -> `blocked`, no LLM call
2. fill the slots (filler.py): LangChain structured output, or the offline keyword filler. The LLM
   decides: `clarify` (its question and `options`), `unsupported` (its reason and the `outside`
   services it names; any named one makes the draft unsupported), or a draft with its data
   `sources` from the fixed list. Its words go through harness.check_text; an answer runs the
   pipeline again with the question it answers (compile.answer_hint).
3. compile (compile.py): a runtime-neutral AgentSpec, a routine or an assistant. Studio agents own
   no device; a request that needs one is `unsupported` (LG Home Agent owns every device). Code
   maps the sources to the Google login's scopes, the tools, `needs`, the summary and the guide.
4. build for the runtime (runtime.py: agent.json + AGENTS.md, harness.check_agent)
   Problems from 2-4 go back to the filler, at most MAX_REPAIRS more times, then `invalid`.
5. the user reviews the summary and files; POST /drafts/{id}/approve registers the agent in the
   Hub with its files and settings schema, and the Hub deploys it to the runtime (on AWS the cloud
   runtime): its card is live at once under `link`. Connecting it (permissions, settings, token) is
   the Hub's job. With STUDIO_GENERATED_DIR the files are also written there (a home runner that
   shares the folder, as in the local docker compose).
STUDIO_RUNTIME picks the runtime (runtime.py). No Skill Marketplace and no room agents.

Run: uvicorn studio.main:build --factory --port 8500 --env-file ../.env
     (database: PostgreSQL with POSTGRES_HOST, else studio.sqlite; see common/db.py)
"""

# No `from __future__ import annotations`: FastAPI reads the route annotations at runtime.
import hashlib
import logging
import os
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import URL, select
from sqlalchemy.orm import Session, sessionmaker

from common import edge
from common.cors import allow_dashboards
from common.db import add_missing_columns, database_url, ensure_database, make_engine
from common.edge import guard_edge
from common.logs import hide_tokens_in_server_logs
from homeconfig import HomeConfig, load_config
from homeconfig.models import Caller, Role
from studio.compile import (
    AgentSpec,
    Picks,
    answer_hint,
    apply_picks,
    compile_spec,
    decision_problems,
    needs_of,
    outdated,
    summarize,
)
from studio.filler import Filler, LangChainFiller, RuleFiller
from studio.harness import REQUEST_LIMIT, check_request
from studio.hubclient import HubClient, HubError
from studio.runtime import CARD_PATH, RunnerRuntime, Runtime, choose_runtime
from studio.slots import Slots
from studio.store import Base, DraftRow, now
from studio.templates import TEMPLATES, outside_reason

log = logging.getLogger("studio")

SESSION_CACHE_SECONDS = 30  # how long a person's session answer from the Hub is reused
MAX_REPAIRS = 2  # extra attempts after the first, with the problems fed back to the filler


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftRequest(_In):
    request: Annotated[str, Field(max_length=2000)]  # the harness enforces 500
    space: str | None = Field(default=None, description="room picked on screen (routines)")


class Answer(_In):
    answer: Annotated[str, Field(min_length=1, max_length=200)]


class CheckRequest(_In):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class FindingOut(BaseModel):
    code: str
    message: str
    excerpt: str


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    role: str


class DraftOut(BaseModel):
    id: str
    request: str
    picks: dict[str, Any]
    status: str
    filler: str
    attempts: int
    question: str | None
    options: list[str] | None = Field(
        default=None, description="clarify: the choices of a question Studio's code asked"
    )
    reason: str | None
    findings: list[FindingOut]
    errors: list[str]
    warnings: list[str]
    summary: list[str]
    permissions: list[str]
    settings: list[dict[str, Any]] = Field(
        default_factory=list, description="what the person fills in when connecting it"
    )
    needs: list[dict[str, Any]] = Field(
        default_factory=list,
        description="what has to be there before it works: [{kind: login, provider: google, "
        "service, scopes, why}], one per Google data source",
    )
    agent_id: str | None
    port: int | None
    spec: dict[str, Any] | None
    files: dict[str, str]
    created_at: datetime
    updated_at: datetime
    registered_at: datetime | None
    owner: str | None = None
    link: str | None = Field(default=None, description="approved: the agent's public A2A base")
    card_url: str | None = Field(default=None, description="approved: its public Agent Card")
    a2a_url: str | None = Field(default=None, description="approved: its public A2A endpoint")
    deploy: str | None = Field(
        default=None, description="approved: deployed to the runtime, or why not"
    )


class DraftFiles(BaseModel):
    draft_id: str
    agent_id: str
    files: dict[str, str]


def _out(row: DraftRow) -> DraftOut:
    return DraftOut(
        id=row.id,
        request=row.request,
        picks=row.picks,
        status=row.status,
        filler=row.filler,
        attempts=row.attempts,
        question=row.question,
        options=row.options,
        reason=row.reason,
        findings=[FindingOut(**f) for f in row.findings],
        errors=row.errors,
        warnings=row.warnings,
        summary=row.summary,
        permissions=(row.spec or {}).get("permissions", []),
        settings=(row.spec or {}).get("settings", []),
        needs=needs_of(row.spec),
        agent_id=row.agent_id,
        port=row.port,
        spec=row.spec,
        files=row.files,
        created_at=row.created_at,
        updated_at=row.updated_at,
        registered_at=row.registered_at,
        owner=row.owner,
        link=row.link,
        card_url=f"{row.link}{CARD_PATH}" if row.link else None,
        a2a_url=f"{row.link}/a2a/v1" if row.link else None,
        deploy=row.deploy,
    )


def _problem(code: int, reason_code: str, message: str, **extra: object) -> HTTPException:
    return HTTPException(code, {"reason_code": reason_code, "message": message, **extra})


def create_app(
    config: HomeConfig,
    filler: Filler,
    hub: HubClient,
    db_url: URL | str = "sqlite://",
    generated_dir: Path | None = None,
    runtime: Runtime | None = None,
    schedules: bool = False,
) -> FastAPI:
    """`generated_dir`: also write approved agents' files there (a runner sharing the folder).
    `schedules`: assistants may check by themselves on a schedule (SCHEDULED_CHECKS=on); off, a
    request for one makes an assistant that answers when asked, and says so."""
    runtime = runtime or RunnerRuntime()
    engine = make_engine(db_url)
    sessions = sessionmaker(engine, expire_on_commit=False)
    sessions_seen: dict[str, tuple[float, Caller]] = {}  # sha256(token) -> (until, caller)
    filler_name = (
        f"langchain:{filler.model}" if isinstance(filler, LangChainFiller) else filler.name
    )[:120]  # drafts.filler column

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        hide_tokens_in_server_logs()
        ensure_database(db_url)
        Base.metadata.create_all(engine)
        add_missing_columns(engine, Base.metadata)
        try:
            yield
        finally:
            hub.close()
            engine.dispose()

    app = FastAPI(title="Agent Studio", version="0.1.0", lifespan=lifespan)
    allow_dashboards(app, config)
    guard_edge(app, edge.STUDIO)  # requests through the cloud edge: allowed routes only

    def get_db() -> Iterator[Session]:
        with sessions() as db:
            yield db

    bearer = HTTPBearer(auto_error=False)

    def caller(cred: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Caller:
        """A config caller, or a person logged in to the Hub (the Hub is asked, then the answer is
        kept for SESSION_CACHE_SECONDS)."""
        if cred is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or unknown bearer token")
        found = config.caller_by_token(cred.credentials)
        if found is not None:
            return found
        key = hashlib.sha256(cred.credentials.encode()).hexdigest()
        hit = sessions_seen.get(key)
        if hit is not None and hit[0] > time.monotonic():
            return hit[1]
        try:
            me = hub.me(cred.credentials)
        except HubError as e:
            if e.status == 401:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED, "missing or unknown bearer token"
                ) from e
            raise _problem(503, "HUB", "cannot check the login with the Hub") from e
        who = Caller(id=me["id"], role=Role(me["role"]), token=cred.credentials)
        if len(sessions_seen) > 1000:
            sessions_seen.clear()
        sessions_seen[key] = (time.monotonic() + SESSION_CACHE_SECONDS, who)
        return who

    def a_user(who: Annotated[Caller, Depends(caller)]) -> Caller:
        if who.role is not Role.USER:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "user only")
        return who

    def reader(who: Annotated[Caller, Depends(caller)]) -> Caller:
        if who.role not in (Role.USER, Role.OPERATOR):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "user or operator only")
        return who

    def files_reader(who: Annotated[Caller, Depends(caller)]) -> Caller:
        """People and operators (like `reader`), and the runtime service, which deploys the files
        again after a restart (no disk is shared in the cloud)."""
        if who.role in (Role.USER, Role.OPERATOR) or (
            who.role is Role.SERVICE and who.id == "runtime"
        ):
            return who
        raise HTTPException(status.HTTP_403_FORBIDDEN, "user, operator or runtime only")

    DB = Annotated[Session, Depends(get_db)]
    User = Annotated[Caller, Depends(a_user)]
    Reader = Annotated[Caller, Depends(reader)]
    FilesReader = Annotated[Caller, Depends(files_reader)]

    def member(who: Caller) -> bool:
        """A Hub account: sees only its own drafts. Config callers see all of them."""
        return who.id not in config.callers

    def run_pipeline(db: Session, row: DraftRow, answered: str | None = None) -> None:
        """`answered`: the question Studio asked last, which the request's last line answers."""
        row.findings = [asdict(f) for f in check_request(row.request)]
        row.errors, row.warnings, row.summary, row.files = [], [], [], {}
        row.slots = row.spec = row.question = row.reason = row.agent_id = row.port = None
        row.options = None
        row.attempts = 0
        row.updated_at = now()
        if row.findings:
            row.status = "blocked"  # nothing reaches the LLM
            return
        picks = Picks.model_validate(row.picks or {})
        context = picks.hint() + answer_hint(answered)
        feedback: list[str] = []
        for attempt in range(1, MAX_REPAIRS + 2):
            row.attempts = attempt
            try:
                filled = filler.fill(row.request + context, feedback)
                slots = apply_picks(Slots.model_validate(filled.model_dump()), picks)
            except ValidationError as e:
                feedback = [f"form: {err['loc']}: {err['msg']}" for err in e.errors()][:5]
                continue
            except Exception as e:  # the LLM call itself failed: retrying the same call won't help
                log.warning("filler failed: %s", e.__class__.__name__)
                row.status, row.errors = "failed", [f"LLM call failed: {e.__class__.__name__}"]
                return
            row.slots = slots.model_dump()
            problems = decision_problems(slots)
            if not problems and slots.outcome == "clarify":
                row.status = "clarify"
                row.question = slots.question or "어느 공간의 기기인지 알려 주세요."
                row.options = slots.options or None
                return
            # Needing anything outside the sources means it cannot be built, whatever the outcome.
            if not problems and (slots.outcome == "unsupported" or slots.outside):
                row.status = "unsupported"
                row.reason = slots.reason or (
                    outside_reason(slots.outside)
                    if slots.outside
                    else "지금 지원하지 않는 요청이에요."
                )
                return
            spec, problems = (
                (None, problems) if problems else compile_spec(slots, config, row.suffix, schedules)
            )
            if spec is not None:
                files, problems = runtime.build(spec, row.id)
                if not problems:
                    row.status = "ready"
                    row.spec, row.files = spec.model_dump(), files
                    row.agent_id = spec.agent_id
                    row.summary = summarize(spec)
                    return
            feedback = problems
        row.status, row.errors = "invalid", feedback

    def find_draft(db: Session, draft_id: str, who: Caller) -> DraftRow:
        row = db.get(DraftRow, draft_id)
        if row is None or (member(who) and row.owner != who.id):
            raise _problem(404, "UNKNOWN_DRAFT", f"no draft {draft_id!r}")
        return row

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "filler": filler_name, "runtime": runtime.name}

    @app.get("/templates")
    async def list_templates(_: Reader) -> list[TemplateOut]:
        return [
            TemplateOut(id=t.id, name=t.name, description=t.description, role=t.role)
            for t in TEMPLATES.values()
        ]

    @app.post("/harness/check")
    async def harness_check(body: CheckRequest, _: Reader) -> list[FindingOut]:
        """What the input guard would refuse in `text` (for the screen and for demos)."""
        return [FindingOut(**asdict(f)) for f in check_request(body.text)]

    @app.post("/drafts", status_code=status.HTTP_201_CREATED)
    def create_draft(body: DraftRequest, db: DB, who: User) -> DraftOut:
        """From a sentence, optionally with a room picked on screen."""
        if not body.request.strip():
            raise _problem(422, "EMPTY", "write a request")
        if body.space is not None and body.space not in config.spaces:
            raise _problem(422, "UNKNOWN_SPACE", f"no space {body.space!r}")
        row = DraftRow(
            id=secrets.token_hex(8),
            request=body.request.strip(),
            picks=Picks(space=body.space).model_dump(),
            status="new",
            filler=filler_name,
            suffix=secrets.token_hex(2),
            owner=who.id,
        )
        db.add(row)
        run_pipeline(db, row)
        db.commit()
        return _out(row)

    @app.get("/drafts")
    def list_drafts(
        db: DB, who: Reader, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[DraftOut]:
        query = select(DraftRow).order_by(DraftRow.created_at.desc()).limit(limit)
        if member(who):
            query = query.where(DraftRow.owner == who.id)
        rows = db.scalars(query)
        return [_out(r) for r in rows]

    @app.get("/drafts/{draft_id}")
    def get_draft(draft_id: str, db: DB, who: Reader) -> DraftOut:
        return _out(find_draft(db, draft_id, who))

    @app.get("/drafts/{draft_id}/files")
    def draft_files(draft_id: str, db: DB, who: FilesReader) -> DraftFiles:
        """The files of an approved agent as they were registered (agent.json, AGENTS.md), for
        the runtime that runs it: a Studio in the cloud shares no disk with it."""
        row = find_draft(db, draft_id, who)
        if row.status != "registered" or not row.agent_id:
            raise _problem(409, "NOT_REGISTERED", f"draft {draft_id} is {row.status}")
        return DraftFiles(draft_id=row.id, agent_id=row.agent_id, files=row.files)

    @app.post("/drafts/{draft_id}/answer")
    def answer_draft(draft_id: str, body: Answer, db: DB, who: User) -> DraftOut:
        """Answer Studio's question (status `clarify`); the request is run again with it."""
        row = find_draft(db, draft_id, who)
        if row.status != "clarify":
            raise _problem(409, "NOT_ASKING", f"draft {draft_id} is {row.status}, not clarify")
        asked = row.question  # the LLM decides again from the request, the question and the answer
        answer = " ".join(body.answer.split())
        if not answer:
            raise _problem(422, "EMPTY", "write an answer")
        # The answer goes on its own line and always fits: the request gives way, not the answer.
        kept = row.request[: max(REQUEST_LIMIT - len(answer) - 1, 0)]
        row.request = "\n".join(filter(None, [kept, answer]))[:REQUEST_LIMIT]
        run_pipeline(db, row, asked)
        db.commit()
        return _out(row)

    @app.post("/drafts/{draft_id}/approve")
    def approve_draft(draft_id: str, db: DB, who: User) -> DraftOut:
        """The user approves: register in the Hub (as made by them) with the files, which the Hub
        deploys to the runtime. The agent starts private to its maker; they can share it in the
        Hub, and it acts only once someone connects it there."""
        row = find_draft(db, draft_id, who)
        if row.status != "ready" or row.spec is None:
            raise _problem(409, "NOT_READY", f"draft {draft_id} is {row.status}, not ready")
        spec = AgentSpec.model_validate(row.spec)
        # A draft from before room agents were dropped, or before data sources (a Google login
        # without scopes): the capability lock would refuse it anyway.
        if spec.template not in TEMPLATES or outdated(spec):
            raise _problem(
                409, "OUTDATED", "이 초안은 예전 방식으로 만들어졌어요. 요청을 다시 보내 주세요"
            )
        files, problems = runtime.build(spec, row.id)
        if problems:
            raise _problem(
                422, "HARNESS", "the rendered agent breaks a harness rule", problems=problems
            )
        target = None
        if generated_dir is not None:
            base = generated_dir.resolve()
            target = (base / spec.agent_id).resolve()
            if target.parent != base:
                raise _problem(422, "BAD_ID", f"agent id {spec.agent_id!r} leaves {base}")
            if target.exists():
                raise _problem(409, "EXISTS", f"{target} already exists")
        link = runtime.url(spec)
        try:
            registered = hub.register(
                {
                    "id": spec.agent_id,
                    "name": spec.display_name,
                    "description": spec.description,
                    "role": spec.role,
                    "space": spec.space,
                    "url": link,
                    "permissions": spec.permissions,
                    "settings_schema": spec.settings,
                    "spec_id": row.id,
                    "created_by": row.owner or who.id,
                    "files": files,
                }
            )
        except HubError as e:
            code = e.status if e.status in (409, 422) else 502
            raise _problem(code, "HUB", "the Hub did not register the agent", hub=e.detail) from e
        if target is not None:
            target.mkdir(parents=True)
            for name, text in files.items():
                (target / name).write_text(text, encoding="utf-8")
        row.status, row.files, row.port = "registered", files, None
        row.link = link
        row.deploy = str(registered.get("deploy") or "")[:120] or None
        row.registered_at = row.updated_at = now()
        db.commit()
        return _out(row)

    return app


def choose_filler(config: HomeConfig, env: dict[str, str] | None = None) -> Filler:
    """STUDIO_LLM=rules forces the offline filler; otherwise LangChain when a key is set."""
    env = dict(os.environ) if env is None else env
    key = env.get("STUDIO_LLM_API_KEY") or env.get("OPENROUTER_API_KEY")
    if env.get("STUDIO_LLM", "langchain") == "rules" or not key:
        return RuleFiller(config)
    return LangChainFiller(
        config,
        model=env.get("STUDIO_MODEL", "anthropic/claude-haiku-5.5"),
        api_key=key,
        base_url=env.get("STUDIO_LLM_BASE_URL", "https://openrouter.ai/api/v1"),
    )


def build() -> FastAPI:
    """App for `uvicorn studio.main:build --factory` (config files + environment)."""
    config = load_config()
    studio = config.callers.get("studio")
    token = studio.token if studio and studio.role is Role.SERVICE else None
    hub = HubClient.connect(os.environ.get("STUDIO_HUB_URL", "http://127.0.0.1:8400"), token)
    folder = os.environ.get("STUDIO_GENERATED_DIR")
    db_url = database_url("studio")
    return create_app(
        config,
        choose_filler(config),
        hub,
        db_url,
        Path(folder) if folder else None,
        choose_runtime(),
        schedules=os.environ.get("SCHEDULED_CHECKS", "off").strip().lower() == "on",
    )
