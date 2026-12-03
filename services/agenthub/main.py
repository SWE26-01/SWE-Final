"""Agent Hub (Main 2): the registry of the home's agents and the place where the user connects them.

- Registry and discovery: platform agents (config/agents.yaml) are seeded at startup; Studio
  registers the agents it creates (POST /agents); an external agent signs up with its Agent Card
  URL (POST /agents/discover). GET /agents searches by name, skill, space and role.
- Connections: the user approves an agent's permissions (POST /connections). The Hub checks that
  every device has exactly one owner, issues a per-agent token and stores only its hash.
  DELETE /connections/{id} revokes the token, the permissions and the device ownership at once.
- Runtime checks: POST /tokens/verify, GET /ownership and GET /runtime/* answer the Gateway and the
  agents. The Hub manages and routes; the agent that owns a device still makes the final decision.
- Running (agenthub/runtime_client.py): HUB_LAUNCHER_URL is the runtime of Studio's agents (on
  AWS the cloud runtime). Studio's registration carries the agent's files and the Hub deploys them
  at once; connecting hands the token, the person's settings and the connection id to the runtime,
  which starts it; disconnecting stops it, removing removes it. The token is passed once and only
  its hash stays here. HUB_HOME_RUNNER_URL is the home's runner (LG Home Agent's chats).
- Settings and Google (agenthub/settings.py, agenthub/oauth.py): what an agent needs per install,
  sealed with a key from HUB_SECRET; a Google login whose refresh token never leaves the Hub.
- Chats (agenthub/chat.py): POST /agents/{id}/chat reaches any connected agent, external ones
  over A2A v1.0; nothing of the conversation is stored or logged. POST /agents/root/chat is the
  home's main conversation: the Hub picks who answers each message (agenthub/router.py), LG Home
  Agent or another agent the person can see, and connects that one first if it is not yet (its
  context: grants only, never a device).
- People: anyone can sign up (POST /auth/signup) and log in (POST /auth/login); the session token
  is a Bearer token like the config callers' (agenthub/accounts.py). An account sees the home's own
  agents, its own, the shared ones (the catalog: GET /agents?shared=true) and whatever is connected
  now. It can share what it made (POST /agents/{id}/share), star any agent it sees, and install
  (connect) them. Config callers (home_user, dashboard, services, agents) see everything.
- Monitoring: GET /agents/{id}/activity joins the Hub's own record of the agent (registered,
  connected ...) with the requests it took part in, from the Event Collector's GET /flows.

Run: uvicorn agenthub.main:build --factory --port 8400 --env-file ../.env
     (database: PostgreSQL with POSTGRES_HOST, else hub.sqlite; see common/db.py)
"""

# No `from __future__ import annotations`: FastAPI reads the common.auth annotations at runtime.
import asyncio
import logging
import os
import secrets
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import URL, func, select
from sqlalchemy.orm import Session, sessionmaker

from agenthub import oauth, wire
from agenthub import settings as connection_settings
from agenthub.accounts import check_password, expired, hash_password, new_session
from agenthub.callers import make_callers
from agenthub.cards import CARD_PATH, CardError, CardInfo, fetch_card, read_card
from agenthub.chat import Chats, a2a_endpoint, agent_steps, apply_external_card, home_changes
from agenthub.context import Options, Routes
from agenthub.inbox import register_inbox
from agenthub.kakao import Kakao, KakaoError, KakaoLoginRow, safe_next
from agenthub.options import HubOptions
from agenthub.partners import Partners
from agenthub.reconcile import hand_back, hand_over, seed_platform_agents
from agenthub.registry import add_agent
from agenthub.router import ROOT as HOME_AGENT
from agenthub.router import Candidate, Router, candidate
from agenthub.runtime_client import NOT_DEPLOYED, RuntimeClient, StudioFiles
from agenthub.scenario import register_scenarios
from agenthub.settings import (
    ConnectionSettings,
    Sealer,
    SettingName,
    SettingsSchema,
    SettingValue,
    dump_schema,
    google_entry,
    schema_of,
)
from agenthub.store import (
    AgentRow,
    AuditRow,
    Base,
    ConnectionRow,
    SessionRow,
    StarRow,
    UserRow,
    active_connection,
    audit,
    now,
    owners,
    renew_agent,
    token_hash,
)
from agenthub.turns import PASS_PREFIX, Turn, Turns, a2a_log, log_step
from common.auth import make_auth
from common.cors import allow_dashboards
from common.db import add_missing_columns, database_url, ensure_database, make_engine
from common.edge import HUB as HUB_EDGE
from common.edge import guard_edge
from common.logs import hide_tokens_in_server_logs
from homeconfig import HomeConfig, load_config
from homeconfig.models import Caller, EntityId, FieldName, Role

log = logging.getLogger("agenthub")

AgentId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=64)]
# device:<entity> owns and commands a device; request:<entity> may ask its owner (through the Root
# Agent) to control it; context:<agent>.<field> reads another agent's context.
Permission = Annotated[
    str,
    Field(
        pattern=r"^((device|request):[a-z_]+\.[a-z0-9_]+|context:[a-z0-9][a-z0-9_-]*\.[a-z][a-z0-9_]*)$",
        max_length=140,
    ),
]


# Login ids: lower case, digits and _, shown as @id. Config caller ids and these are not available.
UserId = Annotated[str, Field(pattern=r"^[a-z0-9_]{3,20}$")]
RESERVED_IDS = {"platform", "admin", "root", "studio", "runtime", "hub", "system", "anonymous"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignupRequest(_In):
    username: UserId
    name: Annotated[str, Field(min_length=1, max_length=40)]
    password: Annotated[str, Field(min_length=6, max_length=128)]
    code: Annotated[str, Field(max_length=64)] | None = None  # HUB_SIGNUP_CODE, when it is set


class KakaoStartRequest(_In):
    next: Annotated[str, Field(max_length=300)] | None = None  # a path on the screens' site
    code: Annotated[str, Field(max_length=64)] | None = None  # HUB_SIGNUP_CODE, when it is set
    origin: Annotated[str, Field(max_length=200)] | None = None  # the screens' site


class KakaoCallbackRequest(_In):
    code: Annotated[str, Field(min_length=1, max_length=2000)]
    state: Annotated[str, Field(min_length=1, max_length=4000)]


class LoginRequest(_In):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    password: Annotated[str, Field(min_length=1, max_length=128)]


class ShareRequest(_In):
    shared: bool


class StarRequest(_In):
    starred: bool


# A photo the person adds to a chat: a data: URL of a JPEG, PNG, WebP or GIF (about 3 MB at most).
Photo = Annotated[
    str,
    Field(
        max_length=4_000_000,
        pattern=r"^data:image/(jpeg|png|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$",
    ),
]


TurnId = Annotated[str, Field(pattern=r"^[a-z0-9-]{8,64}$")]
HOME_REPLY_MAX = 1200  # characters of a cloud agent's answer to LG Home Agent
CustomAgentId = Annotated[str, Field(pattern=r"^custom-[a-z0-9-]{1,48}$")]


class RouteRequest(_In):
    message: Annotated[str, Field(min_length=1, max_length=2000)]
    photos: Annotated[int, Field(ge=0, le=3)] = Field(
        default=0, description="POST /agents/root/route: how many photos come with the message"
    )


class ChatRequest(RouteRequest):
    agent_id: AgentId | None = Field(
        default=None,
        description="POST /agents/root/chat: who answers, as POST /agents/root/route said "
        "(skips routing when the caller may see that agent)",
    )
    images: Annotated[list[Photo], Field(max_length=3)] = Field(
        default_factory=list,
        description="photos with the message, for the agent that answers (never stored or logged)",
    )
    turn: TurnId | None = Field(
        default=None,
        description="POST /agents/root/chat: the screen's id for this message's turn, so it can "
        "ask GET /turns/{id} who is talking while it waits",
    )


class RouteOut(BaseModel):
    agent_id: str = Field(description="who will answer: root or another agent")
    agent_name: str
    reason: str | None = Field(default=None, description="the router's short reason (Korean)")
    will_connect: bool = Field(description="the Hub will connect it for the person first")
    needs_setup: bool = Field(
        default=False,
        description="it needs settings in the Hub first: LG Home Agent will say so instead",
    )


class ConnectedAgent(BaseModel):
    id: str
    name: str
    permissions: list[str] = Field(description="what was granted: context: fields only")


class TraceStep(BaseModel):
    """One step of how the answer came about (Korean label; never a value or chat text)."""

    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from", description="agent id, or hub, root, user")
    to: str
    kind: str = Field(description="route, catalog, connect, a2a, chat, records, context, rule ...")
    label: str


class CardSkillView(BaseModel):
    name: str
    description: str = ""
    examples: list[str] = []
    photos: bool = False


class AgentCardView(BaseModel):
    id: str
    name: str
    description: str = ""
    skills: list[CardSkillView] = []


class TurnCards(BaseModel):
    agents: list[AgentCardView]


def card_skills(card: dict[str, Any] | None) -> list[CardSkillView]:
    """An A2A Agent Card's skills as people (and LG Home Agent) read them: name, description,
    examples and whether it takes photos; the machine tags (request:, context:, field: ...) are
    left out."""
    skills = []
    for s in (card or {}).get("skills") or []:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str):
            continue
        examples = [e[:80] for e in s.get("examples") or [] if isinstance(e, str)][:4]
        modes = [m for m in s.get("inputModes") or [] if isinstance(m, str)]
        skills.append(
            CardSkillView(
                name=s["name"][:80],
                description=str(s.get("description") or "")[:300],
                examples=examples,
                photos=any(m.startswith("image/") for m in modes),
            )
        )
    return skills[:12]


class CustomAgentIn(_In):
    url: Annotated[str, Field(min_length=1, max_length=500)] = Field(
        description="the agent's address or its Agent Card address; the home reads it itself"
    )


