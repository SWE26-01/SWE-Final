"""Naver Search for the agents made in Studio (agenthub/search.py), and where a Studio agent's
messages go (agenthub/inbox.py). Naver is a mock: no real call ever leaves the tests."""

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, HOME, STUDIO, USER, bearer
from test_hub_settings import SECRET, FakeRuntime, coach

from agenthub import search
from agenthub.context import Options
from agenthub.main import create_app
from agenthub.search import NaverKey
from homeconfig import load_config

CONFIG = load_config(env=ENV)
KEY = {"client_id": "AbCdEf0123456789xyz", "client_secret": "S3cr3tKey1"}

SHOP = [
    {
        "title": "국산 <b>계란</b> 30구",
        "lprice": "8900",
        "mallName": "쿠팡",
        "maker": "행복농장",
        "category1": "식품",
        "category2": "축산물",
        "category3": "계란",
        "category4": "",
        "link": "https://search.shopping.naver.com/1",
    },
    {
        "title": "<b>계란</b> 15구",
        "lprice": "5200",
        "mallName": "G마켓",
        "link": "https://g.example/2",
    },
    {
        "title": "&quot;특란&quot; 30구",
        "lprice": "9900",
        "mallName": "쿠팡",
        "link": "https://c.example/3",
    },
]
NEWS = [
    {
        "title": "<b>계란</b> 값 내려",
        "originallink": "https://news.example/1",
        "link": "https://n.news.naver.com/1",
        "description": "계란 <b>가격</b>이 내렸다",
        "pubDate": "Mon, 30 Nov 2026 09:00:00 +0900",
    }
]


