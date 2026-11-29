"""Per-install settings: what an agent needs from the person who connects it (its `settings_schema`)
and the values they give, kept encrypted with their connection.

- Studio agents declare their schema when Studio registers them (text, secret, or a Google login).
  External agents get theirs from the standard `securitySchemes` of their Agent Card: an API key
  or an HTTP bearer/basic credential becomes a secret setting the Hub attaches when it calls that
  agent; an OAuth 2 / OpenID Connect scheme is a Google login when Google is its provider, and is
  marked `unsupported` otherwise.
- Values are sealed with AES-GCM under a key derived from HUB_SECRET (HKDF-SHA256), bound to their
  connection. They are never logged, never shown again (outputs say only `saved`), and reach only
  the runtime that runs that Studio agent (POST /launch, PUT /agents/<id>/settings) or the external
  agent they are for. A Google login keeps its refresh token here; agents borrow short-lived access
  tokens (oauth.py).
"""

# No `from __future__ import annotations`: this module declares FastAPI routes.
import base64
import binascii
import json
import logging
import os
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import FastAPI
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from agenthub.context import Routes, problem
from agenthub.store import AgentRow, ConnectionRow, audit
from homeconfig.models import Caller

log = logging.getLogger("agenthub.settings")

SETTING_NAME = r"^[a-z][a-z0-9_]{0,31}$"
VALUE_MAX = 2000  # characters of one value
MAX_SETTINGS = 10
SettingName = Annotated[str, Field(pattern=SETTING_NAME)]
SettingValue = Annotated[str, Field(max_length=VALUE_MAX)]


# The Google permissions an agent's login may ask for: reading the calendar, making events in it
# (calendar.events also reads them; nothing deletes), and reading Gmail.
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GOOGLE_SCOPES = (CALENDAR_SCOPE, CALENDAR_EVENTS_SCOPE, GMAIL_SCOPE)


class SettingSpec(BaseModel):
    """One entry of an agent's `settings_schema`."""

    model_config = ConfigDict(extra="forbid")
    name: SettingName
    label: Annotated[str, Field(min_length=1, max_length=80)]
    type: Literal["text", "secret", "oauth"]
    provider: Literal["google"] | None = None
    required: bool = False
    help: Annotated[str, Field(max_length=200)] | None = None
    unsupported: bool = Field(
        default=False, description="asked by the agent's card in a way the Hub cannot fill"
    )
    scopes: list[str] | None = Field(
        default=None,
        description="a Google login: the read-only permissions it asks for (default: Calendar)",
    )

    @model_validator(mode="after")
    def _provider(self) -> "SettingSpec":
        if self.type == "oauth" and self.provider is None and not self.unsupported:
            raise ValueError("an oauth setting needs provider google (or unsupported)")
        if self.type != "oauth" and self.provider is not None:
            raise ValueError("only an oauth setting has a provider")
        if self.scopes is not None:
            if self.provider != "google":
                raise ValueError("only a Google login has scopes")
            unknown = [s for s in self.scopes if s not in GOOGLE_SCOPES]
            if unknown or not self.scopes or len(set(self.scopes)) != len(self.scopes):
                raise ValueError(f"scopes must be some of {', '.join(GOOGLE_SCOPES)}")
        return self

    def google_scopes(self) -> list[str]:
        """What this Google login asks Google for (agents registered without scopes: Calendar)."""
        return list(self.scopes or [CALENDAR_SCOPE])


def _unique(specs: list[SettingSpec]) -> list[SettingSpec]:
    names = [s.name for s in specs]
    if len(names) != len(set(names)):
        raise ValueError("setting names must be unique")
    return specs


SettingsSchema = Annotated[
    list[SettingSpec], Field(max_length=MAX_SETTINGS), AfterValidator(_unique)
]


def dump_spec(spec: SettingSpec) -> dict[str, Any]:
    """{name, label, type, provider?, required, help?} (+ unsupported: true when it is)."""
    out = spec.model_dump(exclude_none=True)
    if not spec.unsupported:
        out.pop("unsupported")
    return out


def dump_schema(specs: list[SettingSpec]) -> list[dict[str, Any]]:
    return [dump_spec(s) for s in specs]


def schema_of(row: AgentRow) -> list[SettingSpec]:
    """The agent's schema as stored (an entry that no longer validates is skipped)."""
    found = []
    for raw in row.settings_schema or []:
        try:
            found.append(SettingSpec.model_validate(raw))
        except ValueError:
            log.warning("agent %s: a settings_schema entry is not valid", row.id)
    return found


