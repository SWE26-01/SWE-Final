"""Google login for agents that declare a Google setting (docs/evening-scenario.md §7).

1. POST /oauth/google/start {connection_id} (or {agent_id}, before connecting it) -> {url}: Google's
   sign-in page for this Hub's OAuth client (GOOGLE_OAUTH_CLIENT_ID), read-only calendar scope,
   offline access. `state` is signed with a key from HUB_SECRET: who, for which connection or agent,
   a nonce, valid for 10 minutes and once.
2. Google sends the person to Agent Cloud (GOOGLE_OAUTH_REDIRECT_URI), whose server route forwards
   {code, state} to POST /oauth/google/callback. The Hub trades the code at Google's token endpoint
   (over TLS, so the id_token's claims are Google's), keeps the refresh token sealed in the
   connection's settings (or, before connecting, as the person's pending login for that agent,
   which POST /connections adopts), and tells a Studio agent's runtime that its settings changed.
3. The agent, with its own Hub token, asks GET /connections/{id}/oauth/google/token and gets a
   short-lived access token (cached until a minute before it expires). The client secret and the
   refresh token never leave the Hub.
Codes, tokens and e-mail addresses are never logged. Without a client id and secret (or without
HUB_SECRET) every route answers 503 GOOGLE_NOT_CONFIGURED.
"""

# No `from __future__ import annotations`: this module declares FastAPI routes.
import base64
import binascii
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Depends, FastAPI
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column

from agenthub.context import GoogleClient, Routes, problem
from agenthub.settings import Sealer, google_entry, may_change
from agenthub.store import AgentRow, Base, ConnectionRow, audit, now, token_hash

