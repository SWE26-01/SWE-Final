"""Naver Search for the agents made in Studio: shopping prices, the web, news and blogs, with the
platform's Naver Search key (developers.naver.com, the 검색 API).

    GET  /search/naver/setup   people: whether the Hub has a key (never its values)
    PUT  /search/naver/setup   people: set it once {client_id, client_secret}; Naver checks it
                               first, then it is sealed with a key from HUB_SECRET like the Google
                               client. Only whoever set it, or a config caller, may replace it.
    POST /search/naver         a Studio agent connected in the Hub (Bearer: its own Hub token):
                               {kind: shop | web | news | blog, query, display, sort, mall}
                               -> {total, items}: what the agent needs of each result, tags removed

The key comes from NAVER_CLIENT_ID / NAVER_CLIENT_SECRET, else from the screens; without one a
search answers 409 NAVER_NOT_SET_UP (the screens then ask for it). The key never leaves the Hub:
agents only get results. Each agent may search SEARCH_PER_HOUR times an hour and the Hub
DAILY_LIMIT times a day (Naver's free quota is 25,000). Queries and results are never logged: the
agent, the kind and how it ended only.
"""

# No `from __future__ import annotations`: this module declares FastAPI routes.
import html
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from agenthub.context import Routes, problem
from agenthub.oauth import PlatformSecretRow
from agenthub.settings import Sealer
from agenthub.store import AgentRow, active_connection, audit, now

log = logging.getLogger("agenthub.search")

API = "https://openapi.naver.com/v1/search"
SETUP = "naver_search"  # platform_secrets row of the key set through the Hub
PATHS = {"shop": "shop", "web": "webkr", "news": "news", "blog": "blog"}
SORTS = {"shop": ("sim", "date", "asc", "dsc"), "news": ("sim", "date"), "blog": ("sim", "date")}
SEARCH_PER_HOUR = 240
DAILY_LIMIT = 20_000
MALL_POOL = 100  # results a mall filter looks through (Naver's most per call)
CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{10,40}$")
CLIENT_SECRET = re.compile(r"^[A-Za-z0-9_-]{6,40}$")
_TAGS = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class NaverKey:
    client_id: str
    client_secret: str


class SearchError(Exception):
    def __init__(self, status: int, reason_code: str, message: str) -> None:
        super().__init__(reason_code)
        self.status, self.reason_code, self.message = status, reason_code, message


def _text(value: Any, limit: int = 300) -> str:
    """Naver's highlighted HTML as plain text: <b> tags and entities gone, one line."""
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(_TAGS.sub("", value)).split())[:limit]


def _price(value: Any) -> int | None:
    try:
        n = int(str(value))
    except ValueError:
        return None
    return n if n > 0 else None


def trim(kind: str, item: dict[str, Any]) -> dict[str, Any]:
    """One result, with only what an agent needs."""
    if kind == "shop":
        category = ">".join(c for c in (item.get(f"category{i}") for i in range(1, 5)) if c)
        return {
            "title": _text(item.get("title"), 200),
            "price": _price(item.get("lprice")),
            "mall": _text(item.get("mallName"), 60),
            "brand": _text(item.get("brand") or item.get("maker"), 60) or None,
            "category": category[:120] or None,
            "link": item.get("link") or None,
        }
    out = {
        "title": _text(item.get("title"), 200),
        "link": item.get("originallink") or item.get("link") or None,
        "snippet": _text(item.get("description"), 300),
    }
    if kind == "news" and item.get("pubDate"):
        out["date"] = str(item["pubDate"])[:40]
    if kind == "blog" and re.fullmatch(r"\d{8}", str(item.get("postdate") or "")):
        d = str(item["postdate"])
        out["date"] = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return out