class AskIn(_In):
    agent_id: AgentId
    request: Annotated[str, Field(min_length=1, max_length=2000)]
    for_person: bool = Field(
        default=False,
        description="the person asked to see their own records: the agent's answer goes to them "
        "as it is; otherwise a cloud agent answers LG Home Agent with conclusions (`reply`)",
    )


class HomeChange(BaseModel):
    change: str = Field(description='in the devices\' words, e.g. "침실 에어컨 온도 26"')
    done: bool
    reason_code: str | None = None


class AskOut(BaseModel):
    agent_id: str
    agent_name: str | None = None
    answered: bool
    reason: str | None = Field(default=None, description="why it did not answer")
    home: list[HomeChange] = Field(
        default_factory=list, description="the device changes it asked LG Home Agent for"
    )
    reply: str | None = Field(
        default=None,
        description="a cloud agent's answer to LG Home Agent: conclusions, no record value; LG "
        "Home Agent combines the answers into its own",
    )
    note: str | None = None


class PassIn(_In):
    agent_id: AgentId


class PassOut(BaseModel):
    agent_id: str
    agent_name: str | None = None
    direct: bool = Field(
        description="LG Home Agent sends this agent the A2A message itself, to `url` with `token`"
    )
    url: str | None = Field(default=None, description="the agent's A2A 1.0 JSON-RPC interface")
    token: str | None = Field(
        default=None, description="Bearer for that agent and this turn only (never logged)"
    )
    reason: str | None = Field(default=None, description="why the agent cannot be asked")


class AnsweredIn(_In):
    agent_id: AgentId
    answered: bool
    trace: list[Any] = Field(default_factory=list, max_length=32)
    home: list[Any] = Field(default_factory=list, max_length=32)


class PassCheck(BaseModel):
    active: bool
    agent_id: str | None = None
    turn_id: str | None = None
    wire_text: bool = False


class ConsultedAnswer(BaseModel):
    """The agent the Hub asked in LG Home Agent's chat, and its answer to the person."""

    agent_id: str
    agent_name: str
    reply: str
    state: str | None = None


class ChatReply(BaseModel):
    reply: str
    state: str | None = Field(
        default=None, description="external agents: the A2A task state (TASK_STATE_...)"
    )
    agent_id: str | None = Field(default=None, description="who answered")
    agent_name: str | None = Field(default=None, description="its name in the Hub")
    routed: bool = Field(
        default=False,
        description="POST /agents/root/chat: the Hub passed the message to another agent",
    )
    reason: str | None = Field(
        default=None, description="why the router picked that agent (short Korean), or null"
    )
    connected: list[ConnectedAgent] = Field(
        default_factory=list, description="agents the Hub connected for this turn"
    )
    trace: list[TraceStep] = Field(
        default_factory=list,
        description="POST /agents/root/chat: how the answer came about, in order (the Hub's "
        "steps and the answering agent's own)",
    )
    consulted: list[ConsultedAnswer] = Field(
        default_factory=list,
        description="POST /agents/root/chat: the agents LG Home Agent asked and their answers to "
        "the person, in order (shown before LG Home Agent's own `reply`)",
    )


class RunResult(BaseModel):
    request_id: str = Field(description="follow it in the Collector: GET /flows/{request_id}")
    results: list[dict] = Field(description="what the Root Agent answered for each request")


class AgentRegistration(_In):
    """What Studio sends for an agent it created (studio/main.py `approve`)."""

    id: AgentId
    name: Annotated[str, Field(min_length=1, max_length=80)]
    description: Annotated[str, Field(max_length=300)] = ""
    role: Literal["room", "home", "external"]
    space: str | None = None
    url: Annotated[str, Field(max_length=300)] | None = None
    skills: Annotated[list[str], Field(max_length=10)] = []
    owned_devices: list[EntityId] = []
    provided_fields: list[FieldName] = []
    permissions: list[Permission] = []
    spec_id: Annotated[str, Field(max_length=64)] | None = None
    created_by: Annotated[str, Field(max_length=64)] | None = None  # who approved it in Studio
    settings_schema: SettingsSchema = []  # what its person fills in when connecting it
    # The runtime's files (agent.json, AGENTS.md): deployed at once, not kept by the Hub.
    files: Annotated[dict[str, Annotated[str, Field(max_length=262_144)]], Field(max_length=3)] = {}


class DiscoverRequest(_In):
    card_url: Annotated[str, Field(min_length=1, max_length=300)]
    id: AgentId | None = None  # default: from the card's name


class ConnectRequest(_In):
    agent_id: AgentId
    permissions: list[Permission] | None = Field(
        default=None, description="what the user approves; default: everything the agent asks for"
    )
    settings: dict[SettingName, SettingValue | None] | None = Field(
        default=None, description="values for the agent's settings_schema (kept sealed)"
    )


class VerifyRequest(_In):
    token: Annotated[str, Field(min_length=1, max_length=200)]


class AgentOut(BaseModel):
    id: str
    name: str
    description: str
    origin: str
    role: str | None
    space: str | None
    url: str | None
    skills: list[str]
    owned_devices: list[str]
    provided_fields: list[str]
    permissions: list[str]
    spec_id: str | None
    removed: bool
    connected: bool
    connection_id: str | None
    created_at: datetime
    created_by: str | None = Field(default=None, description="account that made or added it")
    creator_name: str | None = None
    shared: bool = Field(default=False, description="listed in the catalog for every account")
    mine: bool = Field(default=False, description="made or added by the caller")
    stars: int = 0
    starred: bool = Field(default=False, description="starred by the caller")
    installs: int = Field(default=0, description="how many times it was connected")
    card_url: str | None = Field(default=None, description="where its Agent Card is")
    abilities: list[CardSkillView] = Field(
        default_factory=list,
        description="what it can do: the skills of its A2A Agent Card (the screens' 기능 tab)",
    )
    a2a_url: str | None = Field(default=None, description="its A2A JSON-RPC endpoint")
    settings_schema: list[dict] = Field(
        default_factory=list, description="what its person fills in when connecting it"
    )
    settings_status: dict[str, dict] | None = Field(
        default=None,
        description="{name: {saved, email}} of its connection, or before connecting, of the "
        "caller's Google sign-in for it",
    )


class Registered(AgentOut):
    deploy: str | None = Field(
        default=None, description="Studio agents: deployed to the runtime, or why not"
    )


class UserOut(BaseModel):
    id: str
    name: str
    role: str
    member: bool = Field(description="a Hub account (False: a config caller such as home_user)")


class SessionOut(BaseModel):
    user: UserOut
    token: str = Field(description="session token, shown once; the Hub keeps only its hash")
    expires_at: datetime


class KakaoSessionOut(SessionOut):
    next: str | None = None  # where the screens send the person afterwards
    created: bool = False  # the account was made just now


class ConnectionOut(BaseModel):
    id: str
    agent_id: str
    space: str | None
    permissions: list[str]
    active: bool
    platform: bool = Field(description="token lives in the root .env, not issued by the Hub")
    token_env: str | None
    created_at: datetime
    created_by: str
    revoked_at: datetime | None
    revoked_by: str | None
    settings_status: dict[str, dict] = Field(
        default_factory=dict, description="{name: {saved, email}}; never a value"
    )


class Launched(ConnectionOut):
    launch: str | None = Field(
        default=None,
        description="Studio-made agents: started / stopped in the agents container, or why not",
    )


class Connected(Launched):
    token: str | None = Field(description="shown once; None for platform agents")


class VerifyResult(BaseModel):
    active: bool
    agent_id: str | None = None
    connection_id: str | None = None
    permissions: list[str] = []


class AuditOut(BaseModel):
    ts: datetime
    actor: str
    action: str
    agent_id: str | None
    connection_id: str | None
    detail: str


class AgentActivity(BaseModel):
    agent_id: str
    hub: list[AuditOut] = Field(description="the Hub's record of this agent, newest first")
    flows: list[dict] = Field(
        description="requests it took part in, newest first (Collector flow summaries, "
        "contracts/collector/flow.schema.json)"
    )
    collector: str = Field(description="ok, or why the flows are missing")


class DeviceOut(BaseModel):
    entity: str
    kind: str | None
    owner: str | None = Field(description="agent that owns it now (active connection)")
    configured_owner: str = Field(description="owner in config/devices.yaml (the Gateway's table)")


class SpaceOut(BaseModel):
    id: str
    devices: list[DeviceOut]


def step(sender: str, to: str, kind: str, label: str) -> TraceStep:
    return TraceStep.model_validate({"from": sender, "to": to, "kind": kind, "label": label})


def _problem(code: int, reason_code: str, message: str, **extra: object) -> HTTPException:
    return HTTPException(code, {"reason_code": reason_code, "message": message, **extra})


def _token_env(agent_id: str) -> str:
    return "AGENT_TOKEN_" + agent_id.upper().replace("-", "_")


@dataclass
class View:
    """What an agent looks like to one caller: names of makers, stars and installs."""

    viewer: str | None = None
    names: dict[str, str] = field(default_factory=dict)
    stars: dict[str, int] = field(default_factory=dict)
    starred: set[str] = field(default_factory=set)
    installs: dict[str, int] = field(default_factory=dict)
    # (agent, its active connection) -> settings_status for this caller (create_app `viewing`)
    settings: Callable[[AgentRow, ConnectionRow | None], dict | None] | None = None


def view_of(db: Session, viewer: str | None) -> View:
    count = func.count()
    return View(
        viewer=viewer,
        names=dict(db.execute(select(UserRow.id, UserRow.name)).all()),
        stars=dict(db.execute(select(StarRow.agent_id, count).group_by(StarRow.agent_id)).all()),
        starred=set(db.scalars(select(StarRow.agent_id).where(StarRow.user_id == viewer))),
        installs=dict(
            db.execute(
                select(ConnectionRow.agent_id, count)
                .where(ConnectionRow.created_by != "platform")
                .group_by(ConnectionRow.agent_id)
            ).all()
        ),
    )