def google_entry(row: AgentRow) -> SettingSpec | None:
    return next(
        (
            s
            for s in schema_of(row)
            if s.type == "oauth" and s.provider == "google" and not s.unsupported
        ),
        None,
    )


class Sealer:
    """AES-GCM with a key derived from HUB_SECRET; `bound_to` (the connection) is authenticated
    too, so a sealed blob copied to another connection does not open."""

    def __init__(self, secret: str) -> None:
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"agenthub",
            info=b"agenthub/connection-settings/v1",
        ).derive(secret.encode())
        self._aead = AESGCM(key)

    def seal(self, bound_to: str, values: dict[str, Any]) -> str:
        nonce = os.urandom(12)
        sealed = self._aead.encrypt(nonce, json.dumps(values).encode(), bound_to.encode())
        return "v1." + base64.urlsafe_b64encode(nonce + sealed).decode()

    def open(self, bound_to: str, blob: str | None) -> dict[str, Any]:
        if not blob:
            return {}
        try:
            raw = base64.urlsafe_b64decode(blob.removeprefix("v1."))
            data = json.loads(self._aead.decrypt(raw[:12], raw[12:], bound_to.encode()))
        except (InvalidTag, ValueError, binascii.Error):
            log.warning("settings of %s do not open (HUB_SECRET changed?)", bound_to)
            return {}
        return data if isinstance(data, dict) else {}


def _saved(spec: SettingSpec, value: Any) -> bool:
    if spec.unsupported:
        return False
    if spec.type == "oauth":
        return isinstance(value, dict) and bool(value.get("refresh_token"))
    return isinstance(value, str) and bool(value)


class ConnectionSettings:
    """The values of one connection: checked against the agent's schema, sealed, and reported
    only as saved or not (and the Google account's address, to the person who connected it)."""

    def __init__(self, sealer: Sealer | None) -> None:
        self.sealer = sealer

    def values(self, conn: ConnectionRow) -> dict[str, Any]:
        if self.sealer is None:
            return {}
        return self.sealer.open(f"connection:{conn.id}", conn.settings_blob)

    def save(self, conn: ConnectionRow, values: dict[str, Any]) -> None:
        if not values:
            conn.settings_blob = None
            return
        if self.sealer is None:
            raise problem(
                503,
                "SETTINGS_UNAVAILABLE",
                "the Hub keeps no setting values without HUB_SECRET",
            )
        conn.settings_blob = self.sealer.seal(f"connection:{conn.id}", values)

    def check_new(self, row: AgentRow, given: dict[str, str] | None) -> dict[str, Any]:
        """The values a person gives when connecting: known names only, every required one given
        (a Google login may follow after connecting). Raises 422 before anything changes."""
        schema = {s.name: s for s in schema_of(row)}
        given = {k: v for k, v in (given or {}).items() if v is not None}
        unknown = sorted(k for k in given if k not in schema)
        if unknown:
            raise problem(
                422,
                "UNKNOWN_SETTING",
                f"{row.id} has no setting {', '.join(unknown)}",
                names=unknown,
            )
        fixed = sorted(k for k in given if schema[k].type == "oauth" or schema[k].unsupported)
        if fixed:
            raise problem(
                422,
                "NOT_TYPED",
                "a Google account is connected with 'Google 계정 연결', not typed in",
                names=fixed,
            )
        values: dict[str, Any] = {k: v for k, v in given.items() if v.strip()}
        missing = [
            s.name
            for s in schema.values()
            if s.required and s.type != "oauth" and not s.unsupported and s.name not in values
        ]
        if missing:
            raise problem(
                422,
                "MISSING_SETTINGS",
                f"{row.id} needs {', '.join(schema[m].label for m in missing)}",
                names=missing,
            )
        if values and self.sealer is None:
            raise problem(
                503, "SETTINGS_UNAVAILABLE", "the Hub keeps no setting values without HUB_SECRET"
            )
        return values

    def update(
        self, row: AgentRow, conn: ConnectionRow, changes: dict[str, str | None]
    ) -> dict[str, Any]:
        """Set (a value) or clear (null or "") the given names; the others stay. Clearing the
        Google setting disconnects the Google account."""
        schema = {s.name: s for s in schema_of(row)}
        unknown = sorted(k for k in changes if k not in schema)
        if unknown:
            raise problem(
                422,
                "UNKNOWN_SETTING",
                f"{row.id} has no setting {', '.join(unknown)}",
                names=unknown,
            )
        values = self.values(conn)
        for name, value in changes.items():
            spec = schema[name]
            if spec.unsupported or (spec.type == "oauth" and value):
                raise problem(
                    422,
                    "NOT_TYPED",
                    f"{spec.label}: connect it with 'Google 계정 연결'"
                    if spec.type == "oauth"
                    else f"{spec.label} cannot be set here",
                    names=[name],
                )
            if value and value.strip():
                values[name] = value
            elif spec.required and spec.type != "oauth":
                raise problem(422, "REQUIRED_SETTING", f"{spec.label} is required", names=[name])
            else:
                values.pop(name, None)
        self.save(conn, values)
        return values

    def status(
        self, row: AgentRow, values: dict[str, Any], show_email: bool
    ) -> dict[str, dict[str, Any]]:
        """{name: {saved, email}} for the screens; never a value. `email` is the Google account's,
        for the Google setting only and only for whoever may see it."""
        out: dict[str, dict[str, Any]] = {}
        for spec in schema_of(row):
            saved = _saved(spec, values.get(spec.name))
            email = None
            if saved and spec.type == "oauth" and show_email:
                email = values[spec.name].get("email") or None
            out[spec.name] = {"saved": saved, "email": email}
        return out

    def for_runtime(self, row: AgentRow, conn: ConnectionRow | None) -> dict[str, str]:
        """The values the runtime of a Studio agent gets: text and secret ones. A Google login
        stays here (the agent asks GET /connections/{id}/oauth/google/token)."""
        if conn is None:
            return {}
        values = self.values(conn)
        return {
            s.name: values[s.name]
            for s in schema_of(row)
            if s.type in ("text", "secret") and isinstance(values.get(s.name), str)
        }

    def missing(self, row: AgentRow, conn: ConnectionRow) -> list[SettingSpec]:
        """Required settings without a value (a Google login included)."""
        values = self.values(conn)
        return [
            s
            for s in schema_of(row)
            if s.required and not s.unsupported and not _saved(s, values.get(s.name))
        ]