log = logging.getLogger("agenthub.oauth")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
SCOPES = f"openid email {CALENDAR_SCOPE}"
STATE_SECONDS = 600
PENDING_HOURS = 24  # a login made before connecting waits this long for POST /connections
EARLY = 60  # an access token is refreshed this many seconds before it expires
ID = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class PendingLoginRow(Base):
    """A Google login a person made for an agent before connecting it (sealed, like settings)."""

    __tablename__ = "pending_logins"

    agent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sealed: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class GoogleError(Exception):
    def __init__(self, status: int, reason_code: str, message: str) -> None:
        super().__init__(reason_code)
        self.status, self.reason_code, self.message = status, reason_code, message


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Google:
    def __init__(
        self,
        client: GoogleClient,
        secret: str,
        sealer: Sealer,
        http: httpx.Client,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.client = client
        self.sealer = sealer
        self._http = http
        self._clock = clock
        self._key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=b"agenthub", info=b"agenthub/oauth-state/v1"
        ).derive(secret.encode())
        self._used: dict[str, float] = {}  # nonce -> when its state expires
        self._tokens: dict[str, tuple[str, float]] = {}  # connection id -> (access token, expiry)
        self._lock = threading.Lock()

    # --- state ---------------------------------------------------------------------------------

    def _mac(self, body: str) -> str:
        return _b64(hmac.new(self._key, body.encode(), hashlib.sha256).digest())

    def start_url(self, user: str, *, connection_id: str | None, agent_id: str | None) -> str:
        payload = {
            "u": user,
            "n": secrets.token_urlsafe(12),
            "e": int(self._clock()) + STATE_SECONDS,
        }
        payload |= {"c": connection_id} if connection_id else {"a": agent_id}
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        query = {
            "client_id": self.client.client_id,
            "redirect_uri": self.client.redirect_uri,
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": f"{body}.{self._mac(body)}",
        }
        return f"{AUTH_URL}?{urlencode(query)}"

    def read_state(self, state: str) -> dict[str, Any]:
        """The signed payload; a bad, expired or used state is refused. `use_state` spends it."""
        body, _, mac = state.partition(".")
        if not body or not hmac.compare_digest(mac, self._mac(body)):
            raise problem(400, "BAD_STATE", "the sign-in did not start here; try again")
        try:
            payload = json.loads(_unb64(body))
        except (ValueError, binascii.Error) as e:
            raise problem(400, "BAD_STATE", "the sign-in did not start here; try again") from e
        if not isinstance(payload, dict) or payload.get("e", 0) < self._clock():
            raise problem(400, "BAD_STATE", "the sign-in took too long (10 minutes); try again")
        with self._lock:
            if payload.get("n") in self._used:
                raise problem(400, "BAD_STATE", "this sign-in was already used")
        return payload

    def use_state(self, payload: dict[str, Any]) -> None:
        """A state works once (its code is traded right after)."""
        clock = self._clock()
        with self._lock:
            self._used = {n: e for n, e in self._used.items() if e >= clock}
            if payload.get("n") in self._used:
                raise problem(400, "BAD_STATE", "this sign-in was already used")
            self._used[str(payload.get("n"))] = payload["e"]

    # --- tokens --------------------------------------------------------------------------------

    def _token_call(self, data: dict[str, str]) -> dict[str, Any]:
        form = {"client_id": self.client.client_id, "client_secret": self.client.client_secret}
        try:
            r = self._http.post(TOKEN_URL, data=form | data, timeout=15)
        except httpx.HTTPError as e:
            log.warning("google: token endpoint not reachable: %s", e.__class__.__name__)
            raise GoogleError(502, "GOOGLE_UNREACHABLE", "Google에 연결할 수 없어요") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not isinstance(body, dict):
            error = body.get("error") if isinstance(body, dict) else None
            log.warning("google: token endpoint answered %s (%s)", r.status_code, error)
            if error == "invalid_grant":
                raise GoogleError(409, "GOOGLE_NOT_CONNECTED", "Google 계정을 다시 연결해 주세요")
            raise GoogleError(502, "GOOGLE_REJECTED", "Google이 요청을 받지 않았어요")
        return body

    def exchange(self, code: str) -> dict[str, Any]:
        """The login to keep: {refresh_token, email, scope}."""
        body = self._token_call(
            {
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self.client.redirect_uri,
            }
        )
        if CALENDAR_SCOPE not in str(body.get("scope", "")).split():
            raise GoogleError(422, "GOOGLE_SCOPE_MISSING", "캘린더 읽기 권한을 허용해 주세요")
        refresh = body.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise GoogleError(502, "GOOGLE_NO_REFRESH_TOKEN", "Google 계정을 다시 연결해 주세요")
        return {
            "refresh_token": refresh,
            "email": self._email(body.get("id_token")),
            "scope": body["scope"],
        }

    def _email(self, id_token: Any) -> str | None:
        """The account's address from the id_token's claims (it came straight from Google over
        TLS; only the audience and issuer are checked)."""
        try:
            claims = json.loads(_unb64(str(id_token).split(".")[1]))
        except (IndexError, ValueError, binascii.Error):
            return None
        issuer = claims.get("iss") in ("accounts.google.com", "https://accounts.google.com")
        if not issuer or claims.get("aud") != self.client.client_id:
            return None
        email = claims.get("email")
        return email[:200] if isinstance(email, str) else None

    def access_token(self, connection_id: str, refresh_token: str) -> tuple[str, int]:
        """A short-lived access token for this connection's login, refreshed when needed."""
        with self._lock:
            cached = self._tokens.get(connection_id)
        clock = self._clock()
        if cached is not None and cached[1] - clock > EARLY:
            return cached[0], int(cached[1] - clock)
        body = self._token_call({"refresh_token": refresh_token, "grant_type": "refresh_token"})
        token, expires_in = body.get("access_token"), int(body.get("expires_in") or 3600)
        if not isinstance(token, str) or not token:
            raise GoogleError(502, "GOOGLE_REJECTED", "Google이 토큰을 주지 않았어요")
        with self._lock:
            self._tokens[connection_id] = (token, clock + expires_in)
        return token, expires_in

    def forget(self, connection_id: str) -> None:
        with self._lock:
            self._tokens.pop(connection_id, None)

    # --- a login before connecting -------------------------------------------------------------

    def save_pending(self, db: Session, agent_id: str, user: str, login: dict[str, Any]) -> None:
        sealed = self.sealer.seal(f"pending:{agent_id}:{user}", login)
        row = db.get(PendingLoginRow, (agent_id, user))
        if row is None:
            db.add(PendingLoginRow(agent_id=agent_id, user_id=user, sealed=sealed))
        else:
            row.sealed, row.created_at = sealed, now()

    def pending(self, db: Session, agent_id: str, user: str) -> dict[str, Any] | None:
        row = db.get(PendingLoginRow, (agent_id, user))
        if row is None:
            return None
        made = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
        if made < now() - timedelta(hours=PENDING_HOURS):
            return None
        return self.sealer.open(f"pending:{agent_id}:{user}", row.sealed) or None

    def take_pending(self, db: Session, agent_id: str, user: str) -> dict[str, Any] | None:
        """The pending login, removed (POST /connections puts it into the new connection)."""
        login = self.pending(db, agent_id, user)
        row = db.get(PendingLoginRow, (agent_id, user))
        if row is not None:
            db.delete(row)
        return login


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: Annotated[str, Field(max_length=32)] | None = None
    agent_id: Annotated[str, Field(pattern=ID)] | None = None

    @model_validator(mode="after")
    def _one(self) -> "StartRequest":
        if (self.connection_id is None) == (self.agent_id is None):
            raise ValueError("give connection_id or agent_id")
        return self


class StartOut(BaseModel):
    url: str


class CallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, Field(min_length=1, max_length=2000)]
    state: Annotated[str, Field(min_length=1, max_length=2000)]


class GoogleConnected(BaseModel):
    agent_id: str
    connection_id: str | None = Field(description="None: kept until the agent is connected")
    settings_status: dict[str, dict[str, Any]]
    delivered: str | None = None


class TokenOut(BaseModel):
    access_token: str
    expires_in: int


