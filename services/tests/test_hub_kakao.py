"""카카오로 시작하기 (agenthub/kakao.py): Kakao is a mock, no real call leaves the tests."""

import logging
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, bearer

from agenthub.context import Options
from agenthub.kakao import ME_URL, TOKEN_URL, KakaoApp
from agenthub.main import create_app
from agenthub.options import HubOptions
from homeconfig import load_config

CONFIG = load_config(env=ENV)
REDIRECT = "https://swe-phone-app.vercel.app//api/auth/kakao/callback"  # exactly as registered
CLOUD = "https://swe-agent-cloud.vercel.app/api/auth/kakao/callback"
APP = KakaoApp("rest-api-key-123", "kakao-client-secret-456", (REDIRECT, CLOUD))


class FakeKakao:
    def __init__(self) -> None:
        self.forms: list[dict[str, str]] = []
        self.kakao_id = 4242

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.forms.append(form)
            assert form["client_id"] == APP.rest_api_key
            assert form["client_secret"] == APP.client_secret
            if form["code"] != "good-code":
                return httpx.Response(400, json={"error": "invalid_grant", "error_code": "KOE320"})
            return httpx.Response(
                200, json={"access_token": "kakao-access-token", "token_type": "bearer"}
            )
        assert str(request.url) == ME_URL
        assert request.headers["authorization"] == "Bearer kakao-access-token"
        return httpx.Response(200, json={"id": self.kakao_id, "properties": {"nickname": "민수"}})


@pytest.fixture
def kakao() -> FakeKakao:
    return FakeKakao()


def hub_with(fake: FakeKakao, **hub) -> TestClient:
    opts = Options(
        hub_secret="kakao-test-secret", kakao=APP, kakao_transport=httpx.MockTransport(fake)
    )
    return TestClient(
        create_app(
            CONFIG, "sqlite://", sync_cards=False, options=opts, hub_options=HubOptions(**hub)
        )
    )


def start(hub: TestClient, **body) -> dict[str, str]:
    r = hub.post("/auth/kakao/start", json=body)
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://kauth.kakao.com/oauth/authorize?")
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def callback(hub: TestClient, state: str, code: str = "good-code"):
    return hub.post("/auth/kakao/callback", json={"code": code, "state": state})


def test_the_first_kakao_login_makes_the_account_and_the_next_logs_it_in(kakao, caplog):
    caplog.set_level(logging.DEBUG)
    with hub_with(kakao) as hub:
        q = start(hub, next="/home")
        assert q["client_id"] == APP.rest_api_key and q["redirect_uri"] == REDIRECT  # exact, // too
        r = callback(hub, q["state"])
        assert r.status_code == 200, r.text
        first = r.json()
        assert first["user"]["id"] == "kakao_4242" and first["user"]["name"] == "민수"
        assert first["created"] is True and first["next"] == "/home"
        assert kakao.forms[-1]["redirect_uri"] == REDIRECT  # the same address at the token endpoint
        me = hub.get("/auth/me", headers=bearer(first["token"])).json()
        assert me["id"] == "kakao_4242"
        again = callback(hub, start(hub)["state"]).json()
        assert (
            again["user"]["id"] == "kakao_4242"
            and again["created"] is False
            and again["next"] is None
        )
        # A state works once, a forged one never, and a bad code is refused.
        used = callback(hub, q["state"])
        assert used.status_code == 400 and used.json()["detail"]["reason_code"] == "BAD_STATE"
        forged = callback(hub, q["state"].split(".")[0] + ".AAAA")
        assert forged.status_code == 400
        bad = callback(hub, start(hub)["state"], code="bad-code")
        assert bad.status_code == 401 and bad.json()["detail"]["reason_code"] == "KAKAO_REJECTED"
        # Only a path on the same site to go to afterwards.
        assert (
            callback(hub, start(hub, next="https://evil.example")["state"]).json()["next"] is None
        )
        assert callback(hub, start(hub, next="//evil.example")["state"]).json()["next"] is None
    lines = [r.getMessage() for r in caplog.records]
    for secret in (APP.rest_api_key, APP.client_secret, "kakao-access-token", "good-code"):
        assert not any(secret in line for line in lines), secret


def test_the_registered_address_on_the_persons_site_is_used(kakao):
    with hub_with(kakao) as hub:
        assert start(hub, origin="https://swe-agent-cloud.vercel.app")["redirect_uri"] == CLOUD
        assert start(hub, origin="https://other.example")["redirect_uri"] == REDIRECT
        q = start(hub, origin="https://swe-agent-cloud.vercel.app")
        assert callback(hub, q["state"]).status_code == 200
        assert kakao.forms[-1]["redirect_uri"] == CLOUD


def test_a_signup_code_is_needed_for_a_new_account_only(kakao):
    with hub_with(kakao, signup_code="lg-2026") as hub:
        r = callback(hub, start(hub)["state"])
        assert r.status_code == 403 and r.json()["detail"]["reason_code"] == "BAD_SIGNUP_CODE"
        assert callback(hub, start(hub, code="lg-2026")["state"]).status_code == 200
        assert callback(hub, start(hub)["state"]).status_code == 200  # the account exists now


def test_without_kakao_settings_the_routes_say_so():
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=Options())) as hub:
        r = hub.post("/auth/kakao/start", json={})
        assert r.status_code == 503 and r.json()["detail"]["reason_code"] == "KAKAO_NOT_CONFIGURED"
    assert KakaoApp.from_env({"KAKAO_REST_API_KEY": "k"}) is None  # needs the redirect address
    app = KakaoApp.from_env(
        {"KAKAO_REST_API_KEY": "k", "KAKAO_REDIRECT_URI": f"{REDIRECT}, {CLOUD}"}
    )
    assert app is not None and app.redirect_uris == (REDIRECT, CLOUD) and app.client_secret is None