def _agent_out(row: AgentRow, conn: ConnectionRow | None, view: View | None = None) -> AgentOut:
    v = view or View()
    return AgentOut(
        id=row.id,
        name=row.name,
        description=row.description,
        origin=row.origin,
        role=row.role,
        space=row.space,
        url=row.url,
        skills=row.skills,
        owned_devices=row.owned_devices,
        provided_fields=row.provided_fields,
        permissions=row.permissions,
        spec_id=row.spec_id,
        removed=row.removed,
        connected=conn is not None,
        connection_id=conn.id if conn else None,
        created_at=row.created_at,
        created_by=row.created_by,
        creator_name=v.names.get(row.created_by) if row.created_by else None,
        shared=bool(row.shared),
        mine=v.viewer is not None and row.created_by == v.viewer,
        stars=v.stars.get(row.id, 0),
        starred=row.id in v.starred,
        installs=v.installs.get(row.id, 0),
        card_url=row.card_url or (row.url.rstrip("/") + CARD_PATH if row.url else None),
        abilities=card_skills(row.card),
        a2a_url=row.a2a_url or (row.url.rstrip("/") + "/a2a/v1" if row.url else None),
        settings_schema=row.settings_schema or [],
        settings_status=v.settings(row, conn) if v.settings is not None else None,
    )


def _connection_out(c: ConnectionRow, status: dict[str, dict] | None = None) -> ConnectionOut:
    return ConnectionOut(
        id=c.id,
        agent_id=c.agent_id,
        space=c.space,
        permissions=c.permissions,
        active=c.active,
        platform=c.token_hash is None,
        token_env=c.token_env,
        created_at=c.created_at,
        created_by=c.created_by,
        revoked_at=c.revoked_at,
        revoked_by=c.revoked_by,
        settings_status=status or {},
    )


def _apply_card(row: AgentRow, info: CardInfo, card: dict) -> None:
    if row.origin == "platform" and row.name == row.id:  # config/agents.yaml gives no name
        row.name = info.name
    row.description = info.description or row.description
    row.role = info.role or row.role
    row.space = info.space or row.space
    row.provided_fields = info.provided_fields or row.provided_fields
    row.skills = info.skills or row.skills
    row.card = card
    row.updated_at = now()
    if row.origin == "external":
        apply_external_card(row, card)


def refresh_platform_cards(
    sessions: sessionmaker[Session], client: httpx.Client, agents_host: str | None = None
) -> int:
    """Fill role, fields and skills of the platform agents from their running Agent Cards.
    Best effort: agents that are not running keep what config gave them. Returns how many
    cards could not be read."""
    missing = 0
    with sessions() as db:
        for row in db.scalars(select(AgentRow).where(AgentRow.origin == "platform")):
            if not row.url:
                continue
            try:
                card = fetch_card(client, row.url, agents_host)
                _apply_card(row, read_card(card), card)
            except CardError as e:
                missing += 1
                log.info("card of %s not available: %s", row.id, e)
        db.commit()
    return missing


async def keep_platform_cards(
    sessions: sessionmaker[Session],
    client: httpx.Client,
    agents_host: str | None = None,
    every: float = 10.0,
    tries: int | None = None,
) -> None:
    """The agents may start after the Hub (or much later: the home runs on its own): read their
    cards again until all of them answered, every `every` seconds (`tries` None: no limit)."""
    done = 0
    while tries is None or done < tries:
        if await asyncio.to_thread(refresh_platform_cards, sessions, client, agents_host) == 0:
            return
        done += 1
        await asyncio.sleep(every)