def install(app: FastAPI, routes: Routes) -> None:
    DB, User, MaybeUser = routes.DB, routes.User, routes.MaybeUser
    bearer = HTTPBearer(auto_error=False)
    Cred = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    def configured() -> Google:
        if routes.google is None:
            raise problem(
                503,
                "GOOGLE_NOT_CONFIGURED",
                "Google 계정 연결이 설정되지 않았어요 (GOOGLE_OAUTH_CLIENT_ID, "
                "GOOGLE_OAUTH_CLIENT_SECRET, HUB_SECRET)",
            )
        return routes.google

    def active(db: Session, connection_id: str) -> tuple[ConnectionRow, AgentRow]:
        conn = db.get(ConnectionRow, connection_id)
        if conn is None or not conn.active:
            raise problem(404, "UNKNOWN_CONNECTION", f"no active connection {connection_id!r}")
        row = db.get(AgentRow, conn.agent_id)
        if row is None or google_entry(row) is None:
            raise problem(422, "NO_GOOGLE_SETTING", f"{conn.agent_id} asks for no Google account")
        return conn, row

    @app.post("/oauth/google/start")
    def google_start(body: StartRequest, db: DB, who: User) -> StartOut:
        """Where to send the person to sign in with Google, for a connection they made or for an
        agent they are about to connect."""
        google = configured()
        if body.connection_id is not None:
            conn, _ = active(db, body.connection_id)
            may_change(routes, conn, who)
            url = google.start_url(who.id, connection_id=conn.id, agent_id=None)
        else:
            row = routes.seen(db, body.agent_id, who)
            if google_entry(row) is None:
                raise problem(422, "NO_GOOGLE_SETTING", f"{row.id} asks for no Google account")
            url = google.start_url(who.id, connection_id=None, agent_id=row.id)
        return StartOut(url=url)

    @app.post("/oauth/google/callback")
    def google_callback(body: CallbackRequest, db: DB, who: MaybeUser) -> GoogleConnected:
        """Agent Cloud forwards Google's {code, state} here. The person is the one in the signed
        state (their session, when the screen sends it, must be the same)."""
        google = configured()
        state = google.read_state(body.state)
        user = str(state.get("u"))
        if who is not None and who.id != user:
            raise problem(403, "NOT_YOURS", "this sign-in was started by someone else")
        if state.get("c"):
            conn, row = active(db, str(state["c"]))
            if routes.member_id(user) and conn.created_by != user:
                raise problem(403, "NOT_YOURS", "only the person who connected it sets it up")
        else:
            conn, row = None, db.get(AgentRow, str(state.get("a")))
            if row is None or row.removed or google_entry(row) is None:
                raise problem(404, "UNKNOWN_AGENT", "that agent is gone")
        google.use_state(state)
        try:
            login = google.exchange(body.code)
        except GoogleError as e:
            raise problem(e.status, e.reason_code, e.message) from e
        entry = google_entry(row)
        assert entry is not None
        if conn is None:
            google.save_pending(db, row.id, user, login)
            audit(db, user, "google", row.id, detail="signed in before connecting")
            db.commit()
            values = {entry.name: login}
            return GoogleConnected(
                agent_id=row.id,
                connection_id=None,
                settings_status=routes.settings.status(row, values, show_email=True),
            )
        values = routes.settings.values(conn)
        values[entry.name] = login
        routes.settings.save(conn, values)
        google.forget(conn.id)
        audit(db, user, "google", row.id, conn.id, detail="connected")
        db.commit()
        return GoogleConnected(
            agent_id=row.id,
            connection_id=conn.id,
            settings_status=routes.settings.status(row, values, show_email=True),
            delivered=routes.deliver(row, conn),
        )

    @app.get("/connections/{connection_id}/oauth/google/token")
    def google_token(connection_id: str, db: DB, cred: Cred) -> TokenOut:
        """For the connected agent itself (Bearer: its own Hub-issued token): a short-lived Google
        access token of the account its person connected."""
        conn = db.get(ConnectionRow, connection_id)
        given = token_hash(cred.credentials) if cred is not None else None
        if conn is None or not conn.active or given is None or conn.token_hash != given:
            raise problem(401, "UNAUTHORIZED", "only the connected agent itself, with its token")
        google = configured()
        row = db.get(AgentRow, conn.agent_id)
        entry = google_entry(row) if row is not None else None
        if row is None or entry is None:
            raise problem(404, "NO_GOOGLE_SETTING", f"{conn.agent_id} asks for no Google account")
        values = routes.settings.values(conn)
        login = values.get(entry.name)
        if not isinstance(login, dict) or not login.get("refresh_token"):
            raise problem(409, "GOOGLE_NOT_CONNECTED", "Google 계정이 연결되지 않았어요")
        try:
            token, expires_in = google.access_token(conn.id, login["refresh_token"])
        except GoogleError as e:
            if e.reason_code == "GOOGLE_NOT_CONNECTED":  # revoked at Google: forget the login
                values.pop(entry.name, None)
                routes.settings.save(conn, values)
                audit(db, "hub", "google", row.id, conn.id, detail="revoked at Google")
                db.commit()
            raise problem(e.status, e.reason_code, e.message) from e
        return TokenOut(access_token=token, expires_in=expires_in)