# --- external agents: the card's securitySchemes ------------------------------------------------

GOOGLE_HOSTS = ("accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com")


def _slug(key: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", key.strip().lower()).strip("_")[:32]
    if not name or not name[0].isalpha():
        name = ("s_" + name)[:32]
    return name


def _google(scheme: dict[str, Any]) -> bool:
    urls: list[str] = []
    if isinstance(scheme.get("oauth2MetadataUrl"), str):
        urls.append(scheme["oauth2MetadataUrl"])
    if isinstance(scheme.get("openIdConnectUrl"), str):
        urls.append(scheme["openIdConnectUrl"])
    for flow in (scheme.get("flows") or {}).values():
        if isinstance(flow, dict):
            urls += [v for k, v in flow.items() if k.endswith("Url") and isinstance(v, str)]
    hosts = {urlparse(u).hostname or "" for u in urls}
    return bool(hosts) and all(h in GOOGLE_HOSTS for h in hosts)


def card_schemes(card: dict[str, Any] | None) -> list[tuple[str, str, dict[str, Any]]]:
    """(setting name, kind, scheme) for each entry of the card's `securitySchemes`. Kinds:
    api_key, bearer, basic, google, unsupported."""
    schemes = (card or {}).get("securitySchemes")
    if not isinstance(schemes, dict):
        return []
    found: list[tuple[str, str, dict[str, Any]]] = []
    taken: set[str] = set()
    for key, wrapped in list(schemes.items())[:MAX_SETTINGS]:
        if not isinstance(wrapped, dict):
            continue
        name = _slug(str(key))
        while name in taken:
            name = (name[:29] + f"_{len(taken)}")[:32]
        taken.add(name)
        api_key = wrapped.get("apiKeySecurityScheme")
        http = wrapped.get("httpAuthSecurityScheme")
        oauth = wrapped.get("oauth2SecurityScheme") or wrapped.get("openIdConnectSecurityScheme")
        if isinstance(api_key, dict) and api_key.get("name"):
            found.append((name, "api_key", api_key))
        elif isinstance(http, dict) and str(http.get("scheme", "")).lower() in ("bearer", "basic"):
            found.append((name, str(http["scheme"]).lower(), http))
        elif isinstance(oauth, dict) and _google(oauth):
            found.append((name, "google", oauth))
        else:
            found.append((name, "unsupported", next(iter(wrapped.values()), {}) or {}))
    return found


def _required(card: dict[str, Any]) -> set[str]:
    """Scheme keys the card's securityRequirements name (v0.3 cards: `security`)."""
    keys: set[str] = set()
    for req in card.get("securityRequirements") or card.get("security") or []:
        if isinstance(req, dict):
            schemes = req.get("schemes") if isinstance(req.get("schemes"), dict) else req
            keys |= {str(k) for k in schemes}
    return keys


def schema_from_card(card: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The settings an external agent's card asks for."""
    if not card:
        return []
    required = {_slug(k) for k in _required(card)}
    labels = {
        "api_key": "API 키",
        "bearer": "토큰",
        "basic": "아이디:비밀번호",
        "google": "Google 계정",
        "unsupported": "로그인",
    }
    out = []
    for name, kind, scheme in card_schemes(card):
        description = scheme.get("description") if isinstance(scheme, dict) else None
        spec = SettingSpec(
            name=name,
            label=labels[kind] if kind == "google" else f"{name} {labels[kind]}"[:80],
            type="oauth" if kind in ("google", "unsupported") else "secret",
            provider="google" if kind == "google" else None,
            required=name in required,
            help=str(description)[:200] if description else None,
            unsupported=kind == "unsupported",
        )
        out.append(dump_spec(spec))
    return out


def card_credentials(
    card: dict[str, Any] | None, values: dict[str, Any], google_token: Any = None
) -> tuple[dict[str, str], dict[str, str]]:
    """(headers, query params) to call an external agent with, from the person's settings in the
    way its card asks. `google_token()` gives a Google access token for a Google scheme."""
    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    for name, kind, scheme in card_schemes(card):
        value = values.get(name)
        if kind == "google" and isinstance(value, dict) and google_token is not None:
            headers["Authorization"] = f"Bearer {google_token()}"
        if not isinstance(value, str) or not value:
            continue
        if kind == "bearer":
            headers["Authorization"] = f"Bearer {value}"
        elif kind == "basic":
            headers["Authorization"] = "Basic " + base64.b64encode(value.encode()).decode()
        elif kind == "api_key":
            where, key = str(scheme.get("location", "header")).lower(), str(scheme["name"])
            if where == "query":
                params[key] = value
            elif where == "cookie":
                headers["Cookie"] = f"{key}={value}"
            else:
                headers[key] = value
    return headers, params


# --- routes ------------------------------------------------------------------------------------


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    settings: dict[SettingName, SettingValue | None]


class SettingsOut(BaseModel):
    connection_id: str
    agent_id: str
    settings_status: dict[str, dict[str, Any]]
    delivered: str | None = Field(
        default=None, description="Studio agents: sent to the runtime (delivered), or why not"
    )


def may_change(routes: Routes, conn: ConnectionRow, who: Caller) -> None:
    """Settings belong to the person who connected the agent (config callers manage all)."""
    if routes.member(who) and conn.created_by != who.id:
        raise problem(
            403, "NOT_YOURS", f"@{conn.created_by} connected {conn.agent_id}; only they set it up"
        )


def install(app: FastAPI, routes: Routes) -> None:
    DB, User = routes.DB, routes.User

    @app.put("/connections/{connection_id}/settings")
    def put_settings(connection_id: str, body: SettingsUpdate, db: DB, who: User) -> SettingsOut:
        """Change a connection's settings later: {"settings": {name: value}}; null or "" clears
        one. Studio agents get the new values at once (the runtime's PUT /agents/<id>/settings)."""
        conn = db.get(ConnectionRow, connection_id)
        if conn is None:
            raise problem(404, "UNKNOWN_CONNECTION", f"no connection {connection_id!r}")
        if not conn.active:
            raise problem(409, "ALREADY_REVOKED", f"connection {connection_id} is revoked")
        may_change(routes, conn, who)
        row = db.get(AgentRow, conn.agent_id)
        if row is None:
            raise problem(404, "UNKNOWN_AGENT", f"no agent {conn.agent_id!r}")
        values = routes.settings.update(row, conn, body.settings)
        audit(db, who.id, "settings", row.id, conn.id, detail=", ".join(sorted(body.settings)))
        db.commit()
        return SettingsOut(
            connection_id=conn.id,
            agent_id=row.id,
            settings_status=routes.settings.status(row, values, show_email=True),
            delivered=routes.deliver(row, conn),
        )
