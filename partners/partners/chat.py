"""What the person says to a partner, understood with Korean keywords (deterministic, no LLM).

    "내 혈당 기록 보여줘", "최근 식사 기록", "이번 주 운동 기록"      -> read
    "저녁에 라면이랑 김밥 먹었어", "혈당 150 쟀어", "오늘 30분 걸었어" -> write
    anything else                                                    -> help

The replies are built here from the records themselves: they go only to the person (through the
Hub), never to another agent, the LLM or a log.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .records import KINDS, STAMP

ORDER = ("glucose", "heart_rate", "stress", "sleep", "inbody", "workouts", "meals")
KIND_WORDS = {
    "glucose": ("혈당",),
    "heart_rate": ("심박", "맥박"),
    "stress": ("스트레스",),
    "sleep": ("수면", "잠을", "잠은", "잤"),
    "inbody": ("인바디", "체중", "몸무게", "체지방", "골격근"),
    "workouts": (
        "운동", "걷기", "걸었", "산책", "뛰었", "달렸", "러닝", "조깅", "근력", "스트레칭",
        "요가", "자전거", "수영", "헬스", "스쿼트",
    ),
    "meals": ("식사", "식단", "먹었", "먹은", "마셨", "음식", "끼니", "아침", "점심", "저녁", "밥"),
}  # fmt: skip
ASK = ("보여", "알려", "조회", "목록", "어땠", "어때", "얼마나", "궁금", "볼래", "봐줘", "봐 줘")
TELL = (
    "먹었", "마셨", "쟀", "재었", "측정", "나왔", "걸었", "뛰었", "달렸", "했어", "했다",
    "했습니다", "했음", "잤", "기록해", "적어", "남겨",
)  # fmt: skip
WRITE_DEFAULT = {"health": "glucose", "diet": "meals", "workout": "workouts"}
MEAL_CLOCK = {"아침": "08:00", "점심": "12:30", "저녁": "19:00"}
WORKOUT_KINDS = (
    (("스트레칭",), "stretching"),
    (("요가",), "yoga"),
    (("수영",), "swim"),
    (("자전거",), "cycling"),
    (("뛰었", "달렸", "러닝", "조깅", "달리기"), "run"),
    (("하체", "스쿼트", "런지"), "lower_body_strength"),
    (("상체", "벤치", "팔굽혀"), "upper_body_strength"),
    (("근력", "웨이트", "헬스"), "strength"),
    (("걸었", "걷기", "산책", "걸어"), "walk"),
)
WORKOUT_NAMES = {
    "walk": "걷기", "run": "달리기", "cycling": "자전거", "swim": "수영",
    "lower_body_strength": "하체 근력", "upper_body_strength": "상체 근력", "strength": "근력",
    "stretching": "스트레칭", "yoga": "요가", "other": "운동",
}  # fmt: skip
SOURCES = {"cgm": "연속혈당계", "watch": "스마트워치", "manual": "직접 측정"}
WEEKDAYS = "월화수목금토일"
NOT_FOOD = {"그릇", "많이", "조금", "같이", "혼자", "먹고", "먹은", "그리고", "오늘", "어제"}


@dataclass
class Intent:
    action: str  # read | write | help | elsewhere
    kind: str | None = None
    records: list[dict[str, Any]] = field(default_factory=list)
    since: datetime | None = None
    since_label: str = "최근"
    limit: int = 8
    problem: str | None = None  # write: what is missing, as a reply


def understand(agent_id: str, text: str, now: datetime, foods: Iterable[str] = ()) -> Intent:
    t = " ".join(text.split())
    found = [k for k in ORDER if any(w in t for w in KIND_WORDS[k])]
    own = [k for k in found if k in KINDS[agent_id]]
    asks = any(w in t for w in ASK)
    tells = any(w in t for w in TELL) and not asks
    if found and not own and (asks or tells or "기록" in t):
        return Intent("elsewhere", kind=found[0])
    if tells:
        return _write(own[0] if own else WRITE_DEFAULT[agent_id], t, now, foods)
    if asks or "기록" in t or own:
        kind = own[0] if own else next(iter(KINDS[agent_id]))
        since, label = _since(t, now)
        limit = 12 if kind == "meals" else 8
        return Intent("read", kind, since=since, since_label=label, limit=limit)
    return Intent("help")


def _since(t: str, now: datetime) -> tuple[datetime | None, str]:
    midnight = now.replace(hour=0, minute=0)
    if "오늘" in t:
        return midnight, "오늘"
    if "어제" in t:
        return midnight - timedelta(days=1), "어제부터"
    if any(w in t for w in ("이번 주", "이번주", "일주일", "7일", "한 주")):
        return now - timedelta(days=7), "최근 7일"
    if any(w in t for w in ("이번 달", "이번달", "한 달", "한달")):
        return now - timedelta(days=30), "최근 한 달"
    return None, "최근"


def _number(pattern: str, t: str) -> float | None:
    found = re.search(pattern, t)
    return float(found.group(1)) if found else None


def _day(t: str, now: datetime) -> datetime:
    return now - timedelta(days=1) if "어제" in t or "어젯" in t else now


def _write(kind: str, t: str, now: datetime, foods: Iterable[str]) -> Intent:
    when = _day(t, now)
    stamp = when.strftime(STAMP) if when == now else when.strftime("%Y-%m-%d 21:00")
    if kind == "glucose":
        value = _number(r"혈당\D{0,12}?(\d{2,3})", t)
        record = {"time": stamp, "mg_dl": value, "source": "manual"}
        problem = "혈당 수치를 숫자로 알려 주세요. 예: '혈당 150 쟀어'"
    elif kind == "heart_rate":
        value = _number(r"(?:심박|맥박)\D{0,12}?(\d{2,3})", t)
        record = {"time": stamp, "bpm": value, "source": "manual"}
        problem = "심박수를 숫자로 알려 주세요. 예: '심박 72 쟀어'"
    elif kind == "stress":
        value = _number(r"스트레스\D{0,12}?(\d{1,3})", t)
        record = {"time": stamp, "index": value, "source": "manual"}
        problem = "스트레스 지수를 0~100 숫자로 알려 주세요. 예: '스트레스 60 나왔어'"
    elif kind == "sleep":
        value = _hours(t)
        record = {"night": (now - timedelta(days=1)).strftime("%Y-%m-%d"), "hours": value}
        problem = "몇 시간 잤는지 알려 주세요. 예: '어젯밤 6시간 잤어'"
    elif kind == "inbody":
        value = _number(r"(?:체중|몸무게)\D{0,8}?(\d{2,3}(?:\.\d+)?)", t)
        record = {"date": now.strftime("%Y-%m-%d"), "weight_kg": value}
        fat = _number(r"체지방(?:률)?\D{0,8}?(\d{1,2}(?:\.\d+)?)", t)
        muscle = _number(r"골격근(?:량)?\D{0,8}?(\d{1,3}(?:\.\d+)?)", t)
        if fat is not None:
            record["body_fat_pct"] = fat
        if muscle is not None:
            record["skeletal_muscle_kg"] = muscle
        problem = "체중을 숫자로 알려 주세요. 예: '체중 81.9kg 쟀어'"
    elif kind == "workouts":
        value = _minutes(t)
        sport = next((k for words, k in WORKOUT_KINDS if any(w in t for w in words)), "other")
        record = {"time": stamp, "kind": sport, "minutes": value}
        problem = "몇 분 했는지 알려 주세요. 예: '오늘 30분 걸었어'"
    else:
        return _meal(t, now, foods)
    if value is None:
        return Intent("write", kind, problem=problem)
    return Intent("write", kind, records=[record])


def _hours(t: str) -> float | None:
    found = re.search(r"(\d+(?:\.\d+)?)\s*시간(?:\s*(\d{1,2})\s*분)?", t)
    if found:
        return float(found.group(1)) + (int(found.group(2)) / 60 if found.group(2) else 0)
    return None


def _minutes(t: str) -> float | None:
    hours = re.search(r"(\d+(?:\.\d+)?)\s*시간", t)
    minutes = re.search(r"(\d+)\s*분", t)
    total = (float(hours.group(1)) * 60 if hours else 0) + (int(minutes.group(1)) if minutes else 0)
    if "한 시간" in t or "한시간" in t:
        total += 60
    if "반 시간" in t:
        total += 30
    return total or None


def _meal(t: str, now: datetime, foods: Iterable[str]) -> Intent:
    meal = next((m for m in ("아침", "점심", "저녁", "간식", "야식") if m in t), None)
    day = _day(t, now)
    when = day
    if meal in MEAL_CLOCK:
        hour, minute = map(int, MEAL_CLOCK[meal].split(":"))
        when = day.replace(hour=hour, minute=minute)
        if when > now:
            when = now
    body = re.split(r"먹었|마셨", t)[0]
    body = re.sub(r"(오늘|어제|방금|아까|지금|내가|제가|저는|나는)\s*", " ", body)
    body = re.sub(r"(아침|점심|저녁|간식|야식)(에|으로|은|는|엔|에는)?", " ", body)
    names: list[tuple[int, str]] = []  # (position in the text, food), to keep the said order
    for name in sorted(foods, key=len, reverse=True):  # known foods first: 사과 is not 사 + 과
        if name in body:
            names.append((t.find(name), name))
            body = body.replace(name, " " * len(name))
    for piece in re.split(r"이랑|하고|그리고|및|,|와\s|과\s|랑\s|\s", body):
        piece = re.sub(r"(을|를|도|만|이랑|랑)$", "", piece.strip(" .,!~?"))
        adverb = piece.endswith(("게", "히"))  # 맛있게, 간단히
        if len(piece) >= 2 and piece not in NOT_FOOD and not adverb:
            names.append((t.find(piece), piece))
    if not names:
        return Intent(
            "write",
            "meals",
            problem="무엇을 먹었는지 알려 주세요. 예: '저녁에 라면이랑 김밥 먹었어'",
        )
    meal_name = {"야식": "간식"}.get(meal or "", meal)
    records = [
        {
            "time": when.strftime(STAMP),
            "food": name[:40],
            **({"meal": meal_name} if meal_name else {}),
        }
        for _, name in sorted(names)
    ]
    return Intent("write", "meals", records=records)


# --- replies -----------------------------------------------------------------------------------


def _num(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _stamp(value: str) -> str:
    when = datetime.strptime(value, STAMP)
    return f"{when.month}/{when.day}({WEEKDAYS[when.weekday()]}) {when:%H:%M}"


def _date(value: str) -> str:
    when = datetime.strptime(value, "%Y-%m-%d")
    return f"{when.month}/{when.day}({WEEKDAYS[when.weekday()]})"


def line(kind: str, r: dict[str, Any]) -> str:
    if kind == "glucose":
        return (
            f"{_stamp(r['time'])} 혈당 {r['mg_dl']} mg/dL ({SOURCES.get(r['source'], r['source'])})"
        )
    if kind == "heart_rate":
        return f"{_stamp(r['time'])} 심박 {r['bpm']} bpm"
    if kind == "stress":
        return f"{_stamp(r['time'])} 스트레스 지수 {r['index']}"
    if kind == "sleep":
        span = f" {r['bed']}~{r['wake']}" if r.get("bed") and r.get("wake") else ""
        return f"{_date(r['night'])} 밤{span} {_num(r['hours'])}시간"
    if kind == "workouts":
        note = f" ({r['note']})" if r.get("note") else ""
        return (
            f"{_stamp(r['time'])} {WORKOUT_NAMES.get(r['kind'], r['kind'])} {r['minutes']}분{note}"
        )
    if kind == "inbody":
        parts = [f"체중 {_num(r['weight_kg'])}kg"]
        if r.get("skeletal_muscle_kg") is not None:
            parts.append(f"골격근 {_num(r['skeletal_muscle_kg'])}kg")
        if r.get("body_fat_pct") is not None:
            parts.append(f"체지방 {_num(r['body_fat_pct'])}%")
        return f"{_date(r['date'])} 인바디 " + " · ".join(parts)
    return _meal_line(r["time"], [r])


def _meal_line(time: str, rows: list[dict[str, Any]]) -> str:
    foods = ", ".join(r["food"] for r in rows)
    text = f"{_stamp(time)} {rows[0].get('meal') or ''} {foods}".replace("  ", " ")
    if all(r.get("carb_g") is not None for r in rows):
        total = {
            m: sum(float(r.get(m) or 0) for r in rows) for m in ("carb_g", "protein_g", "fat_g")
        }
        text += (
            f" (탄수화물 {_num(total['carb_g'])}g · 단백질 {_num(total['protein_g'])}g"
            f" · 지방 {_num(total['fat_g'])}g)"
        )
    return text


def show(kind: str, rows: list[dict[str, Any]], since_label: str, label: str) -> str:
    """A short list of records, newest first (rows come newest first)."""
    if not rows:
        return f"{since_label} {label} 기록이 없어요."
    if kind == "meals":  # one line per meal: the items eaten at the same time
        meals: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            meals.setdefault(r["time"], []).append(r)
        lines = [_meal_line(time, list(reversed(items))) for time, items in meals.items()]
    else:
        lines = [line(kind, r) for r in rows]
    return "\n".join([f"{since_label} {label} 기록이에요.", *(f"• {x}" for x in lines)])


def saved(kind: str, rows: list[dict[str, Any]]) -> str:
    text = "기록했어요: " + (
        _meal_line(rows[0]["time"], rows) if kind == "meals" else line(kind, rows[0])
    )
    if kind == "meals" and any(r.get("carb_g") is None for r in rows):
        text += "\n영양 정보를 모르는 음식은 이름만 적어 두었어요."
    return text
