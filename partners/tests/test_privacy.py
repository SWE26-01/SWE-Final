"""No raw record ever leaves an agent: a whole evening, with the LLM path on (stubbed), while every
HTTP body (requests and answers, between all parties and to the LLM) and every log line is kept
and searched for the person's records in data/<agent>/. (Only the person, through the Hub with
the hub_key, may see them: tests/test_records.py.)"""

from __future__ import annotations

import csv
import json
import logging
import re
from typing import Any

import httpx
import pytest

from partners.config import DATA_DIR

from .support import start_stack, task_result

RUN = "evfeed01"


def rows(path: str) -> list[dict[str, str]]:
    with open(DATA_DIR / path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def raw_records() -> tuple[list[str], list[str]]:
    """(words, numbers) that only the person's record files know."""
    plan = json.loads((DATA_DIR / "diet" / "plan.json").read_text(encoding="utf-8"))
    items = rows("diet/meals.csv") + plan["breakfast"]["items"]
    words = [str(i["food"]).split()[0] for i in items]
    words += [r["note"].split()[0] for r in rows("workout/workouts.csv") if r["note"]]
    numbers = {
        str(i[k]) for i in items for k in ("carb_g", "protein_g", "fat_g") if float(i[k]) >= 50
    }
    for path, column in (
        ("health/glucose.csv", "mg_dl"),
        ("health/heart_rate.csv", "bpm"),
        ("health/stress.csv", "index"),
        ("health/sleep.csv", "hours"),
    ):
        numbers |= {r[column] for r in rows(path)}
    inbody = json.loads((DATA_DIR / "workout" / "inbody.json").read_text(encoding="utf-8"))
    numbers |= {str(v) for m in inbody for k, v in m.items() if k != "date"}
    return words, sorted(numbers)


def found(number: str, text: str) -> bool:
    """`number` as a value of its own (not a piece of a uuid, time, date or longer number)."""
    return (
        re.search(rf"(?<![0-9A-Za-z.:+_-]){re.escape(number)}(?![0-9A-Za-z.:_-])", text) is not None
    )


def readable(content: bytes) -> str:
    text = content.decode("utf-8", "replace")
    try:
        return json.dumps(json.loads(text), ensure_ascii=False)
    except ValueError:
        return text


@pytest.fixture
def wiretap(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """(request | answer, url, body) of every HTTP exchange in this process."""
    seen: list[tuple[str, str, str]] = []
    send = httpx.AsyncClient.send

    async def tapped(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> httpx.Response:
        seen.append(("request", str(request.url), readable(request.content)))
        response = await send(self, request, **kw)
        seen.append(("answer", str(request.url), readable(await response.aread())))
        return response

    monkeypatch.setattr(httpx.AsyncClient, "send", tapped)
    return seen


async def echo_reference(request: httpx.Request) -> httpx.Response:
    """A stand-in Haiku that returns the reference sentence it was given."""
    prompt = json.loads(request.content)["messages"][1]["content"]
    reference = prompt.split("참고 문장: ", 1)[1]
    return httpx.Response(200, json={"choices": [{"message": {"content": reference}}]})


async def test_no_raw_record_leaves_an_agent(
    wiretap: list[tuple[str, str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    stack = await start_stack(llm=echo_reference)
    partners = tuple(stack.urls[a] for a in ("workout", "diet", "health"))
    try:
        await stack.reset(RUN)
        for scene in ("meal", "plan"):
            await stack.scene(RUN, scene)
        state, _ = task_result(await stack.decide(stack.cloud.proposals("workout")[0], "accept"))
        assert state == "TASK_STATE_COMPLETED"
        for scene in ("pace", "stretch", "relax"):
            await stack.scene(RUN, scene)
        await stack.decide(stack.cloud.proposals("health")[0], "accept")
        for scene in ("bedtime", "morning"):
            await stack.scene(RUN, scene)
        await stack.settle()
        inbox = [item["text"] for item in stack.cloud.inbox]
        llm_calls = sum(p.llm.calls for p in stack.partners.values())
    finally:
        await stack.close()

    # meal, plan, pace, relax, bedtime and two in the morning; plus the two results (the LLM ran)
    assert len(inbox) == 7 and llm_calls == 9
    # httpcore's own DEBUG traces (headers only) are not ours and never run at INFO.
    logs = [r.getMessage() for r in caplog.records if not r.name.startswith("httpcore")]
    # Everything an agent sends, and everything an agent answers (the fakes' answers are not ours).
    sent = [body for kind, url, body in wiretap if kind == "request" or url.startswith(partners)]
    corpus = sent + logs
    assert any("context.update" in body for body in sent)  # the tap saw the A2A traffic
    assert any("llm.test" in url for _, url, _ in wiretap)  # ... and the LLM requests

    words, numbers = raw_records()
    for text in corpus:
        for word in words:
            assert word not in text, word
        for number in numbers:
            assert not found(number, text), (number, text[:300])
    for raw_key in ("carb_g", "mg_dl", '"bpm"', "weight_kg"):
        assert all(raw_key not in text for text in corpus)
    # Chat texts reach the Hub inbox, never a log line.
    for record in caplog.records:
        line = record.getMessage()
        assert not [text for text in inbox if text in line], (record.name, line[:200])