class NaverSearch:
    def __init__(
        self,
        key: NaverKey | None,
        sealer: Sealer | None,
        http: httpx.Client,
        clock: Callable[[], float] = time.time,
    ) -> None:
        # The environment's key wins; else the one set through the Hub (load / store).
        self.from_env = key is not None
        self.key = key
        self.set_by: str | None = None
        self.sealer = sealer
        self._loaded = key is not None
        self._http = http
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}  # agent -> its searches in the last hour
        self._day: tuple[int, int] = (0, 0)  # (day number, searches that day)
        self._lock = threading.Lock()

    # --- the key -------------------------------------------------------------------------------

    def load(self, db: Session) -> NaverKey | None:
        if self.key is not None or self._loaded or self.sealer is None:
            return self.key
        row = db.get(PlatformSecretRow, SETUP)
        values = self.sealer.open(f"platform:{SETUP}", row.sealed) if row is not None else {}
        if values.get("client_id") and values.get("client_secret"):
            self.key = NaverKey(values["client_id"], values["client_secret"])
            self.set_by = row.set_by if row is not None else None
        self._loaded = True
        return self.key

    def store(self, db: Session, key: NaverKey, who: str) -> None:
        assert self.sealer is not None
        values = {"client_id": key.client_id, "client_secret": key.client_secret}
        sealed = self.sealer.seal(f"platform:{SETUP}", values)
        row = db.get(PlatformSecretRow, SETUP)
        if row is None:
            db.add(PlatformSecretRow(name=SETUP, sealed=sealed, set_by=who))
        else:
            row.sealed, row.set_by, row.updated_at = sealed, who, now()
        self.key, self.set_by, self._loaded = key, who, True

    # --- limits --------------------------------------------------------------------------------

    def allow(self, agent_id: str) -> bool:
        """Count one search for `agent_id`, or False when it or the Hub is over its limit."""
        t = self._clock()
        day = int(t // 86_400)
        with self._lock:
            if self._day[0] != day:
                self._day = (day, 0)
            if self._day[1] >= DAILY_LIMIT:
                return False
            calls = self._calls.setdefault(agent_id, deque())
            while calls and t - calls[0] >= 3600:
                calls.popleft()
            if len(calls) >= SEARCH_PER_HOUR:
                return False
            calls.append(t)
            self._day = (day, self._day[1] + 1)
            return True

    # --- Naver ---------------------------------------------------------------------------------

    def search(
        self,
        key: NaverKey,
        kind: str,
        query: str,
        display: int = 10,
        sort: str | None = None,
        mall: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"query": query, "display": MALL_POOL if mall else display}
        if sort and sort in SORTS.get(kind, ()):
            params["sort"] = sort
        try:
            r = self._http.get(
                f"{API}/{PATHS[kind]}.json",
                params=params,
                headers={
                    "X-Naver-Client-Id": key.client_id,
                    "X-Naver-Client-Secret": key.client_secret,
                },
                timeout=8,
            )
        except httpx.HTTPError as e:
            raise SearchError(502, "NAVER_FAILED", "네이버 검색에 연결하지 못했어요") from e
        if r.status_code in (401, 403):
            raise SearchError(409, "NAVER_KEY_REFUSED", "네이버가 이 검색 키를 받지 않았어요")
        if r.status_code == 429:
            raise SearchError(
                429, "NAVER_QUOTA", "네이버 검색 한도를 넘었어요. 잠시 뒤에 다시 해 주세요"
            )
        if r.status_code != 200:
            raise SearchError(502, "NAVER_FAILED", "네이버 검색이 답하지 않았어요")
        try:
            data = r.json()
        except ValueError as e:
            raise SearchError(502, "NAVER_FAILED", "네이버 검색의 답을 읽지 못했어요") from e
        items = [trim(kind, it) for it in data.get("items") or [] if isinstance(it, dict)]
        if mall:
            items = [it for it in items if mall.lower() in (it.get("mall") or "").lower()]
        total = data.get("total") if isinstance(data.get("total"), int) else len(items)
        return {"total": total, "items": items[:display]}


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: Annotated[str, Field(max_length=100)]
    client_secret: Annotated[str, Field(max_length=100)]


class SetupOut(BaseModel):
    configured: bool
    source: Literal["env", "hub"] | None
    set_by: str | None = None


class SearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["shop", "web", "news", "blog"] = "shop"
    query: Annotated[str, Field(min_length=1, max_length=100)]
    display: Annotated[int, Field(ge=1, le=20)] = 10
    sort: Literal["sim", "date", "asc", "dsc"] | None = None
    mall: Annotated[str, Field(min_length=1, max_length=30)] | None = None


class SearchOut(BaseModel):
    total: int
    items: list[dict[str, Any]]


def install(app: FastAPI, routes: Routes, naver: NaverSearch | None, agent: Any) -> None:
    """`agent`: the Callers dependency of agents (config agents and agents connected in the Hub)."""
    DB, User = routes.DB, routes.User

    def setup_out(db: Session) -> SetupOut:
        key = naver.load(db) if naver is not None else None
        return SetupOut(
            configured=key is not None,
            source=None if naver is None or key is None else ("env" if naver.from_env else "hub"),
            set_by=None if naver is None or naver.from_env else naver.set_by,
        )

    @app.get("/search/naver/setup")
    def naver_setup(db: DB, who: User) -> SetupOut:
        """Whether the agents can search Naver now (never the key)."""
        return setup_out(db)

    @app.put("/search/naver/setup")
    def set_naver_setup(body: SetupIn, db: DB, who: User) -> SetupOut:
        """Set the platform's Naver Search key once, from the screens (sealed; never shown)."""
        if naver is None or (naver.sealer is None and not naver.from_env):
            raise problem(
                503, "NAVER_NOT_CONFIGURED", "검색 키를 저장하려면 허브에 HUB_SECRET이 있어야 해요"
            )
        if naver.from_env:
            raise problem(409, "CONFIGURED_BY_ENV", "네이버 검색 키는 서버 환경에 이미 있어요")
        key = NaverKey(body.client_id.strip(), body.client_secret.strip())
        if not CLIENT_ID.match(key.client_id) or not CLIENT_SECRET.match(key.client_secret):
            raise problem(422, "BAD_KEY", "Client ID와 Client Secret을 확인해 주세요")
        naver.load(db)
        replacing = naver.key is not None and naver.set_by not in (None, who.id)
        if replacing and routes.member_id(who.id):
            raise problem(403, "NOT_SETTER", "처음 넣은 사람만 바꿀 수 있어요")
        try:  # Naver checks the key before the Hub keeps it
            naver.search(key, "shop", "생수", display=1)
        except SearchError as e:
            if e.reason_code == "NAVER_KEY_REFUSED":
                raise problem(
                    422,
                    "BAD_KEY",
                    "네이버가 이 키를 받지 않았어요. "
                    "애플리케이션의 사용 API에 '검색'이 있는지 확인해 주세요",
                ) from e
            raise problem(e.status, e.reason_code, e.message) from e
        naver.store(db, key, who.id)
        audit(db, who.id, "naver_setup", None, detail="key set through the Hub")
        db.commit()
        return setup_out(db)

    @app.post("/search/naver")
    def search(body: SearchIn, db: DB, who: agent) -> SearchOut:
        """For an agent made in Studio, with its own Hub token: one Naver search."""
        row = db.get(AgentRow, who.id)
        if row is None or row.origin != "studio" or active_connection(db, who.id) is None:
            raise problem(403, "NOT_ALLOWED", "Studio에서 만든, 연결된 에이전트만 검색할 수 있어요")
        key = naver.load(db) if naver is not None else None
        if key is None or naver is None:
            raise problem(
                409, "NAVER_NOT_SET_UP", "허브에 네이버 검색 키가 아직 없어요. 화면에서 넣어 주세요"
            )
        if not naver.allow(who.id):
            raise problem(429, "SEARCH_LIMIT", "검색을 너무 자주 했어요. 잠시 뒤에 다시 해 주세요")
        try:
            found = naver.search(key, body.kind, body.query, body.display, body.sort, body.mall)
        except SearchError as e:
            log.info("search %s %s: %s", who.id, body.kind, e.reason_code)
            raise problem(e.status, e.reason_code, e.message) from e
        log.info("search %s %s: %d items", who.id, body.kind, len(found["items"]))
        return SearchOut(**found)
