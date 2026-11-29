"""Options of the Hub's cloud features (docs/evening-scenario.md §6-7), read from the environment,
and what the route modules (settings.py, oauth.py) share with main.py's create_app.

Environment (build() reads it with `Options.from_env`):
- HUB_SECRET: the key for connection settings (HKDF -> AES-GCM) and signed OAuth states. Without
  it the Hub keeps no setting value and Google cannot be connected.
- HUB_HOME_RUNNER_URL: the home's runner (LG Home Agent), for chats with `root`; default
  HUB_LAUNCHER_URL (one runner for everything, as in the local docker compose).
- HUB_STUDIO_URL: Studio, to fetch an approved agent's files again when the runtime lost them.
- GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REDIRECT_URI: the Google
  login of agents that declare a Google setting (no client: 503 GOOGLE_NOT_CONFIGURED).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import HTTPException

DEFAULT_REDIRECT = "http://127.0.0.1:3000/api/oauth/google/callback"


def problem(code: int, reason_code: str, message: str, **extra: object) -> HTTPException:
    """The Hub's error shape (main.py `_problem`)."""
    return HTTPException(code, {"reason_code": reason_code, "message": message, **extra})


@dataclass(frozen=True)
class GoogleClient:
    client_id: str
    client_secret: str
    redirect_uri: str


@dataclass
class Options:
    hub_secret: str | None = None
    home_runner_url: str | None = None
    studio_url: str | None = None
    google: GoogleClient | None = None
    # Tests: where the calls go instead of the network, and a clock that does not wait.
    home_runner_transport: httpx.BaseTransport | None = None
    studio_transport: httpx.BaseTransport | None = None
    a2a_transport: httpx.BaseTransport | None = None
    google_transport: httpx.BaseTransport | None = None
    poll_every: float = 1.0  # first wait between GetTask polls of an external agent
    chat_budget: float = 90.0  # longest wait for an external agent's working task
    sleep: Callable[[float], None] = time.sleep

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Options:
        env = os.environ if env is None else env
        client_id = env.get("GOOGLE_OAUTH_CLIENT_ID") or ""
        client_secret = env.get("GOOGLE_OAUTH_CLIENT_SECRET") or ""
        google = (
            GoogleClient(
                client_id, client_secret, env.get("GOOGLE_OAUTH_REDIRECT_URI") or DEFAULT_REDIRECT
            )
            if client_id and client_secret
            else None
        )
        return cls(
            hub_secret=env.get("HUB_SECRET") or None,
            home_runner_url=env.get("HUB_HOME_RUNNER_URL") or None,
            studio_url=env.get("HUB_STUDIO_URL") or None,
            google=google,
        )


@dataclass
class Routes:
    """What settings.py and oauth.py need from create_app to declare their routes."""

    DB: Any  # Annotated[Session, Depends(get_db)]
    User: Any  # Annotated[Caller, Depends(a_user)]: a person (account or config user)
    MaybeUser: Any  # Annotated[Caller | None, ...]: the same, or nobody (no bearer token)
    member: Callable[[Any], bool]  # (caller) an account, not a config caller
    member_id: Callable[[str], bool]  # (caller id) the same
    seen: Callable[[Any, str, Any], Any]  # (db, agent id, caller) -> the agent it may see, or 404
    settings: Any  # settings.ConnectionSettings
    deliver: Callable[[Any, Any], str | None]  # (agent row, connection) -> pushed to the runtime?
    google: Any  # oauth.Google | None
