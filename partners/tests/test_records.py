"""The person's own records (spec §3 records.*): only the Hub, with this agent's hub_key, reads or
adds them, as DataParts or as Korean chat; other agents get FIELD_NOT_ALLOWED; a reset forgets
what was written; the seed files in data/ never change."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from partners import chat
from partners.config import DATA_DIR
from partners.records import KINDS, RecordBook, RecordError

from .support import send_params, start_stack, task_result

RUN = "evrec001"
NOW = datetime(2026, 11, 30, 21, 0)


def reply_of(body: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """(reply text, result DataPart) of a chat answer."""
    parts = body["result"]["task"]["artifacts"][0]["parts"]
    return parts[0]["text"], parts[1]["data"]


def test_book_reads_newest_first_and_checks_writes(tmp_path: Path) -> None:
    book = RecordBook("health", DATA_DIR, tmp_path / "health")
    rows = book.read("glucose", limit=3, until=NOW)
    assert len(rows) == 3 and rows[0]["time"] > rows[1]["time"] > rows[2]["time"]
    saved = book.write("glucose", {"mg_dl": 150}, NOW)
    assert saved == {"time": "2026-11-30 21:00", "mg_dl": 150, "source": "manual"}
    assert book.read("glucose", limit=1, until=NOW)[0] == saved
    assert (
        (tmp_path / "health" / "glucose.csv")
        .read_text(encoding="utf-8")
        .endswith("2026-11-30 21:00,150,manual\n")
    )
    for bad in ({"mg_dl": 5000}, {"mg_dl": True}, {"mg_dl": "high"}, {"secret": 1}, "x", {}):
        try:
            book.write("glucose", bad, NOW)
        except RecordError as e:
            assert "5000" not in str(e)  # errors name fields, never values
        else:
            raise AssertionError(bad)
    book.reset()
    assert book.read("glucose", limit=1, until=NOW)[0] != saved  # back to the seed files
    seed = (DATA_DIR / "health" / "glucose.csv").read_text(encoding="utf-8")
    assert "2026-11-30 21:00,150" not in seed


def test_meal_gets_nutrients_from_the_food_table(tmp_path: Path) -> None:
    book = RecordBook("diet", DATA_DIR, tmp_path / "diet")
    row = book.write("meals", {"food": "라면", "time": "2026-11-30 19:00"}, NOW)
    assert row["meal"] == "저녁" and row["carb_g"] == 79 and row["protein_g"] == 11


def test_chat_understands_korean() -> None:
    foods = ["라면", "김밥", "비빔밥"]
    read = chat.understand("health", "내 혈당 기록 보여줘", NOW)
    assert (read.action, read.kind) == ("read", "glucose")
    week = chat.understand("workout", "이번 주 운동 기록", NOW)
    assert (week.action, week.kind, week.since_label) == ("read", "workouts", "최근 7일")
    meal = chat.understand("diet", "저녁에 라면이랑 김밥 먹었어", NOW, foods)
    assert meal.action == "write" and [r["food"] for r in meal.records] == ["라면", "김밥"]
    glucose = chat.understand("health", "혈당 150 쟀어", NOW)
    assert glucose.records[0]["mg_dl"] == 150
    walk = chat.understand("workout", "오늘 30분 걸었어", NOW)
    assert walk.records[0] | {"time": None} == {"time": None, "kind": "walk", "minutes": 30}
    sleep = chat.understand("health", "어젯밤 6시간 잤어", NOW)
    assert sleep.records[0]["hours"] == 6
    missing = chat.understand("health", "혈당 쟀어", NOW)
    assert missing.problem and not missing.records
    assert chat.understand("diet", "내 혈당 기록 보여줘", NOW).action == "elsewhere"
    assert chat.understand("diet", "안녕하세요", NOW).action == "help"
    assert set(chat.KINDS) == set(KINDS)


async def test_only_the_person_reads_and_writes_records() -> None:
    stack = await start_stack()
    try:
        await stack.reset(RUN)
        hub_key = stack.cloud.connections["health"].hub_key
        read = {"type": "records.read", "kind": "glucose", "limit": 2}
        _, answer = task_result(await stack.a2a("health", hub_key, send_params(read)))
        assert answer and answer["accepted"] and len(answer["records"]) == 2

        # Another agent, with its own valid token: never the raw records.
        _, denied = task_result(
            await stack.a2a("health", stack.token("workout"), send_params(read))
        )
        assert denied and denied["reason_code"] == "FIELD_NOT_ALLOWED" and "records" not in denied

        write = {"type": "records.write", "kind": "glucose", "record": {"mg_dl": 150}}
        _, saved = task_result(await stack.a2a("health", hub_key, send_params(write)))
        assert saved and saved["accepted"] and saved["record"]["mg_dl"] == 150
        bad = {"type": "records.write", "kind": "glucose", "record": {"mg_dl": -1}}
        _, refused = task_result(await stack.a2a("health", hub_key, send_params(bad)))
        assert refused and refused["reason_code"] == "BAD_REQUEST"

        text, data = reply_of(await stack.chat("health", "내 혈당 기록 보여줘"))
        assert data and data["kind"] == "glucose" and "150 mg/dL" in text

        text, data = reply_of(await stack.chat("diet", "저녁에 라면이랑 김밥 먹었어"))
        assert data and data["accepted"] and text.startswith("기록했어요") and "라면" in text
        text, _ = reply_of(await stack.chat("diet", "혈당 기록 보여줘"))
        assert "건강" in text  # kept by the health agent

        await stack.reset(RUN)  # a new run forgets what was written
        _, answer = task_result(await stack.a2a("health", hub_key, send_params(read)))
        assert answer and all(
            r["mg_dl"] != 150 or r["source"] != "manual" for r in answer["records"]
        )
    finally:
        await stack.close()


async def test_card_offers_records_skills() -> None:
    stack = await start_stack()
    try:
        res = await stack.http.get(f"{stack.urls['diet']}/.well-known/agent-card.json")
        skills = {s["id"]: s for s in res.json()["skills"]}
        assert {"diet.records.read", "diet.records.write"} <= set(skills)
        assert "records:write" in skills["diet.records.write"]["tags"]
        assert "text/plain" in skills["diet.records.read"]["inputModes"]
    finally:
        await stack.close()
