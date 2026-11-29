"""The Hub inbox (spec/home-a2a.md 5, docs/evening-scenario.md 5.1): agents post messages and
proposals, people read them and accept or decline, and the Hub continues the agent's Task."""

import logging
from collections.abc import Iterator

import pytest
from fake_partners import FakePartners
from fastapi.testclient import TestClient
from support import DASHBOARD, HOME, USER, bearer
from test_hub_partners import connect, discover_all, hub_with, key

RUN = "evc0ffee"


@pytest.fixture
def partners() -> FakePartners:
    return FakePartners()


@pytest.fixture
def hub(partners: FakePartners) -> Iterator[TestClient]:
    with hub_with(partners) as c:
        discover_all(c)
        for agent in ("workout", "diet", "health"):
            connect(c, agent)
        yield c


def proposal(**kw) -> dict:
    return {
        "proposal_id": "p1",
        "title": "식후 걷기 20분 + 스트레칭 10분",
        "steps": ["거실 TV를 켜고 걷기 영상을 틀어요", "거실 조명을 밝게 켜요"],
        "task_id": "task-1",
        "context_id": "ctx-1",
        "expires_at": "2099-01-01T00:00:00.000Z",
        **kw,
    }


def post(hub: TestClient, agent_token: str, **body) -> dict:
    r = hub.post(
        "/inbox", json={"text": "식후 걷기를 제안해요", **body}, headers=bearer(agent_token)
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_agents_post_and_people_read_oldest_first(hub, partners):
    diet, workout = partners.tokens["diet"], partners.tokens["workout"]
    note = post(hub, diet, run=RUN, clock="19:30", request_id=f"{RUN}-1930", extra="dropped")
    assert note == {
        "id": note["id"],
        "ts": note["ts"],
        "run": RUN,
        "clock": "19:30",
        "from": "diet",
        "text": "식후 걷기를 제안해요",
        "request_id": f"{RUN}-1930",
    }  # no `proposal` key for a plain message
    offer = post(hub, workout, run=RUN, clock="19:35", proposal=proposal())
    assert offer["proposal"] == {
        "proposal_id": "p1",
        "title": "식후 걷기 20분 + 스트레칭 10분",
        "steps": ["거실 TV를 켜고 걷기 영상을 틀어요", "거실 조명을 밝게 켜요"],
        "status": "pending",
        "decided_by": None,
        "decided_at": None,
        "result": None,
    }
    assert "task_id" not in str(offer)
    post(hub, diet, text="다른 실행", run="evother")
    items = hub.get(f"/inbox?run={RUN}", headers=USER).json()
    assert [i["id"] for i in items] == [note["id"], offer["id"]]
    assert len(hub.get("/inbox", headers=DASHBOARD).json()) == 3
    assert [i["text"] for i in hub.get("/inbox?limit=1", headers=USER).json()] == ["다른 실행"]
    assert hub.get("/inbox", headers=HOME).status_code == 403  # agents do not read it


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": "가" * 401},
        {"text": "ok", "run": "EV-1"},
        {"text": "ok", "clock": "25:00"},
        {"text": "ok", "proposal": proposal(title="t" * 81)},
        {"text": "ok", "proposal": proposal(steps=["s"] * 7)},
        {"text": "ok", "proposal": proposal(steps=["s" * 81])},
        {"text": "ok", "proposal": proposal(expires_at="2099-01-01T00:00:00")},  # naive
        {"text": "ok", "proposal": {"proposal_id": "p"}},
    ],
)
def test_posts_are_checked(hub, partners, body):
    r = hub.post("/inbox", json=body, headers=bearer(partners.tokens["diet"]))
    assert r.status_code == 422


