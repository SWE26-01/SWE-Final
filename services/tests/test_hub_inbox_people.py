"""Where a Studio agent's messages go (agenthub/inbox.py): to the person who added it, while what
the home's own agents write is for every person of the home."""

import httpx
import pytest
from fastapi.testclient import TestClient
from support import ENV, HOME, STUDIO, USER, bearer
from test_hub_settings import SECRET, FakeRuntime, coach

from agenthub.context import Options
from agenthub.main import create_app
from homeconfig import load_config

CONFIG = load_config(env=ENV)


@pytest.fixture
def hub():
    app = create_app(
        CONFIG,
        "sqlite://",
        sync_cards=False,
        launcher_url="http://runtime:18700",
        launcher_transport=httpx.MockTransport(FakeRuntime()),
        options=Options(hub_secret=SECRET),
    )
    with TestClient(app) as c:
        c.post("/agents", json=coach(settings_schema=[]), headers=STUDIO)
        c.post("/agents/coach/share", json={"shared": True}, headers=USER)  # in every catalog
        yield c


def signup(hub: TestClient, username: str) -> dict[str, str]:
    r = hub.post("/auth/signup", json={"username": username, "name": "이름", "password": "secret1"})
    return bearer(r.json()["token"])


def test_a_studio_agents_message_goes_to_the_person_who_added_it(hub):
    alice, bob = signup(hub, "alice"), signup(hub, "bob")
    conn = hub.post("/connections", json={"agent_id": "coach"}, headers=alice).json()
    agent = bearer(conn["token"])
    mine = hub.post("/inbox", json={"text": "계란 최저가가 7,880원으로 내렸어요"}, headers=agent)
    assert mine.status_code == 201, mine.text
    home = hub.post("/inbox", json={"text": "거실 조명을 켰어요"}, headers=HOME).json()

    def texts(who: dict[str, str]) -> list[str]:
        return [i["text"] for i in hub.get("/inbox", headers=who).json()]

    assert texts(alice) == ["계란 최저가가 7,880원으로 내렸어요", home["text"]]
    assert texts(bob) == [home["text"]]  # not bob's agent
    assert len(texts(USER)) == 2  # config callers see everything