class FakeNaver:
    """openapi.naver.com/v1/search/*: answers with the key above only."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.refuse = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = (
            request.headers.get("x-naver-client-id"),
            request.headers.get("x-naver-client-secret"),
        )
        if self.refuse or key != (KEY["client_id"], KEY["client_secret"]):
            return httpx.Response(
                401, json={"errorCode": "024", "errorMessage": "Authentication failed"}
            )
        path = request.url.path.removeprefix("/v1/search/").removesuffix(".json")
        items = SHOP if path == "shop" else NEWS
        return httpx.Response(200, json={"total": len(items), "items": items})


@pytest.fixture
def naver() -> FakeNaver:
    return FakeNaver()


@pytest.fixture
def hub(naver):
    opts = Options(hub_secret=SECRET, naver_transport=httpx.MockTransport(naver))
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        launcher_url="http://runtime:18700",
        launcher_transport=httpx.MockTransport(FakeRuntime()),
        options=opts,
    )
    with TestClient(app) as c:
        c.post("/agents", json=coach(settings_schema=[]), headers=STUDIO)
        c.post("/agents/coach/share", json={"shared": True}, headers=USER)  # in every catalog
        yield c


def signup(hub: TestClient, username: str) -> dict[str, str]:
    r = hub.post("/auth/signup", json={"username": username, "name": "이름", "password": "secret1"})
    return bearer(r.json()["token"])


def connected(hub: TestClient, who: dict[str, str] = USER) -> dict[str, str]:
    """The Studio agent `coach`, connected by `who`: its own Hub token."""
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=who).json()
    return bearer(conn["token"])


def find(hub: TestClient, agent: dict[str, str], **body) -> httpx.Response:
    return hub.post("/search/naver", json={"query": "계란", **body}, headers=agent)


def test_people_set_the_key_once_and_naver_checks_it_first(hub, naver):
    assert hub.get("/search/naver/setup", headers=USER).json() == {
        "configured": False,
        "source": None,
        "set_by": None,
    }
    bad = hub.put(
        "/search/naver/setup", json={"client_id": "x", "client_secret": "y"}, headers=USER
    )
    assert bad.status_code == 422 and bad.json()["detail"]["reason_code"] == "BAD_KEY"
    naver.refuse = True
    refused = hub.put("/search/naver/setup", json=KEY, headers=USER)
    assert refused.status_code == 422 and refused.json()["detail"]["reason_code"] == "BAD_KEY"
    naver.refuse = False
    ok = hub.put("/search/naver/setup", json=KEY, headers=USER)
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"configured": True, "source": "hub", "set_by": "home_user"}
    assert KEY["client_secret"] not in ok.text
    other = hub.put("/search/naver/setup", json=KEY, headers=signup(hub, "bob"))
    assert other.status_code == 403 and other.json()["detail"]["reason_code"] == "NOT_SETTER"


def test_a_connected_studio_agent_searches_and_never_sees_the_key(hub, naver):
    hub.put("/search/naver/setup", json=KEY, headers=USER)
    agent = connected(hub)
    r = find(hub, agent, mall="쿠팡", sort="asc", display=5)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(i["title"], i["price"], i["mall"]) for i in body["items"]] == [
        ("국산 계란 30구", 8900, "쿠팡"),
        ('"특란" 30구', 9900, "쿠팡"),
    ]
    assert (
        body["items"][0]["brand"] == "행복농장"
        and body["items"][0]["category"] == "식품>축산물>계란"
    )
    sent = naver.calls[-1].url.params
    assert (sent["sort"], sent["display"]) == ("asc", "100")  # a mall filter looks through more
    assert KEY["client_secret"] not in r.text and KEY["client_id"] not in r.text
    news = find(hub, agent, kind="news", sort="date").json()["items"][0]
    assert news == {
        "title": "계란 값 내려",
        "link": "https://news.example/1",
        "snippet": "계란 가격이 내렸다",
        "date": "Mon, 30 Nov 2026 09:00:00 +0900",
    }
    web = find(hub, agent, kind="web", sort="date")
    assert web.status_code == 200 and "sort" not in naver.calls[-1].url.params  # web has none


def test_only_studio_agents_that_are_connected_search(hub):
    hub.put("/search/naver/setup", json=KEY, headers=USER)
    assert find(hub, HOME).json()["detail"]["reason_code"] == "NOT_ALLOWED"  # LG Home Agent
    assert find(hub, USER).status_code == 403  # people search through their agents
    agent = connected(hub)
    conn = hub.get("/connections", headers=USER).json()
    gone = next(c for c in conn if c["agent_id"] == "coach")
    hub.delete(f"/connections/{gone['id']}", headers=USER)
    assert find(hub, agent).status_code in (401, 403)  # its token died with the connection


def test_without_a_key_a_search_says_so_and_each_agent_has_a_limit(hub, monkeypatch):
    agent = connected(hub)
    missing = find(hub, agent)
    assert (
        missing.status_code == 409 and missing.json()["detail"]["reason_code"] == "NAVER_NOT_SET_UP"
    )
    hub.put("/search/naver/setup", json=KEY, headers=USER)
    monkeypatch.setattr(search, "SEARCH_PER_HOUR", 2)
    assert [find(hub, agent).status_code for _ in range(3)] == [200, 200, 429]


def test_the_environments_key_wins_and_cannot_be_replaced(naver):
    opts = Options(
        hub_secret=SECRET,
        naver=NaverKey(KEY["client_id"], KEY["client_secret"]),
        naver_transport=httpx.MockTransport(naver),
    )
    with TestClient(create_app(CONFIG, "sqlite://", sync_cards=False, options=opts)) as c:
        assert c.get("/search/naver/setup", headers=USER).json()["source"] == "env"
        r = c.put("/search/naver/setup", json=KEY, headers=USER)
        assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "CONFIGURED_BY_ENV"


def test_a_studio_agents_message_goes_to_the_person_who_added_it(hub):
    alice, bob = signup(hub, "alice"), signup(hub, "bob")
    agent = connected(hub, alice)
    mine = hub.post("/inbox", json={"text": "계란 최저가가 8,900원으로 내렸어요"}, headers=agent)
    assert mine.status_code == 201, mine.text
    home = hub.post("/inbox", json={"text": "거실 조명을 켰어요"}, headers=HOME).json()
    texts = lambda who: [i["text"] for i in hub.get("/inbox", headers=who).json()]  # noqa: E731
    assert texts(alice) == ["계란 최저가가 8,900원으로 내렸어요", home["text"]]
    assert texts(bob) == [home["text"]]  # not bob's agent
    assert len(texts(USER)) == 2  # config callers see everything