def test_texts_never_reach_the_logs(hub, partners, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "라면과 김밥, 혈당 182"
    post(hub, partners.tokens["diet"], text=secret)
    item = post(hub, partners.tokens["workout"], text=secret, run=RUN, proposal=proposal())
    partners.down = True
    hub.post(f"/inbox/{item['id']}/accept", headers=USER)
    assert secret not in caplog.text
    assert secret not in hub.get("/audit", headers=USER).text


def test_accepting_continues_the_agents_task(hub, partners):
    item = post(hub, partners.tokens["workout"], run=RUN, clock="19:35", proposal=proposal())
    r = hub.post(f"/inbox/{item['id']}/accept", headers=USER)
    assert r.status_code == 200, r.text
    decided = r.json()["proposal"]
    assert decided["status"] == "accepted" and decided["decided_by"] == "home_user"
    assert decided["result"] == {
        "accepted": True,
        "reason_code": "OK",
        "message": "TV와 조명을 준비했어요",
    }
    auth, rpc = partners.decisions[-1]
    conn = hub.get("/connections?agent_id=workout&active=true", headers=USER).json()[0]
    assert auth == f"Bearer {key(conn['id'])}"
    assert rpc["jsonrpc"] == "2.0" and rpc["method"] == "SendMessage"
    message = rpc["params"]["message"]
    assert message["role"] == "ROLE_USER" and message["messageId"]
    assert (message["taskId"], message["contextId"]) == ("task-1", "ctx-1")
    assert message["parts"] == [
        {"data": {"type": "user.decision", "proposal_id": "p1", "decision": "accept"}}
    ]
    again = hub.post(f"/inbox/{item['id']}/decline", headers=USER)
    assert again.status_code == 409 and again.json()["detail"]["reason_code"] == "ALREADY_DECIDED"
    assert len(partners.decisions) == 1


def test_a2a_version_header_is_sent(hub, partners):
    seen = []
    original = partners.handle_request

    def spy(request):
        seen.append(request.headers.get("a2a-version"))
        return original(request)

    partners.handle_request = spy
    item = post(hub, partners.tokens["health"], run=RUN, proposal=proposal())
    hub.post(f"/inbox/{item['id']}/decline", headers=USER)
    assert seen == ["1.0"]


def test_declining_and_a_partial_result(hub, partners):
    first = post(hub, partners.tokens["health"], run=RUN, proposal=proposal())
    declined = hub.post(f"/inbox/{first['id']}/decline", headers=USER).json()["proposal"]
    assert declined["status"] == "declined"
    assert declined["result"]["reason_code"] == "DECLINED"
    second = post(hub, partners.tokens["workout"], run=RUN, proposal=proposal(proposal_id="p2"))
    partners.answer = {"accepted": False, "reason_code": "PARTIAL", "message": "일부만 했어요"}
    done = hub.post(f"/inbox/{second['id']}/accept", headers=USER).json()["proposal"]
    assert done["status"] == "accepted"
    assert done["result"] == {
        "accepted": False,
        "reason_code": "PARTIAL",
        "message": "일부만 했어요",
    }


def test_an_unreachable_agent_leaves_the_proposal_pending(hub, partners):
    item = post(hub, partners.tokens["workout"], run=RUN, proposal=proposal())
    partners.down = True
    r = hub.post(f"/inbox/{item['id']}/accept", headers=USER)
    assert r.status_code == 502 and r.json()["detail"]["reason_code"] == "AGENT_UNREACHABLE"
    assert hub.get("/inbox", headers=USER).json()[-1]["proposal"]["status"] == "pending"
    partners.down = False
    assert hub.post(f"/inbox/{item['id']}/accept", headers=USER).status_code == 200


def test_expired_proposals(hub, partners):
    past = post(
        hub,
        partners.tokens["workout"],
        run=RUN,
        proposal=proposal(expires_at="2020-01-01T00:00:00Z"),
    )
    r = hub.post(f"/inbox/{past['id']}/accept", headers=USER)
    assert r.status_code == 410 and r.json()["detail"]["reason_code"] == "PROPOSAL_EXPIRED"
    assert partners.decisions == []  # the agent is not asked
    shown = hub.get("/inbox", headers=USER).json()[-1]["proposal"]
    assert shown["status"] == "expired" and shown["result"]["reason_code"] == "EXPIRED"

    # The agent says it expired (its Task was canceled).
    late = post(hub, partners.tokens["workout"], run=RUN, proposal=proposal(proposal_id="p3"))
    partners.answer = {"accepted": False, "reason_code": "EXPIRED", "message": "시간이 지났어요"}
    r = hub.post(f"/inbox/{late['id']}/accept", headers=USER)
    assert r.status_code == 410
    assert hub.get("/inbox", headers=USER).json()[-1]["proposal"]["status"] == "expired"


def test_who_may_decide(hub, partners):
    item = post(hub, partners.tokens["workout"], run=RUN, proposal=proposal())
    note = post(hub, partners.tokens["diet"])
    assert hub.post(f"/inbox/{item['id']}/accept", headers=DASHBOARD).status_code == 403
    assert hub.post(f"/inbox/{item['id']}/accept", headers=HOME).status_code == 403
    r = hub.post(f"/inbox/{note['id']}/accept", headers=USER)
    assert r.status_code == 409 and r.json()["detail"]["reason_code"] == "NOT_A_PROPOSAL"
    assert hub.post("/inbox/nope/accept", headers=USER).status_code == 404
    s = hub.post("/auth/signup", json={"username": "lg01", "name": "체험", "password": "secret1"})
    lg01 = bearer(s.json()["token"])
    assert (
        hub.post(f"/inbox/{item['id']}/accept", headers=lg01).json()["proposal"]["decided_by"]
        == "lg01"
    )


def test_a_disconnected_agent_cannot_be_reached(hub, partners):
    item = post(hub, partners.tokens["workout"], run=RUN, proposal=proposal())
    conn = hub.get("/connections?agent_id=workout&active=true", headers=USER).json()[0]
    hub.delete(f"/connections/{conn['id']}", headers=USER)
    r = hub.post(f"/inbox/{item['id']}/accept", headers=USER)
    assert r.status_code == 502 and "not connected" in r.json()["detail"]["message"]
