"""Kakao login for people (카카오로 시작하기): an account the first time, a Hub session after.

1. POST /auth/kakao/start {next?, code?, origin?} -> {url}: Kakao's sign-in page for this Hub's app
   (KAKAO_REST_API_KEY), with a `state` signed with a key from HUB_SECRET (else a key of this
   process): where to go afterwards, the sign-up code when one is needed, which redirect address
   was used, a nonce, valid for 10 minutes and once.
2. Kakao sends the person to the screens' callback route (KAKAO_REDIRECT_URI, exactly as
   registered at Kakao; several, comma separated, when more than one site uses it: `origin` picks
   the one on the person's site), which forwards {code, state} to POST /auth/kakao/callback. The
   Hub trades the code at kauth.kakao.com (with KAKAO_CLIENT_SECRET when set), reads the account's
   id and nickname at kapi.kakao.com, finds the Hub account linked to that Kakao id or makes one
   (`kakao_<id>`, no password), and starts a session like POST /auth/login.
The REST API key, the client secret, codes, tokens and e-mail addresses are never logged and never
leave the Hub; the screens only get the session (kept in their httpOnly cookie).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from agenthub.store import Base, now

log = logging.getLogger("agenthub.kakao")

AUTH_URL = "https://kauth.kakao.com/oauth/authorize"
TOKEN_URL = "https://kauth.kakao.com/oauth/token"
ME_URL = "https://kapi.kakao.com/v2/user/me"
STATE_SECONDS = 600


class KakaoLoginRow(Base):
    """A Kakao account linked to a Hub account (the Kakao id, never a token)."""

    __tablename__ = "kakao_logins"

    kakao_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[Any] = mapped_column(DateTime(timezone=True), default=now)


@dataclass(frozen=True)
class KakaoApp:
    rest_api_key: str
    client_secret: str | None
    redirect_uris: tuple[str, ...]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> KakaoApp | None:
        env = os.environ if env is None else env
        key = (env.get("KAKAO_REST_API_KEY") or "").strip()
        uris = tuple(
            u.strip() for u in (env.get("KAKAO_REDIRECT_URI") or "").split(",") if u.strip()
        )
        if not key or not uris:
            return None
        return cls(key, (env.get("KAKAO_CLIENT_SECRET") or "").strip() or None, uris)

    def redirect_for(self, origin: str | None) -> str:
        """The registered address on the person's own site, else the first one."""
        host = (urlsplit(origin or "").hostname or "").lower()
        return next(
            (u for u in self.redirect_uris if (urlsplit(u).hostname or "").lower() == host),
            self.redirect_uris[0],
        )


class KakaoError(Exception):
    def __init__(self, status: int, reason_code: str, message: str) -> None:
        super().__init__(reason_code)
        self.status, self.reason_code, self.message = status, reason_code, message


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def safe_next(path: Any) -> str | None:
    """A path on the same site to go to afterwards (/home, /explore?q=..), never another site."""
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
    ):
        return None
    return path[:300]


class Kakao:
    def __init__(
        self,
        app: KakaoApp,
        secret: str | None,
        http: httpx.Client,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app = app
        self._http = http
        self._clock = clock
        seed = (secret or secrets.token_hex(32)).encode()
        self._key = hashlib.sha256(b"agenthub/kakao-state/v1|" + seed).digest()
        self._used: dict[str, float] = {}
        self._lock = threading.Lock()

    def _mac(self, body: str) -> str:
        return _b64(hmac.new(self._key, body.encode(), hashlib.sha256).digest())

    def start_url(self, *, next_path: str | None, code: str | None, origin: str | None) -> str:
        redirect = self.app.redirect_for(origin)
        payload: dict[str, Any] = {
            "n": secrets.token_urlsafe(12),
            "e": int(self._clock()) + STATE_SECONDS,
            "r": redirect,
        }
        if next_path:
            payload["x"] = next_path
        if code:
            payload["c"] = code[:64]
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        query = {
            "client_id": self.app.rest_api_key,
            "redirect_uri": redirect,
            "response_type": "code",
            "state": f"{body}.{self._mac(body)}",
        }
        return f"{AUTH_URL}?{urlencode(query)}"

    def use_state(self, state: str) -> dict[str, Any]:
        """The signed payload, spent: a bad, expired or used state is refused."""
        body, _, mac = state.partition(".")
        if not body or not hmac.compare_digest(mac, self._mac(body)):
            raise KakaoError(400, "BAD_STATE", "카카오 로그인을 다시 시작해 주세요")
        try:
            payload = json.loads(_unb64(body))
        except (ValueError, binascii.Error) as e:
            raise KakaoError(400, "BAD_STATE", "카카오 로그인을 다시 시작해 주세요") from e
        clock = self._clock()
        if not isinstance(payload, dict) or payload.get("e", 0) < clock:
            raise KakaoError(400, "BAD_STATE", "카카오 로그인이 너무 오래 걸렸어요. 다시 해 주세요")
        with self._lock:
            self._used = {n: e for n, e in self._used.items() if e >= clock}
            if payload.get("n") in self._used:
                raise KakaoError(400, "BAD_STATE", "이미 쓴 로그인이에요. 다시 해 주세요")
            self._used[str(payload.get("n"))] = payload["e"]
        return payload

    def account(self, code: str, redirect: str) -> dict[str, Any]:
        """{id, nickname} of the Kakao account that signed in (its tokens are dropped here)."""
        form = {
            "grant_type": "authorization_code",
            "client_id": self.app.rest_api_key,
            "redirect_uri": redirect,
            "code": code,
        }
        if self.app.client_secret:
            form["client_secret"] = self.app.client_secret
        try:
            r = self._http.post(TOKEN_URL, data=form, timeout=15)
            body = (
                r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            )
            body = body if isinstance(body, dict) else {}
        except (httpx.HTTPError, ValueError) as e:
            log.warning("kakao: token endpoint failed: %s", e.__class__.__name__)
            raise KakaoError(502, "KAKAO_UNREACHABLE", "카카오에 연결할 수 없어요") from e
        token = body.get("access_token")
        if r.status_code != 200 or not isinstance(token, str):
            error = body.get("error_code") or body.get("error")
            log.warning("kakao: token endpoint answered %s (%s)", r.status_code, error)
            raise KakaoError(401, "KAKAO_REJECTED", "카카오 로그인을 다시 해 주세요")
        try:
            me = self._http.get(ME_URL, headers={"Authorization": f"Bearer {token}"}, timeout=15)
            data = me.json()
        except (httpx.HTTPError, ValueError) as e:
            log.warning("kakao: user endpoint failed: %s", e.__class__.__name__)
            raise KakaoError(502, "KAKAO_UNREACHABLE", "카카오에 연결할 수 없어요") from e
        kakao_id = data.get("id") if isinstance(data, dict) else None
        if (
            me.status_code != 200
            or not isinstance(kakao_id, int | str)
            or not str(kakao_id).isdigit()
        ):
            raise KakaoError(401, "KAKAO_REJECTED", "카카오 계정을 읽지 못했어요")
        account = data.get("kakao_account")
        profile = (account.get("profile") or {}) if isinstance(account, dict) else {}
        properties = data.get("properties") if isinstance(data.get("properties"), dict) else {}
        nickname = properties.get("nickname") or (
            profile.get("nickname") if isinstance(profile, dict) else None
        )
        name = (
            nickname.strip()[:40]
            if isinstance(nickname, str) and nickname.strip()
            else "카카오 사용자"
        )
        return {"id": str(kakao_id), "name": name}
