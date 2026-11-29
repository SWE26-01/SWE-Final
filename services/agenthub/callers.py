"""Who calls the Hub, for the routes agents and the runtime use (spec/home-a2a.md 6).

Three kinds of Bearer tokens reach the Hub:
- config callers: the tokens config/agents.yaml names (agents, operators, the home user, services);
- people: an account's login session (agenthub/accounts.py), a `user` caller;
- agents connected in the Hub: their Hub-issued token, an `agent` caller with the agent's id.

/tokens/verify, /ownership, /runtime/* and POST /inbox are for agents and services: a person's
session never passes there.
"""

# No `from __future__ import annotations`: FastAPI reads the dependency annotations below.
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from agenthub.accounts import expired
from agenthub.store import ConnectionRow, SessionRow, token_hash
from homeconfig import HomeConfig
from homeconfig.models import Caller, Role

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Callers:
    """`Annotated` types for route parameters (see common/auth.py for why they are built here)."""

    agent: Any  # config agents and agents connected in the Hub
    runtime: Any  # every config caller and connected agents; no person
    verifier: Any  # config agents and services, and connected agents (POST /tokens/verify)
    person: Any  # people: sessions and the config user (decisions, the scenario's buttons)
    reader: Any  # people and operators (reading the inbox and the scenario)
    is_config: Callable[[Caller], bool]

    def only_self(self, who: Caller, agent_id: str) -> None:
        """A connected agent reads only what concerns itself (GET /runtime/acl/<self>)."""
        if not self.is_config(who) and who.id != agent_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"{who.id} may read only its own")


def make_callers(config: HomeConfig, get_db: Callable[[], Iterator[Session]]) -> Callers:
    def is_config(who: Caller) -> bool:
        known = config.callers.get(who.id)
        return known is not None and known.token == who.token

    def caller(
        cred: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
        db: Annotated[Session, Depends(get_db)],
    ) -> Caller:
        token = cred.credentials if cred is not None else ""
        if token:
            found = config.caller_by_token(token)
            if found is not None:
                return found
            hashed = token_hash(token)
            s = db.get(SessionRow, hashed)
            if s is not None and not expired(s.expires_at):
                return Caller(id=s.user_id, role=Role.USER, token=token)
            conn = db.scalars(
                select(ConnectionRow).where(
                    ConnectionRow.token_hash == hashed, ConnectionRow.active
                )
            ).first()
            if conn is not None:
                return Caller(id=conn.agent_id, role=Role.AGENT, token=token)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or unknown bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    Found = Annotated[Caller, Depends(caller)]

    def check(allowed: Callable[[Caller], bool], who_may: str):
        def dependency(who: Found) -> Caller:
            if not allowed(who):
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"{who_may} only")
            return who

        return Annotated[Caller, Depends(dependency)]

    def person(who: Caller) -> bool:  # a session or the config user
        return who.role is Role.USER

    return Callers(
        agent=check(lambda w: w.role is Role.AGENT, "agents"),
        runtime=check(lambda w: is_config(w) or w.role is Role.AGENT, "agents and services"),
        verifier=check(lambda w: w.role in (Role.AGENT, Role.SERVICE), "agents and services"),
        person=check(person, "people"),
        reader=check(lambda w: person(w) or w.role is Role.OPERATOR, "people and operators"),
        is_config=is_config,
    )