def create_app(
    config: HomeConfig,
    db_url: URL | str = "sqlite://",
    *,
    sync_cards: bool = True,
    card_transport: httpx.BaseTransport | None = None,
    agents_host: str | None = None,
    collector_url: str | None = None,
    collector_transport: httpx.BaseTransport | None = None,
    launcher_url: str | None = None,
    launcher_transport: httpx.BaseTransport | None = None,
    options: Options | None = None,
    hub_options: HubOptions | None = None,
) -> FastAPI:
    """Build the Hub. Tables are created and platform agents seeded at startup; their Agent Cards
    are read in the background (`sync_cards=False` skips that, for tests). With `collector_url`
    the Hub reads request flows from the Event Collector with the operator (dashboard) token.
    `launcher_url` is the runtime of Studio's agents; `options` the cloud features (context.py)."""
    options = options or Options()
    engine = make_engine(db_url)
    sessions = sessionmaker(engine, expire_on_commit=False)
    cards = httpx.Client(transport=card_transport)
    operator = next((c for c in config.callers.values() if c.role is Role.OPERATOR), None)
    collector = (
        httpx.Client(
            base_url=collector_url.rstrip("/"),
            headers={"Authorization": f"Bearer {operator.token}"} if operator else {},
            transport=collector_transport,
            timeout=5,
        )
        if collector_url
        else None
    )
    service = config.callers.get("runtime")  # RUNTIME_TOKEN: the runners' and Studio's Bearer
    launcher = (
        RuntimeClient.connect(launcher_url, service.token, launcher_transport)
        if launcher_url and service
        else None
    )
    home_url = options.home_runner_url or launcher_url
    home_runner = (
        RuntimeClient.connect(
            home_url, service.token, options.home_runner_transport or launcher_transport
        )
        if home_url and service
        else None
    )
    studio_files = (
        StudioFiles.connect(options.studio_url, service.token, options.studio_transport)
        if options.studio_url and service
        else None
    )
    sealer = Sealer(options.hub_secret) if options.hub_secret else None
    conn_settings = ConnectionSettings(sealer)
    # Google login: with HUB_SECRET always (the client may come from the environment or be set
    # once through the screens, PUT /oauth/google/setup).
    google = (
        oauth.Google(
            options.google,
            options.hub_secret,
            sealer,
            httpx.Client(transport=options.google_transport),
            clock=options.clock,
            redirect_uri=options.google_redirect_uri,
        )
        if options.hub_secret and sealer
        else None
    )
    a2a = httpx.Client(transport=options.a2a_transport)
    kakao = (
        Kakao(
            options.kakao,
            options.hub_secret,
            httpx.Client(transport=options.kakao_transport),
            clock=options.clock,
        )
        if options.kakao
        else None
    )
    auth = make_auth(config)
    hub_options = hub_options or HubOptions()  # evening scenario settings (agenthub/options.py)
    partners = Partners(hub_options, agents_host)
    router = Router.from_options(hub_options)  # POST /agents/root/route, and the person's hint
    turns = Turns()  # the phone chat's messages on their way through LG Home Agent

    def _hub_issued(row: AgentRow) -> None:
        """A partner agent (HUB_PARTNER_HOSTS) authenticates its callers with the token the Hub
        hands it on connect: the bearer scheme on its card is not a setting a person fills in."""
        if partners.is_partner(row):
            row.settings_schema = None

    def launch(row: AgentRow, token: str | None, conn: ConnectionRow | None = None) -> str | None:
        """Start (token, with the connection's settings) or stop (None) a Studio-made agent in its
        runtime. A runtime that lost the agent (404) gets its files again from Studio first."""
        if launcher is None or row.origin != "studio":
            return None
        if token is None:
            return launcher.stop(row.id)
        settings = conn_settings.for_runtime(row, conn)
        connection_id = conn.id if conn is not None else None
        started = launcher.launch(row.id, token, settings, connection_id)
        if started == NOT_DEPLOYED and studio_files is not None and row.spec_id:
            files = studio_files.get(row.spec_id)
            if files and launcher.deploy(row.id, files) == "deployed":
                started = launcher.launch(row.id, token, settings, connection_id)
        return started

    def deliver(row: AgentRow, conn: ConnectionRow) -> str | None:
        """A Studio agent's runtime gets its connection's new settings at once."""
        if launcher is None or row.origin != "studio" or not conn.active:
            return None
        return launcher.put_settings(row.id, conn_settings.for_runtime(row, conn))

    def revive(db: Session, row: AgentRow, conn: ConnectionRow) -> bool:
        """The runtime no longer runs a connected Studio agent (a restart): launch it again with a
        new token (only its hash is kept, so the old one cannot be handed over again)."""
        token = secrets.token_urlsafe(32)
        conn.token_hash = token_hash(token)
        audit(db, "hub", "relaunch", row.id, conn.id, detail="the runtime had lost it")
        db.commit()
        return launch(row, token, conn) == "started"

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        hide_tokens_in_server_logs()
        ensure_database(db_url)
        Base.metadata.create_all(engine)
        for added in add_missing_columns(engine, Base.metadata):
            log.info("database: added column %s", added)
        with sessions() as db:
            seed_platform_agents(db, config)
        task = (
            asyncio.create_task(keep_platform_cards(sessions, cards, agents_host))
            if sync_cards
            else None
        )
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
            cards.close()
            if collector is not None:
                collector.close()
            for client in (launcher, home_runner, studio_files, a2a, router):
                if client is not None:
                    client.close()
            engine.dispose()

    app = FastAPI(title="Agent Hub", version="0.1.0", lifespan=lifespan)
    allow_dashboards(app, config)
    guard_edge(app, HUB_EDGE)  # requests through the cloud edge: allowed routes only

    def get_db() -> Iterator[Session]:
        with sessions() as db:
            yield db

    DB = Annotated[Session, Depends(get_db)]
    callers = make_callers(config, get_db)  # agents with Hub-issued tokens too (callers.py)
    bearer = HTTPBearer(auto_error=False)
    Cred = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    def anyone(cred: Cred, db: DB) -> Caller:
        """A config caller (agents.yaml tokens) or an account with a live login session."""
        if cred is not None:
            found = config.caller_by_token(cred.credentials)
            if found is not None:
                return found
            s = db.get(SessionRow, token_hash(cred.credentials))
            if s is not None and not expired(s.expires_at):
                return Caller(id=s.user_id, role=Role.USER, token=cred.credentials)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or unknown bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    def a_user(who: Annotated[Caller, Depends(anyone)]) -> Caller:
        if who.role is not Role.USER:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "user only")
        return who

    Anyone = Annotated[Caller, Depends(anyone)]
    User = Annotated[Caller, Depends(a_user)]

    def member(who: Caller) -> bool:
        """An account, not a config caller (those see and manage everything)."""
        return who.id not in config.callers

    def visible(row: AgentRow, who: Caller, connected: bool) -> bool:
        return (
            not member(who)
            or row.origin == "platform"
            or bool(row.shared)
            or row.created_by == who.id
            or connected
        )

    def seen_agent(db: Session, agent_id: str, who: Caller) -> AgentRow:
        """An agent the caller may see; others are reported as unknown."""
        row = find_agent(db, agent_id)
        if not visible(row, who, active_connection(db, agent_id) is not None):
            raise _problem(404, "UNKNOWN_AGENT", f"no agent {agent_id!r}")
        return row

    def made_by(row: AgentRow, who: Caller) -> None:
        if member(who) and row.created_by != who.id:
            raise _problem(403, "NOT_CREATOR", f"only @{row.created_by} can change {row.id}")

    def maybe_user(cred: Cred, db: DB) -> Caller | None:
        """A person, or nobody (no bearer token at all); an unknown token is still refused."""
        return None if cred is None else a_user(anyone(cred, db))

    def settings_status(
        db: Session, row: AgentRow, conn: ConnectionRow | None, who: Caller
    ) -> dict[str, dict] | None:
        """{name: {saved, email}}: the active connection's settings (the Google address only for
        whoever connected it, and config callers), or before connecting, the caller's own Google
        sign-in for this agent."""
        if not row.settings_schema:
            return None
        if conn is not None:
            show = not member(who) or conn.created_by == who.id
            return conn_settings.status(row, conn_settings.values(conn), show_email=show)
        entry = google_entry(row)
        login = google.pending(db, row.id, who.id) if google and entry else None
        return conn_settings.status(row, {entry.name: login} if login and entry else {}, True)

    def viewing(db: Session, who: Caller) -> View:
        """view_of for one caller, with the settings status of each agent."""
        view = view_of(db, who.id)
        view.settings = lambda row, conn: settings_status(db, row, conn, who)
        return view

    def user_out(db: Session, who: Caller) -> UserOut:
        if member(who):
            row = db.get(UserRow, who.id)
            return UserOut(id=who.id, name=row.name if row else who.id, role=who.role, member=True)
        return UserOut(id=who.id, name=who.id, role=who.role, member=False)

    def start_session(db: Session, user: UserRow) -> SessionOut:
        token, expires_at = new_session()
        db.execute(
            SessionRow.__table__.delete().where(
                SessionRow.user_id == user.id, SessionRow.expires_at < now()
            )
        )
        db.add(SessionRow(token_hash=token_hash(token), user_id=user.id, expires_at=expires_at))
        db.commit()
        out = UserOut(id=user.id, name=user.name, role=Role.USER, member=True)
        return SessionOut(user=out, token=token, expires_at=expires_at)

    def find_agent(db: Session, agent_id: str) -> AgentRow:
        row = db.get(AgentRow, agent_id)
        if row is None or row.removed:
            raise _problem(404, "UNKNOWN_AGENT", f"no agent {agent_id!r}")
        return row

    def check_registration(reg: AgentRegistration) -> None:
        problems: list[str] = []
        if reg.space is not None and reg.space not in config.spaces:
            problems.append(f"unknown space {reg.space!r}")
        for skill in reg.skills:
            if skill not in config.skills:
                problems.append(f"unknown skill {skill!r}")
        for entity in reg.owned_devices:
            device = config.devices.get(entity)
            if device is None:
                problems.append(f"unknown device {entity!r}")
            elif reg.space is not None and device.space != reg.space:
                problems.append(f"{entity} is in {device.space}, not {reg.space}")
            if f"device:{entity}" not in reg.permissions:
                problems.append(f"owns {entity} but does not ask for device:{entity}")
        if problems:
            raise _problem(422, "INVALID_REGISTRATION", "; ".join(problems))

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True}

    @app.post("/auth/signup", status_code=status.HTTP_201_CREATED)
    def signup(body: SignupRequest, db: DB) -> SessionOut:
        """Make an account and log it in. Open to anyone (a demo: no terms, no e-mail check),
        or to whoever knows HUB_SIGNUP_CODE when it is set."""
        if not hub_options.signup_allowed(body.code):
            raise _problem(403, "BAD_SIGNUP_CODE", "a sign-up code is needed")
        taken = (
            body.username in config.callers
            or body.username in RESERVED_IDS
            or db.get(UserRow, body.username) is not None
        )
        if taken:
            raise _problem(409, "USERNAME_TAKEN", f"@{body.username} is taken")
        user = UserRow(
            id=body.username, name=body.name.strip(), password=hash_password(body.password)
        )
        db.add(user)
        audit(db, user.id, "signup")
        db.flush()
        return start_session(db, user)

    @app.post("/auth/login")
    def login(body: LoginRequest, db: DB) -> SessionOut:
        user = db.get(UserRow, body.username.strip().lower())
        if user is None or not check_password(body.password, user.password):
            raise _problem(401, "BAD_LOGIN", "wrong id or password")
        return start_session(db, user)

    @app.post("/auth/kakao/start")
    def kakao_start(body: KakaoStartRequest) -> dict[str, str]:
        """Kakao's sign-in page for this Hub's app (agenthub/kakao.py); anyone, not logged in."""
        if kakao is None:
            raise _problem(503, "KAKAO_NOT_CONFIGURED", "카카오 로그인이 아직 설정되지 않았어요")
        url = kakao.start_url(next_path=safe_next(body.next), code=body.code, origin=body.origin)
        return {"url": url}

    @app.post("/auth/kakao/callback")
    def kakao_callback(body: KakaoCallbackRequest, db: DB) -> KakaoSessionOut:
        """The screens forward Kakao's {code, state}: the account linked to that Kakao id (made
        the first time, `kakao_<id>` without a password) gets a session."""
        if kakao is None:
            raise _problem(503, "KAKAO_NOT_CONFIGURED", "카카오 로그인이 아직 설정되지 않았어요")
        try:
            state = kakao.use_state(body.state)
            who = kakao.account(body.code, str(state.get("r")))
        except KakaoError as e:
            raise _problem(e.status, e.reason_code, e.message) from e
        link = db.get(KakaoLoginRow, who["id"])
        user = db.get(UserRow, link.user_id) if link is not None else None
        created = False
        if user is None:
            if not hub_options.signup_allowed(state.get("c")):
                raise _problem(403, "BAD_SIGNUP_CODE", "a sign-up code is needed")
            user_id = f"kakao_{who['id']}"[:32]
            while db.get(UserRow, user_id) is not None:
                user_id = f"kakao_{secrets.token_hex(6)}"
            user = UserRow(
                id=user_id, name=who["name"], password=hash_password(secrets.token_urlsafe(32))
            )
            db.add(user)
            if link is None:
                db.add(KakaoLoginRow(kakao_id=who["id"], user_id=user_id))
            else:
                link.user_id = user_id
            audit(db, user_id, "signup", detail="kakao")
            db.flush()
            created = True
        session = start_session(db, user)
        return KakaoSessionOut(**session.model_dump(), next=state.get("x"), created=created)

    @app.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
    def logout(cred: Cred, db: DB) -> Response:
        if cred is not None:
            s = db.get(SessionRow, token_hash(cred.credentials))
            if s is not None:
                db.delete(s)
                db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/auth/me")
    def me(db: DB, who: Anyone) -> UserOut:
        """Who this token is: an account, or a config caller. Studio asks this for a session."""
        return user_out(db, who)

    @app.get("/spaces")
    def list_spaces(db: DB, _: Anyone) -> list[SpaceOut]:
        now_owned = owners(db)
        return [
            SpaceOut(
                id=space,
                devices=[
                    DeviceOut(
                        entity=d.entity,
                        kind=d.kind,
                        owner=now_owned.get(d.entity),
                        configured_owner=d.owner,
                    )
                    for d in config.devices_in(space)
                ],
            )
            for space in config.spaces
        ]

    @app.get("/ownership")
    def ownership(db: DB, _: callers.runtime) -> dict[str, str | None]:
        now_owned = owners(db)
        return {entity: now_owned.get(entity) for entity in config.devices}

    @app.get("/agents")
    def list_agents(
        db: DB,
        who: Anyone,
        q: Annotated[str | None, Query(max_length=80)] = None,
        skill: str | None = None,
        space: str | None = None,
        role: str | None = None,
        origin: str | None = None,
        connected: bool | None = None,
        include_removed: bool = False,
        shared: bool | None = None,
        mine: bool | None = None,
        sort: Literal["created", "stars", "installs", "new"] = "created",
    ) -> list[AgentOut]:
        """Search. `shared=true` is the catalog (agents people shared), `mine=true` what the caller
        made or added. An account sees only the agents `visible` to it."""
        conns = {
            c.agent_id: c for c in db.scalars(select(ConnectionRow).where(ConnectionRow.active))
        }
        view = viewing(db, who)
        found = []
        for row in db.scalars(select(AgentRow).order_by(AgentRow.created_at, AgentRow.id)):
            if row.removed and not include_removed:
                continue
            if not visible(row, who, row.id in conns):
                continue
            if shared is not None and bool(row.shared) != shared:
                continue
            if mine is not None and (row.created_by == who.id) != mine:
                continue
            maker = view.names.get(row.created_by or "", "")
            text = f"{row.id} {row.name} {row.description} {row.created_by or ''} {maker}".lower()
            if q and q.lower() not in text:
                continue
            if skill and skill not in row.skills:
                continue
            if (space and row.space != space) or (role and row.role != role):
                continue
            if origin and row.origin != origin:
                continue
            if connected is not None and (row.id in conns) != connected:
                continue
            found.append(_agent_out(row, conns.get(row.id), view))
        if sort == "stars":
            found.sort(key=lambda a: (a.stars, a.installs), reverse=True)
        elif sort == "installs":
            found.sort(key=lambda a: (a.installs, a.stars), reverse=True)
        elif sort == "new":
            found.sort(key=lambda a: a.created_at, reverse=True)
        return found

    @app.get("/agents/{agent_id}")
    def get_agent(agent_id: str, db: DB, who: Anyone) -> AgentOut:
        row = db.get(AgentRow, agent_id)
        conn = active_connection(db, agent_id)
        if row is None or not visible(row, who, conn is not None):
            raise _problem(404, "UNKNOWN_AGENT", f"no agent {agent_id!r}")
        return _agent_out(row, conn, viewing(db, who))

    @app.post("/agents", status_code=status.HTTP_201_CREATED)
    def register_agent(reg: AgentRegistration, db: DB, who: auth.service) -> Registered:
        """Studio registers an approved agent; with its files the Hub deploys it to the runtime
        at once (its card is live before anyone connects it)."""
        if who.id != "studio":  # the runtime service only reads connections
            raise HTTPException(status.HTTP_403_FORBIDDEN, "studio only")
        check_registration(reg)
        odd = sorted(set(reg.files) - {"agent.json", "AGENTS.md", "openclaw.json5"})
        if odd:
            raise _problem(422, "INVALID_REGISTRATION", f"unknown files: {', '.join(odd)}")
        old = db.get(AgentRow, reg.id)
        if old is not None and not old.removed:
            raise _problem(409, "AGENT_EXISTS", f"agent {reg.id!r} is already registered")
        fields = reg.model_dump(exclude={"files", "settings_schema"}) | {
            "origin": "studio",
            "settings_schema": dump_schema(reg.settings_schema) or None,
        }
        if old is None:
            row = AgentRow(**fields)
            db.add(row)
        else:  # a removed agent's id: its revoked connections keep pointing at the same row
            row = old
            renew_agent(db, row, fields)
        audit(db, reg.created_by or who.id, "register", reg.id, detail=", ".join(reg.skills))
        db.commit()
        deployed = launcher.deploy(row.id, reg.files) if launcher and reg.files else None
        out = _agent_out(row, None, view_of(db, reg.created_by))
        return Registered(**out.model_dump(), deploy=deployed)

    @app.post("/agents/discover", status_code=status.HTTP_201_CREATED)
    def discover_agent(body: DiscoverRequest, db: DB, who: User) -> AgentOut:
        """Register an external agent from its Agent Card. Registering grants nothing: the agent
        works only after the user connects it and approves its permissions."""
        if not hub_options.may_discover(body.card_url):
            raise _problem(422, "HOST_NOT_ALLOWED", "agents are added only from known hosts")
        try:
            card = fetch_card(cards, body.card_url, agents_host)
            info = read_card(card)
        except CardError as e:
            raise _problem(422, "INVALID_CARD", str(e)) from e
        agent_id = body.id or _slug(info.name)
        if not agent_id:
            raise _problem(422, "INVALID_CARD", "card name gives no usable id; pass `id`")
        old = db.get(AgentRow, agent_id)
        if old is not None and not old.removed:
            raise _problem(409, "AGENT_EXISTS", f"agent {agent_id!r} is already registered")
        unknown = [d for d in info.devices() if d not in config.devices]
        if unknown:
            raise _problem(
                422, "INVALID_CARD", f"card claims unknown devices: {', '.join(unknown)}"
            )
        row = AgentRow(
            id=agent_id,
            name=info.name,
            description=info.description,
            origin="external",
            role=info.role,
            space=info.space if info.space in config.spaces else None,
            url=info.base_url,
            skills=info.skills,
            owned_devices=info.owned_devices,
            provided_fields=info.provided_fields,
            permissions=info.permissions(),
            card=card,
            created_by=who.id,
        )
        apply_external_card(row, card, body.card_url)  # card_url, a2a_url, settings_schema
        _hub_issued(row)
        row = add_agent(db, row)  # takes over a removed registration's row (registry.py)
        audit(db, who.id, "discover", agent_id, detail=info.base_url)
        db.commit()
        return _agent_out(row, None, viewing(db, who))

    @app.post("/agents/{agent_id}/refresh")
    def refresh_agent(agent_id: str, db: DB, who: User) -> AgentOut:
        row = seen_agent(db, agent_id, who)
        if not row.url:
            raise _problem(422, "NO_URL", f"{agent_id} has no A2A URL")
        try:
            # A Studio agent's public address is the CloudFront URL; inside the cloud the Hub
            # reads its card from the runtime itself (HUB_LAUNCHER_URL serves the same paths).
            inside = launcher_url.rstrip("/") + f"/agents/{row.id}" if launcher_url else None
            where = inside if row.origin == "studio" and inside else row.card_url or row.url
            card = fetch_card(cards, where, agents_host)
            info = read_card(card)
        except CardError as e:
            raise _problem(502, "CARD_UNAVAILABLE", str(e)) from e
        _apply_card(row, info, card)
        _hub_issued(row)
        audit(db, who.id, "refresh", agent_id)
        db.commit()
        return _agent_out(row, active_connection(db, agent_id), viewing(db, who))

    @app.delete("/agents/{agent_id}")
    def remove_agent(agent_id: str, db: DB, who: User) -> AgentOut:
        row = seen_agent(db, agent_id, who)
        if row.origin == "platform":
            raise _problem(
                400, "PLATFORM_AGENT", "platform agents can be disconnected, not removed"
            )
        made_by(row, who)
        conn = active_connection(db, agent_id)
        if conn is not None:
            _revoke(conn, who)
            hand_back(db, config, conn, who)  # devices LG Home Agent handed over go back
        row.removed = True
        row.updated_at = now()
        audit(db, who.id, "remove", agent_id)
        db.commit()
        if (
            launcher is not None
            and row.origin == "studio"
            and launcher.undeploy(row.id) != "removed"
        ):
            launch(row, None)  # a runner without /deploy (OpenClaw mode): at least stop it
        if conn is not None:
            partners.take_back(row, conn.id)  # spec 6: DELETE <base>/hub/connection
        return _agent_out(row, None, viewing(db, who))

    @app.post("/agents/{agent_id}/share")
    def share_agent(agent_id: str, body: ShareRequest, db: DB, who: User) -> AgentOut:
        """List the agent in the catalog for every account (or take it back). Its maker only."""
        row = seen_agent(db, agent_id, who)
        if row.origin == "platform":
            raise _problem(400, "PLATFORM_AGENT", "the home's own agents are not shared")
        made_by(row, who)
        row.shared = body.shared
        row.updated_at = now()
        audit(db, who.id, "share" if body.shared else "unshare", agent_id)
        db.commit()
        return _agent_out(row, active_connection(db, agent_id), viewing(db, who))

    @app.post("/agents/{agent_id}/star")
    def star_agent(agent_id: str, body: StarRequest, db: DB, who: User) -> AgentOut:
        """Star (or unstar) an agent the account sees. Config callers have no stars."""
        row = seen_agent(db, agent_id, who)
        if not member(who):
            raise _problem(403, "ACCOUNT_ONLY", "log in with an account to star agents")
        star = db.get(StarRow, (who.id, agent_id))
        if body.starred and star is None:
            db.add(StarRow(user_id=who.id, agent_id=agent_id))
        elif not body.starred and star is not None:
            db.delete(star)
        db.commit()
        return _agent_out(row, active_connection(db, agent_id), viewing(db, who))

    @app.post("/agents/{agent_id}/chat")
    def chat_with_agent(agent_id: str, body: ChatRequest, db: DB, who: User) -> ChatReply:
        """One chat turn with a connected agent, as this person (their own conversation with it):
        the home's agents through the home runner, Studio's through their runtime, external ones
        over A2A (chat.py). POST /agents/root/chat goes to LG Home Agent, which asks the other
        agents itself (`door_chat`). The message and the reply are not stored or logged here."""
        row = seen_agent(db, agent_id, who)
        if row.id == HOME_AGENT:
            return door_chat(db, row, who, body.message, body.images, body.turn)
        conn = active_connection(db, agent_id)
        if conn is None:
            raise _problem(409, "NOT_CONNECTED", f"connect {agent_id} first")
        reply, state, _, _ = chats.turn(db, row, conn, who.id, body.message, body.images)
        return ChatReply(reply=reply, state=state, agent_id=row.id, agent_name=row.name)

    # --- the routed chat of LG Home Agent (agenthub/router.py) -------------------------------

    @app.post("/agents/root/route")
    def route_chat(body: RouteRequest, db: DB, who: User) -> RouteOut:
        """Who will answer this message in LG Home Agent's chat: the decision POST
        /agents/root/chat would make (LLM, keywords, the person's hint), so the screen can say
        "식단 에이전트와 대화 중…" while it waits and then pass `agent_id` to the chat. Nothing is
        connected, sent or remembered here."""
        home = seen_agent(db, HOME_AGENT, who)
        found = chat_candidates(db, who)
        decision = router.route(
            with_photos(body.message, body.photos), [c for _, c in found.values()], who.id
        )
        log.info("route: %s (%s)", decision.agent, decision.kind)  # ids only
        if decision.agent not in found:
            return RouteOut(agent_id=home.id, agent_name=home.name, will_connect=False)
        row = found[decision.agent][0]
        conn = active_connection(db, row.id)
        if conn is None:
            setup = needs_settings(row)
        else:
            setup = row.origin == "external" and bool(conn_settings.missing(row, conn))
        return RouteOut(
            agent_id=row.id,
            agent_name=row.name,
            reason=decision.reason,
            will_connect=conn is None and not setup,
            needs_setup=setup,
        )

    def can_chat(row: AgentRow) -> bool:
        if row.origin == "external":
            return bool(row.a2a_url or a2a_endpoint(row.card))
        return (launcher if row.origin == "studio" else home_runner) is not None

    def needs_settings(row: AgentRow) -> bool:
        """It cannot work before its person fills in a required setting (or a Google login)."""
        return any(s.required and not s.unsupported for s in schema_of(row))

    def chat_candidates(db: Session, who: Caller) -> dict[str, tuple[AgentRow, Candidate]]:
        """Every agent but LG Home Agent the person may see and the Hub can talk to, the
        connected ones first, as the router sees them (their cards)."""
        conns = {c.agent_id for c in db.scalars(select(ConnectionRow).where(ConnectionRow.active))}
        rows = [
            r
            for r in db.scalars(select(AgentRow).order_by(AgentRow.created_at, AgentRow.id))
            if r.id != HOME_AGENT
            and not r.removed
            and visible(r, who, r.id in conns)
            and can_chat(r)
        ]
        rows.sort(key=lambda r: r.id not in conns)
        found = {}
        for r in rows:
            builtin = [
                (config.skills[s].name, config.skills[s].description)
                for s in r.skills
                if s in config.skills
            ]
            found[r.id] = (r, candidate(r.id, r.name, r.description, r.card, builtin))
        return found

    def with_photos(message: str, photos: int) -> str:
        """What the router reads: the words, and that photos come with them (never the photos)."""
        return f"{message}\n(사진 {photos}장을 함께 보냈어요)" if photos else message

    def door_chat(
        db: Session,
        home: AgentRow,
        who: Caller,
        message: str,
        images: list[str] | None = None,
        turn_id: str | None = None,
    ) -> ChatReply:
        """The home's main conversation: every message goes to LG Home Agent first, in a turn
        (agenthub/turns.py). LG Home Agent reads the A2A cards of the agents this person may use
        and asks the one that fits (its door tools: GET /turns/{id}/cards, POST /turns/{id}/ask);
        those agents' answers come back as `consulted` (shown to the person first) and
        `reply` is LG Home Agent's own last word. `trace` says how."""
        conn = active_connection(db, home.id)
        if conn is None:
            raise _problem(409, "NOT_CONNECTED", f"connect {home.id} first")
        turn = turns.open(turn_id or uuid.uuid4().hex, who, images or [])
        log_step(turn.id, "hub", home.id, "route", "모든 요청은 LG Home Agent가 먼저 받아요")
        try:
            reply, state, _, _ = chats.turn(db, home, conn, who.id, message, images, turn=turn.id)
        finally:
            turns.close(turn.id)
        asked = sum(
            1 for s in turn.steps if s.from_ == home.id and s.label.startswith("A2A SendMessage")
        )
        log.info("chat: %s asked %d agent(s)", home.id, asked)  # counts only
        trace = [
            step("hub", home.id, "route", "모든 요청은 LG Home Agent가 먼저 받아요"),
            *turn.steps,
        ]
        if len(trace) > 1:
            trace.append(step(home.id, "user", "chat", "LG Home Agent가 결과를 모아 마지막 답"))
        log_step(turn.id, home.id, "user", "chat", "LG Home Agent가 답함")
        return ChatReply(
            reply=reply,
            state=state,
            agent_id=home.id,
            agent_name=home.name,
            routed=len(trace) > 2,
            connected=turn.connected,
            trace=trace,
            consulted=[ConsultedAnswer(**c) for c in turn.consulted],
        )

    def turn_of_home(turn_id: str, who: Caller) -> Turn:
        """A turn LG Home Agent is answering now; only LG Home Agent itself may use it."""
        if who.id != HOME_AGENT:
            raise _problem(403, "NOT_ALLOWED", "only LG Home Agent asks other agents for a turn")
        turn = turns.get(turn_id)
        if turn is None:
            raise _problem(404, "UNKNOWN_TURN", "this chat turn is over or unknown")
        return turn

    def card_view(row: AgentRow) -> AgentCardView:
        """What LG Home Agent reads of an agent: its card's name, description and skills."""
        return AgentCardView(
            id=row.id,
            name=row.name,
            description=(row.description or "")[:300],
            skills=card_skills(row.card),
        )

    @app.get("/turns/{turn_id}/cards")
    def turn_cards(turn_id: TurnId, db: DB, who: callers.agent) -> TurnCards:
        """For LG Home Agent answering a turn: the A2A cards of the agents this person may use."""
        turn = turn_of_home(turn_id, who)
        found = chat_candidates(db, turn.caller)
        turn.stage = {"stage": "cards"}
        turn.add(step(HOME_AGENT, "hub", "catalog", f"A2A 카드 {len(found)}개 확인"))
        out = TurnCards(agents=[card_view(row) for row, _ in found.values()])
        where = f"/turns/{turn_id}/cards"
        wire.request(HOME_AGENT, "hub", "GET", where, None, turn.id)
        wire.response("hub", HOME_AGENT, 200, where, out.model_dump(), turn.id)
        return out

    @app.post("/turns/{turn_id}/ask")
    def turn_ask(turn_id: TurnId, body: AskIn, db: DB, who: callers.agent) -> AskOut:
        """For LG Home Agent answering a turn: ask one agent over A2A as the person (with their
        photos). A cloud agent (workout, diet, health) answers LG Home Agent (`reply`) with
        conclusions and no record value (A2A metadata audience "home"), and LG Home Agent combines
        the answers into its own. When the person asked to see their own records (`for_person`),
        and for any other agent, the answer goes to the person as it is (`consulted`) and LG Home
        Agent gets only whether it answered (it holds their records, spec §3). Either way LG Home
        Agent gets the device changes the agent asked it for."""
        turn = turn_of_home(turn_id, who)
        where, shown = f"/turns/{turn_id}/ask", wire.reveals(turn.user)
        wire.request(HOME_AGENT, "hub", "POST", where, body.model_dump(), turn.id, shown)
        out = ask(turn, body, db)
        wire.response("hub", HOME_AGENT, 200, where, out.model_dump(), turn.id, shown)
        return out

    def reach(turn: Turn, agent_id: str, db: Session) -> tuple[AgentRow, ConnectionRow] | AskOut:
        """The agent LG Home Agent asks in this turn, connected for the person (its context:
        grants only) if it is not yet; else why it cannot be asked."""
        found = chat_candidates(db, turn.caller)
        if agent_id not in found:
            return AskOut(
                agent_id=agent_id, answered=False, reason="이 사람이 쓸 수 없는 에이전트예요"
            )
        row = found[agent_id][0]
        turn.stage = {"stage": "asking", "agent_id": row.id, "agent_name": row.name}
        conn = active_connection(db, row.id)
        if conn is None:
            conn = auto_connect(db, row, turn.caller)
            if conn is None:
                turn.add(step("hub", row.id, "connect", "설정이 필요해 연결하지 않음"))
                return AskOut(
                    agent_id=row.id,
                    agent_name=row.name,
                    answered=False,
                    reason=f"{row.name}은(는) 먼저 에이전트 화면에서 설정해야 해요",
                )
            turn.connected.append(
                ConnectedAgent(id=row.id, name=row.name, permissions=conn.permissions)
            )
            turn.add(step("hub", row.id, "connect", "우리 집에 연결 (기기 권한 없음)"))
        return row, conn

    def ask(turn: Turn, body: AskIn, db: Session) -> AskOut:
        reached = reach(turn, body.agent_id, db)
        if isinstance(reached, AskOut):
            return reached
        row, conn = reached
        a2a = row.origin == "external"
        for_home = a2a and not body.for_person and options.is_partner(row.url)
        sent = "A2A SendMessage로 요청" + (f" (사진 {len(turn.images)}장)" if turn.images else "")
        turn.add(step(HOME_AGENT, row.id, "a2a" if a2a else "chat", sent))
        try:
            reply, state, raw, asked = chats.turn(
                db,
                row,
                conn,
                turn.user,
                body.request,
                turn.images,
                audience="home" if for_home else None,
            )
        except HTTPException as e:
            code = e.detail.get("reason_code") if isinstance(e.detail, dict) else None
            turn.add(step(row.id, HOME_AGENT, "a2a", "답하지 못함"))
            return AskOut(
                agent_id=row.id,
                agent_name=row.name,
                answered=False,
                reason=f"{row.name}이(가) 답하지 못했어요 ({code or e.status_code})",
            )
        known = {"hub", HOME_AGENT, "user", *db.scalars(select(AgentRow.id))}
        turn.add(*[TraceStep.model_validate(s) for s in agent_steps(raw, known)])
        answer = "LG Home Agent에게 결론" if for_home else f"답 ({state or '메시지'})"
        turn.add(step(row.id, HOME_AGENT, "a2a" if a2a else "chat", answer))
        if not for_home:
            turn.consulted.append(
                {"agent_id": row.id, "agent_name": row.name, "reply": reply, "state": state}
            )
        router.answered(turn.user, row.id)
        turn.stage = {"stage": "closing"}
        changes = [
            HomeChange(change=device_words(c), done=c["accepted"], reason_code=c["reason_code"])
            for c in asked
        ]
        if for_home:
            return AskOut(
                agent_id=row.id,
                agent_name=row.name,
                answered=True,
                home=changes,
                reply=reply[:HOME_REPLY_MAX],
                note="이 에이전트의 결론이에요. 다른 답과 합쳐 사람에게 한 번에 알려 주세요.",
            )
        return AskOut(
            agent_id=row.id,
            agent_name=row.name,
            answered=True,
            home=changes,
            note="답은 사람에게 바로 보여 줬어요. 개인 기록이 있어 내용은 전하지 않아요.",
        )

    def direct_url(row: AgentRow) -> str | None:
        """Where LG Home Agent sends a cloud agent its A2A message itself: the JSON-RPC interface
        of its card, on a partner host only (else the Hub carries the ask)."""
        if row.origin != "external" or not partners.is_partner(row):
            return None
        url = row.a2a_url or a2a_endpoint(row.card)
        return url if url and hub_options.is_partner(url) else None

    @app.post("/turns/{turn_id}/pass")
    def turn_pass(turn_id: TurnId, body: PassIn, db: DB, who: callers.agent) -> PassOut:
        """For LG Home Agent answering a turn: send a cloud agent the person's question itself.
        The Hub checks that this person may use the agent, connects it for them if it is not yet
        and gives LG Home Agent the agent's A2A address and a pass for it and this turn only
        (`direct`); the agent answers LG Home Agent with conclusions and no record value (A2A
        metadata audience "home"). Not `direct`: the Hub carries this ask (POST
        /turns/{id}/ask), or `reason` says why it cannot be asked."""
        turn = turn_of_home(turn_id, who)
        reached = reach(turn, body.agent_id, db)
        if isinstance(reached, AskOut):
            out = PassOut(agent_id=body.agent_id, direct=False, reason=reached.reason)
        else:
            row = reached[0]
            url = direct_url(row)
            out = PassOut(agent_id=row.id, agent_name=row.name, direct=url is not None, url=url)
            if url is not None:
                out.token = turns.grant(turn, row.id)
                photos = f" (사진 {len(turn.images)}장)" if turn.images else ""
                turn.add(step(HOME_AGENT, row.id, "a2a", f"A2A SendMessage로 직접 요청{photos}"))
        where = f"/turns/{turn_id}/pass"
        wire.request(HOME_AGENT, "hub", "POST", where, body.model_dump(), turn.id)
        wire.response("hub", HOME_AGENT, 200, where, out.model_dump(exclude={"token"}), turn.id)
        return out

    @app.post("/turns/{turn_id}/answered")
    def turn_answered(turn_id: TurnId, body: AnsweredIn, db: DB, who: callers.agent) -> AskOut:
        """For LG Home Agent answering a turn: what came of a cloud agent it asked itself (POST
        /turns/{id}/pass): whether it answered, the agent's own steps and the device changes it
        asked LG Home Agent for (the screen shows them under the answer). Never the answer."""
        turn = turn_of_home(turn_id, who)
        if body.agent_id not in turn.passes.values():
            raise _problem(409, "NOT_ASKED", "LG Home Agent got no pass for this agent")
        row = db.get(AgentRow, body.agent_id)
        name = row.name if row is not None else body.agent_id
        if not body.answered:
            turn.add(step(body.agent_id, HOME_AGENT, "a2a", "답하지 못함"))
            return AskOut(agent_id=body.agent_id, agent_name=name, answered=False)
        known = {"hub", HOME_AGENT, "user", *db.scalars(select(AgentRow.id))}
        turn.add(*[TraceStep.model_validate(s) for s in agent_steps(body.trace, known)])
        turn.add(step(body.agent_id, HOME_AGENT, "a2a", "LG Home Agent에게 결론"))
        router.answered(turn.user, body.agent_id)
        turn.stage = {"stage": "closing"}
        changes = [
            HomeChange(change=device_words(c), done=c["accepted"], reason_code=c["reason_code"])
            for c in home_changes(body.home)
        ]
        return AskOut(agent_id=body.agent_id, agent_name=name, answered=True, home=changes)

    @app.post("/turns/verify")
    def turn_verify(body: VerifyRequest, who: callers.agent) -> PassCheck:
        """For a cloud agent LG Home Agent sends a message itself: is this pass LG Home Agent's,
        for the calling agent (its own Hub token) and a turn still open? `wire_text`: whether
        the A2A wire log may write the words of that person's turn (A2A_WIRE_TEXT)."""
        turn = turns.passed(body.token, who.id) if body.token.startswith(PASS_PREFIX) else None
        if turn is None:
            return PassCheck(active=False)
        return PassCheck(
            active=True, agent_id=HOME_AGENT, turn_id=turn.id, wire_text=wire.reveals(turn.user)
        )

    @app.get("/turns/{turn_id}")
    def turn_stage(turn_id: TurnId, who: User) -> dict[str, str]:
        """For the screen while it waits: who is talking now in this person's turn."""
        turn = turns.get(turn_id)
        if turn is None or turn.user != who.id:
            raise _problem(404, "UNKNOWN_TURN", "this chat turn is over or unknown")
        return turn.stage

    # --- custom agents: attached to the home, not the Hub's --------------------------------------
    # The person attaches an agent they run (a desktop agent, their own A2A agent) by its
    # address: the home's runner reads its card and keeps it (agents/runner custom.ts); LG Home
    # Agent asks it itself. The Hub only passes the person's request on: it stores nothing of it
    # and reads no card.

    def to_home(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if home_runner is None:
            raise _problem(503, "HOME_UNAVAILABLE", "the home's runner is not set up")
        try:
            code, out = home_runner.custom(method, path, body)
        except httpx.HTTPError as e:
            raise _problem(502, "HOME_UNREACHABLE", "the home did not answer") from e
        if code >= 400:
            said = out.get("error") if isinstance(out, dict) else None
            reason = {400: "BAD_REQUEST", 404: "UNKNOWN_AGENT", 409: "CUSTOM_AGENTS_FULL"}.get(
                code, "CUSTOM_AGENT_REFUSED"
            )
            raise _problem(
                code if code in (400, 404, 409, 422) else 502,
                reason,
                said if isinstance(said, str) else "the home refused it",
            )
        return out

    @app.get("/home/custom-agents")
    def custom_agents(who: User) -> dict[str, Any]:
        """The agents attached to the home by their address (the home keeps them)."""
        return to_home("GET", "/custom-agents")

    @app.post("/home/custom-agents", status_code=status.HTTP_201_CREATED)
    def attach_custom_agent(body: CustomAgentIn, who: User) -> dict[str, Any]:
        """Attach an agent the person runs: the home reads its A2A card at `url` itself."""
        out = to_home("POST", "/custom-agents", {"url": body.url})
        attached = out.get("id") if isinstance(out, dict) else "?"
        log.info("custom agent %s attached to the home", attached)  # its id only
        return out

    @app.delete("/home/custom-agents/{agent_id}")
    def detach_custom_agent(agent_id: CustomAgentId, who: User) -> dict[str, Any]:
        return to_home("DELETE", f"/custom-agents/{agent_id}")

    def device_words(change: dict[str, Any]) -> str:
        """ "침실 에어컨 온도 26" in the words of the home's devices (config/devices.yaml)."""
        device = config.devices.get(change["device"])
        name = device.name if device is not None and device.name else change["device"]
        if change["command"] == "TURN_ON":
            return f"{name} 켜기"
        if change["command"] == "TURN_OFF":
            return f"{name} 끄기"
        return f"{name} {change.get('value')}"

    def auto_connect(db: Session, row: AgentRow, who: Caller) -> ConnectionRow | None:
        """Connect `row` for the person because the chat picked it, the way POST /connections
        does (audit `connect`, detail "auto: chat"), with its context: grants only: a device
        (request:, device:) still needs the person's own approval in the Hub. None, and nothing
        stays connected, when it needs settings first or connecting fails."""
        if needs_settings(row):
            log.info("chat: %s needs settings; not connected", row.id)
            return None
        grants = [
            p
            for p in row.permissions
            if p.startswith("context:") and known_agent(db, p.removeprefix("context:"))
        ]
        try:
            made = open_connection(db, row, grants, None, who, detail="auto: chat")
        except HTTPException as e:
            db.rollback()
            code = e.detail.get("reason_code") if isinstance(e.detail, dict) else e.status_code
            log.info("chat: connecting %s failed: %s", row.id, code)
            return None
        conn = db.get(ConnectionRow, made.id)
        handed = made.launch or ""
        if conn is not None and (
            handed.startswith(("handover_failed", "failed")) or handed == NOT_DEPLOYED
        ):
            close_connection(db, conn, who, detail="auto: chat failed")
            log.info("chat: connecting %s failed: %s", row.id, handed)
            return None
        log.info("chat: connected %s (auto)", row.id)
        return conn

    def known_agent(db: Session, field_name: str) -> bool:
        """context:<agent>.<field> names an agent registered in the Hub."""
        peer = db.get(AgentRow, field_name.split(".", 1)[0])
        return peer is not None and not peer.removed

    @app.post("/agents/{agent_id}/run")
    def run_agent(agent_id: str, db: DB, who: User) -> RunResult:
        """Run a routine agent's routine now (as if its time had come). It asks the Root Agent with
        its own token; the Root Agent and the device's owner decide, as at the scheduled time."""
        row = seen_agent(db, agent_id, who)
        if active_connection(db, agent_id) is None:
            raise _problem(409, "NOT_CONNECTED", f"connect {agent_id} first")
        if launcher is None or row.origin != "studio":
            raise _problem(422, "NOT_A_ROUTINE", f"{agent_id} has no routine to run")
        try:
            r = launcher.run(row.id)
            if r.status_code == 404:
                raise _problem(422, "NOT_A_ROUTINE", f"{agent_id} has no routine to run")
            r.raise_for_status()
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise _problem(502, "AGENT_UNREACHABLE", f"{agent_id} did not run") from e
        audit(db, who.id, "run", agent_id, detail=str(body.get("request_id", ""))[:80])
        db.commit()
        return RunResult(request_id=body["request_id"], results=body.get("results", []))

    def _revoke(conn: ConnectionRow, who: Caller) -> None:
        conn.active = False
        conn.revoked_at = now()
        conn.revoked_by = who.id

    def conn_status(db: Session, conn: ConnectionRow, who: Caller) -> dict[str, dict] | None:
        row = db.get(AgentRow, conn.agent_id)
        return settings_status(db, row, conn, who) if row is not None else None

    @app.get("/connections")
    def list_connections(
        db: DB, who: Anyone, agent_id: str | None = None, active: bool | None = None
    ) -> list[ConnectionOut]:
        query = select(ConnectionRow).order_by(ConnectionRow.created_at)
        if agent_id is not None:
            query = query.where(ConnectionRow.agent_id == agent_id)
        if active is not None:
            query = query.where(ConnectionRow.active == active)
        return [_connection_out(c, conn_status(db, c, who)) for c in db.scalars(query)]

    @app.post("/connections", status_code=status.HTTP_201_CREATED)
    def connect(body: ConnectRequest, db: DB, who: User) -> Connected:
        """Connect an agent with the permissions the user approved. Each device keeps exactly one
        owner: a device another connected agent owns must be released (disconnected) first."""
        row = seen_agent(db, body.agent_id, who)
        approved = row.permissions if body.permissions is None else body.permissions
        return open_connection(db, row, approved, body.settings, who)

    def open_connection(
        db: Session,
        row: AgentRow,
        approved: list[str],
        settings: dict | None,
        who: Caller,
        detail: str | None = None,
    ) -> Connected:
        """POST /connections, and the chat's automatic connect (`detail` "auto: chat"): checks,
        token, audit, then the partner handoff or the runtime launch."""
        if active_connection(db, row.id) is not None:
            raise _problem(409, "ALREADY_CONNECTED", f"{row.id} is already connected")
        extra = [p for p in approved if p not in row.permissions]
        if extra:
            raise _problem(
                422, "NOT_REQUESTED", "the agent did not ask for these permissions", extra=extra
            )
        devices = [p.removeprefix("device:") for p in approved if p.startswith("device:")]
        asked = [p.removeprefix("request:") for p in approved if p.startswith("request:")]
        unknown = [d for d in devices + asked if d not in config.devices]
        if unknown:
            raise _problem(422, "UNKNOWN_DEVICE", f"unknown devices: {', '.join(unknown)}")
        hand_over(db, row, devices, who)  # a Studio agent takes them from LG Home Agent (5.2)
        taken = {d: o for d, o in owners(db).items() if d in devices and o != row.id}
        if taken:
            holders = ", ".join(sorted(set(taken.values())))
            raise _problem(
                409,
                "OWNERSHIP_CONFLICT",
                f"each device has one owner; disconnect {holders} first",
                owners=taken,
            )
        for p in approved:
            if p.startswith("context:"):
                peer = p.removeprefix("context:").split(".", 1)[0]
                if db.get(AgentRow, peer) is None:
                    raise _problem(422, "UNKNOWN_AGENT", f"{p}: no agent {peer!r}")
        values = conn_settings.check_new(row, settings)  # 422 before anything changes
        platform = row.origin == "platform"
        token = None if platform else secrets.token_urlsafe(32)
        caller = config.callers.get(row.id)
        conn = ConnectionRow(
            id=secrets.token_hex(8),
            agent_id=row.id,
            space=row.space,
            permissions=list(approved),
            token_hash=None if token is None else token_hash(token),
            token_env=caller.token_env if platform and caller else _token_env(row.id),
            created_by=who.id,
        )
        entry = google_entry(row)  # a Google sign-in made before connecting joins the connection
        login = google.take_pending(db, row.id, who.id) if google and entry else None
        conn_settings.save(conn, values | ({entry.name: login} if entry and login else {}))
        db.add(conn)
        detail = detail or f"{len(approved)} permissions"
        audit(db, who.id, "connect", row.id, conn.id, detail=detail)
        db.commit()
        if (handed := partners.hand_over(row, conn.id, token)) is not None:  # spec 6: partners
            return Connected(**_connection_out(conn).model_dump(), token=None, launch=handed)
        return Connected(
            **_connection_out(conn, conn_status(db, conn, who)).model_dump(),
            token=token,
            launch=launch(row, token, conn),
        )

    @app.delete("/connections/{connection_id}")
    def disconnect(connection_id: str, db: DB, who: User) -> Launched:
        conn = db.get(ConnectionRow, connection_id)
        if conn is None:
            raise _problem(404, "UNKNOWN_CONNECTION", f"no connection {connection_id!r}")
        if not conn.active:
            raise _problem(409, "ALREADY_REVOKED", f"connection {connection_id} is already revoked")
        stopped = close_connection(db, conn, who)
        out = _connection_out(conn, conn_status(db, conn, who))
        return Launched(**out.model_dump(), launch=stopped)

    def close_connection(
        db: Session, conn: ConnectionRow, who: Caller, detail: str = ""
    ) -> str | None:
        """Revoke a connection: devices go back, the partner is told, a Studio agent stops."""
        _revoke(conn, who)
        hand_back(db, config, conn, who)  # devices LG Home Agent handed over go back
        audit(db, who.id, "disconnect", conn.agent_id, conn.id, detail=detail)
        db.commit()
        row = db.get(AgentRow, conn.agent_id)
        partners.take_back(row, conn.id)  # spec 6: DELETE <base>/hub/connection
        return launch(row, None) if row is not None else None

    @app.post("/tokens/verify")
    def verify_token(body: VerifyRequest, db: DB, _: callers.verifier) -> VerifyResult:
        """For the Gateway and the agents (also with their own Hub-issued token): is this
        Hub-issued token connected, and for what?"""
        conn = db.scalars(
            select(ConnectionRow).where(
                ConnectionRow.token_hash == token_hash(body.token), ConnectionRow.active
            )
        ).first()
        if conn is None:
            return VerifyResult(active=False)
        return VerifyResult(
            active=True, agent_id=conn.agent_id, connection_id=conn.id, permissions=conn.permissions
        )

    @app.get("/runtime/peers")
    def runtime_peers(db: DB, _: callers.runtime) -> dict[str, str]:
        """A2A base URL of every connected agent (what agents/shared.json5 `peers` lists today)."""
        conns = {c.agent_id for c in db.scalars(select(ConnectionRow).where(ConnectionRow.active))}
        rows = db.scalars(select(AgentRow).where(AgentRow.id.in_(conns)))
        return {r.id: r.url for r in rows if r.url}

    @app.get("/runtime/acl/{agent_id}")
    def runtime_acl(agent_id: str, db: DB, who: callers.runtime) -> dict[str, list[str]]:
        """Which connected agents the user allowed to read which of `agent_id`'s context fields
        (`context:<agent_id>.<field>` permissions): the plugin's `fieldAcl`, from the Hub. An agent
        with a Hub-issued token reads only its own."""
        callers.only_self(who, agent_id)
        acl: dict[str, list[str]] = {}
        for c in db.scalars(select(ConnectionRow).where(ConnectionRow.active)):
            for p in c.permissions:
                if p.startswith(f"context:{agent_id}."):
                    acl.setdefault(c.agent_id, []).append(p.split(".", 1)[1])
        return acl

    @app.get("/audit")
    def list_audit(
        db: DB, _: Anyone, limit: Annotated[int, Query(ge=1, le=500)] = 100
    ) -> list[AuditOut]:
        rows = db.scalars(select(AuditRow).order_by(AuditRow.id.desc()).limit(limit))
        return [_audit_out(r) for r in rows]

    @app.get("/agents/{agent_id}/activity")
    def agent_activity(
        agent_id: str, db: DB, who: Anyone, limit: Annotated[int, Query(ge=1, le=100)] = 20
    ) -> AgentActivity:
        """One agent's history: what the Hub did with it and the requests it handled."""
        row = db.get(AgentRow, agent_id)
        if row is None or not visible(row, who, active_connection(db, agent_id) is not None):
            raise _problem(404, "UNKNOWN_AGENT", f"no agent {agent_id!r}")
        rows = db.scalars(
            select(AuditRow)
            .where(AuditRow.agent_id == agent_id)
            .order_by(AuditRow.id.desc())
            .limit(limit)
        )
        flows, state = [], "not configured (HUB_COLLECTOR_URL)"
        if collector is not None:
            try:
                r = collector.get("/flows", params={"limit": 100})  # the Collector's page cap
                r.raise_for_status()
                flows = [f for f in r.json() if agent_id in f.get("agents", [])][:limit]
                state = "ok"
            except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
                state = f"unreachable: {e.__class__.__name__}"
        return AgentActivity(
            agent_id=agent_id, hub=[_audit_out(r) for r in rows], flows=flows, collector=state
        )

    chats = Chats(
        home_runner=home_runner,
        runtime=launcher,
        a2a=a2a,
        settings=conn_settings,
        google=google,
        agents_host=agents_host,
        revive=revive,
        sign=lambda row, conn: options.hub_key(conn.id) if options.is_partner(row.url) else None,
        poll_every=options.poll_every,
        budget=options.chat_budget,
        sleep=options.sleep,
    )
    routes = Routes(
        DB=DB,
        User=User,
        MaybeUser=Annotated[Caller | None, Depends(maybe_user)],
        member=member,
        member_id=lambda user: user not in config.callers,
        seen=seen_agent,
        settings=conn_settings,
        deliver=deliver,
        google=google,
    )
    connection_settings.install(app, routes)  # PUT /connections/{id}/settings
    oauth.install(app, routes)  # /oauth/google/*, GET /connections/{id}/oauth/google/token
    # The evening scenario (docs/evening-scenario.md 5.1): the inbox and the scenario runner.
    register_inbox(app, get_db, callers, partners)
    register_scenarios(
        app,
        config,
        sessions,
        callers,
        hub_options,
        agents_host=agents_host,
        collector_url=collector_url,
        collector_headers={"Authorization": f"Bearer {operator.token}"} if operator else {},
        collector_transport=collector_transport,
    )
    return app


def _audit_out(r: AuditRow) -> AuditOut:
    return AuditOut(
        ts=r.ts,
        actor=r.actor,
        action=r.action,
        agent_id=r.agent_id,
        connection_id=r.connection_id,
        detail=r.detail,
    )


def _slug(name: str) -> str:
    out = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in name.lower())
    return "-".join(p for p in out.split("-") if p)[:64]


def _a2a_lines() -> None:
    """The A2A steps of the phone chat, one line each on stdout (scripts/a2a_log.sh reads them):
    only this logger, not httpx's or the others' (which may print a URL with a key)."""
    if not a2a_log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        a2a_log.addHandler(handler)
        a2a_log.setLevel(logging.INFO)
        a2a_log.propagate = False


def build() -> FastAPI:
    """App for `uvicorn agenthub.main:build --factory` (config files + environment)."""
    _a2a_lines()
    return create_app(
        load_config(),
        database_url("hub"),
        agents_host=os.environ.get("HUB_AGENTS_HOST") or None,
        collector_url=os.environ.get("HUB_COLLECTOR_URL", "http://127.0.0.1:8200") or None,
        launcher_url=os.environ.get("HUB_LAUNCHER_URL") or None,
        options=Options.from_env(),
        hub_options=HubOptions.from_env(),
    )
