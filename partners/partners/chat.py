"""What the person says to a partner, understood with Korean keywords (deterministic, no LLM).

    "내 혈당 기록 보여줘", "최근 식사 기록", "이번 주 운동 기록"      -> read
    "저녁에 라면이랑 김밥 먹었어", "혈당 150 쟀어", "오늘 30분 걸었어" -> write
    "뭘 먹으면 될까", "오늘 운동 뭐 할까", "요즘 혈당 어때"           -> recommend (advice)
    anything else                                                    -> help

A greeting around the words ("안녕 나 밥먹으려고 하는데 뭘 먹으면 될까") does not matter. The
replies are built here from the records themselves and the conclusion labels the agent holds:
they go only to the person (through the Hub), never to another agent, the LLM or a log.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .feed import Session, clock_of, day_of
from .messages import DISCLAIMER
from .records import KINDS, STAMP, meal_of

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
    "meals": (
        "식사", "식단", "먹었", "먹은", "마셨", "음식", "끼니", "아침", "점심", "저녁", "밥",
        "메뉴",
    ),
}  # fmt: skip
ASK = (
    "보여", "알려", "조회", "목록", "어땠", "어때", "얼마나", "궁금", "볼래", "봐줘", "봐 줘",
    "뭐 먹었", "뭘 먹었",
)  # fmt: skip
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
# Asking for advice (recommend): per agent. Never when the person asks to see records.
ADVICE = {
    "diet": (
        "추천", "메뉴", "먹을까", "먹으면", "먹을지", "먹지", "먹어야", "먹는 게 좋", "먹는게 좋",
    ),
    "workout": (
        "추천", "뭐 할까", "뭘 할까", "뭐할까", "뭘할까", "뭐 하지", "뭐하지", "어떤 운동",
        "무슨 운동", "할까", "하면 좋", "하면 될까", "해도 될까", "해도 돼",
    ),
    "health": ("어때", "어떤지", "괜찮", "상태", "요약", "추천", "조언"),
}  # fmt: skip
ADVICE_UNLESS_EATEN = ("뭘 먹", "뭐 먹", "뭐먹", "뭘먹")  # diet, unless it asks what was eaten
SHOW = ("보여", "목록", "조회", "기록")
# A question word makes "먹었어" a question about the records, not something to write down.
QUESTION_WORDS = ("뭐", "뭘", "무엇", "무슨", "어떤", "언제", "몇", "얼마")
# diet: "떡볶이 먹어도 될까?" asks whether that food is a good idea now (matched without spaces).
CHECK = ("먹어도", "먹으면안", "먹으면 안", "먹을만", "먹어볼까", "먹어 볼까")
# Particles cut from the word before 먹어도. Not 이/가: many foods end in 이 (떡볶이, 오이).
PARTICLES = re.compile(r"(을|를|은|는|도|만|좀)$")
# Foods outside the table that are heavy in carbohydrate, fat or salt, by a word in their name.
HEAVY_WORDS = (
    "떡볶이", "라면", "짜장", "짬뽕", "피자", "파스타", "김밥", "빵", "케이크", "과자", "탕수육",
    "우동", "국수", "떡", "햄버거", "치킨", "튀김", "돈가스", "족발", "보쌈", "삼겹살", "마라",
    "라볶이", "볶음밥", "도넛", "아이스크림",
)  # fmt: skip
SOURCES = {"cgm": "연속혈당계", "watch": "스마트워치", "manual": "직접 측정"}
WEEKDAYS = "월화수목금토일"
NOT_FOOD = {"그릇", "많이", "조금", "같이", "혼자", "먹고", "먹은", "그리고", "오늘", "어제"}


@dataclass
class Intent:
    action: str  # read | write | recommend | check | help | elsewhere
    kind: str | None = None  # recommend: the record kind it is about, if one is named
    records: list[dict[str, Any]] = field(default_factory=list)
    since: datetime | None = None
    since_label: str = "최근"
    limit: int = 8
    problem: str | None = None  # write: what is missing, as a reply
    foods: list[str] = field(default_factory=list)  # check: the food(s) the person asks about
    advice: bool = False  # elsewhere: advice was asked for, not records


def wants_advice(agent_id: str, t: str) -> bool:
    """The person asks this agent for advice (what to eat, which workout, how the body is)."""
    if any(w in t for w in SHOW):
        return False
    if any(w in t for w in ADVICE[agent_id]):
        return True
    return agent_id == "diet" and "먹었" not in t and any(w in t for w in ADVICE_UNLESS_EATEN)


def understand(agent_id: str, text: str, now: datetime, foods: Iterable[str] = ()) -> Intent:
    t = " ".join(text.split())
    bare = t.replace(" ", "")  # "뭐먹었어" and "뭐 먹었어" alike
    found = [k for k in ORDER if any(w in t for w in KIND_WORDS[k])]
    own = [k for k in found if k in KINDS[agent_id]]
    question = any(q in bare for q in QUESTION_WORDS)
    asks = question or any(w.replace(" ", "") in bare for w in ASK)
    if agent_id == "diet" and any(w.replace(" ", "") in bare for w in CHECK):
        return Intent("check", "meals", foods=check_foods(t, foods))
    tells = any(w in t for w in TELL) and not asks
    advice = any(wants_advice(a, t) for a in ADVICE)
    if found and not own and (asks or tells or advice or "기록" in t):
        return Intent("elsewhere", kind=found[0], advice=advice and not tells)
    if wants_advice(agent_id, t):
        return Intent("recommend", kind=own[0] if own else None)
    if tells:
        return _write(own[0] if own else WRITE_DEFAULT[agent_id], t, now, foods)
    if asks or "기록" in t or own:
        kind = own[0] if own else next(iter(KINDS[agent_id]))
        since, label = _since(t, now)
        limit = 12 if kind == "meals" else 8
        return Intent("read", kind, since=since, since_label=label, limit=limit)
    return Intent("help")


def check_foods(t: str, foods: Iterable[str]) -> list[str]:
    """The food asked about in "엽기떡볶이 먹어도 될까": the words just before 먹어도, else a
    food of the table named anywhere."""
    head = re.split(r"먹어|먹으면|먹을", t)[0]
    words = [PARTICLES.sub("", w.strip(" ?.,!~")) for w in head.split()]
    words = [
        w for w in words if len(w) >= 2 and w not in NOT_FOOD and not w.startswith(("배고", "안녕"))
    ]
    if words:
        return [words[-1][:40]]
    known = [n for n in sorted(foods, key=len, reverse=True) if n in t]
    return known[:1]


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


# --- advice (recommend): only for the person, from its own records and labels ------------------

KCAL = {"carb_g": 4, "protein_g": 4, "fat_g": 9}
CARB_HEAVY_FROM = 0.60  # as rules.CARB_HEAVY_FROM: share of the day's energy from carbohydrate
NEXT_MEAL = {"아침": "점심", "점심": "저녁", "저녁": "내일 아침"}
TRENDS = {"rising_fast": "빠르게 오르는 중", "stable": "안정적", "falling": "내려가는 중"}
STRESS = {"normal": "보통", "high": "높은 편"}
BODY = {
    "ok": "지금 몸 상태는 괜찮아요.",
    "caution": "지금은 무리하지 않는 게 좋아요.",
    "rest": "오늘은 푹 쉬는 게 좋아요.",
}


# What a peer's conclusion is called in the trace and the reply (labels only, never a value).
FIELD_NAMES = {
    "glucose_trend": "혈당 추세",
    "body_state": "몸 상태",
    "minutes_since_meal": "식사 후 지난 시간",
    "heart_rate_zone": "심박 구간",
    "meal_balance": "식사 균형",
    "session_state": "운동 진행",
    "stress": "스트레스",
}
LABEL_NAMES = {
    "glucose_trend": TRENDS,
    "body_state": {"ok": "괜찮음", "caution": "무리하지 않기", "rest": "쉬기"},
    "heart_rate_zone": {
        "below": "목표보다 낮음",
        "in_target": "목표 범위",
        "above_target": "목표보다 높음",
    },
    "meal_balance": {
        "carb_heavy": "탄수화물 위주",
        "balanced": "균형",
        "protein_rich": "단백질 위주",
    },
    "session_state": {
        "idle": "쉬는 중",
        "walking": "걷는 중",
        "stretching": "스트레칭 중",
        "done": "마침",
    },
    "stress": STRESS,
}


def _final(word: str) -> bool:
    """The last syllable has a final consonant (받침): picks 을/를, 과/와, 은/는."""
    last = word[-1]
    return "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 != 0


def heard(field: str, value: Any) -> str:
    """The trace label of a peer's answer: the conclusion's name and its label; for a value
    without a label (a number), only that it came (a trace never holds a value)."""
    said = LABEL_NAMES.get(field, {}).get(value) if isinstance(value, str) else None
    return f"{FIELD_NAMES[field]}: {said}" if said else f"{FIELD_NAMES[field]} 알려 줌"


def process(consulted: list[tuple[str, str, str]], own: str) -> str:
    """The reply's last sentence: how the advice came about. `consulted`: (peer's name,
    field, asked | stored | none) of each conclusion it needed; `own` names its own records."""
    if not consulted:
        return f"다른 에이전트에게 묻지 않고 {own}만으로 정리했어요."

    def what(field: str) -> str:
        name = FIELD_NAMES[field]
        return f"{name}{'을' if _final(name) else '를'}"

    asked = [f"{peer}에게 {what(f)}" for peer, f, how in consulted if how == "asked"]
    if len(asked) == len(consulted):
        joined = "과" if _final(own) else "와"
        return f"{', '.join(asked)} A2A로 물어보고 {own}{joined} 함께 정리한 추천이에요."
    said = [f"{', '.join(asked)} A2A로 물어봤어요."] if asked else []
    for peer, name, how in consulted:
        if how == "stored":
            said.append(f"{peer}가 지금은 답하지 않아 앞서 받은 {what(name)} 썼어요.")
        elif how == "none":
            said.append(f"{peer}에게 {what(name)} 물었지만 답을 받지 못했어요.")
    return " ".join([*said, f"{own}{'을' if _final(own) else '를'} 중심으로 정리한 추천이에요."])


def _kcal(m: dict[str, Any]) -> float:
    return sum(float(m.get(k) or 0) * f for k, f in KCAL.items())


def _share(m: dict[str, Any], key: str) -> float:
    total = _kcal(m)
    return float(m.get(key) or 0) * KCAL[key] / total if total else 0.0


def _with(a: str, b: str) -> str:
    """'두부' + '브로콜리' -> '두부와 브로콜리' (와/과 after the last syllable)."""
    return f"{a}{'과' if _final(a) else '와'} {b}"


def _overlap(a: str, b: str) -> bool:
    """Two foods that are much the same (닭가슴살 and 닭가슴살 샐러드, two salads)."""
    return any(w in b for w in a.split() if len(w) >= 2) or any(
        w in a for w in b.split() if len(w) >= 2
    )


def _pairs(mains: list[str], sides: list[str], count: int = 3) -> list[str]:
    """Up to `count` lines 'main와 side', no food twice and no two of the same kind."""
    lines: list[str] = []
    used: list[str] = []
    for main in mains:
        if len(lines) == count:
            break
        if any(_overlap(main, u) for u in used):
            continue
        side = next((s for s in sides if s not in used and not _overlap(main, s)), None)
        used += [main] + ([side] if side else [])
        lines.append(_with(main, side) if side else main)
    return lines


def verdict(
    names: list[str],
    foods: dict[str, dict[str, Any]],
    eaten_today: list[dict[str, Any]],
    now: datetime,
    glucose_trend: str | None,
) -> str:
    """Whether the food the person asks about suits now: its carbohydrate (the food table, or a
    word in its name), today's meals so far, the health agent's glucose_trend and the hour.
    Rules only; the person's own records stay in this reply."""
    name = names[0] if names else "그 음식"
    eun = "은" if _final(name) else "는"
    known_name = next((n for n in sorted(foods, key=len, reverse=True) if n in name), None)
    known = foods.get(known_name) if known_name else None
    if known is not None:
        heavy = _share(known, "carb_g") >= 0.6 or _kcal(known) >= 500
        carb_g = _num(known.get("carb_g"))
        about = f"{name}{eun} 1인분에 탄수화물이 {carb_g}g쯤이에요."
    else:
        heavy = any(w in name for w in HEAVY_WORDS)
        about = (
            f"{name}{eun} 탄수화물이나 기름이 많은 편이에요."
            if heavy
            else f"{name}{eun} 음식표에 없어서 자세한 성분은 몰라요."
        )
    day = {k: sum(float(m.get(k) or 0) for m in eaten_today) for k in KCAL}
    reasons = []
    if eaten_today and _share(day, "carb_g") >= CARB_HEAVY_FROM:
        reasons.append(
            f"오늘 식사의 탄수화물 비율이 벌써 {round(_share(day, 'carb_g') * 100)}%예요"
        )
    if glucose_trend == "rising_fast":
        reasons.append("건강 에이전트가 혈당이 빠르게 오르는 중이라고 해요")
    if now.hour >= 21 or now.hour < 5:
        reasons.append("밤 늦은 시간이에요")
    lighter: list[str] = []
    for n, m in foods.items():
        light = _share(m, "protein_g") >= 0.30 and _share(m, "carb_g") <= 0.35 and _kcal(m) <= 300
        if light and len(lighter) < 2 and not any(_overlap(n, x) for x in lighter):
            lighter.append(n)
    if heavy and reasons:
        lines = [
            f"오늘은 {name}보다 가벼운 메뉴를 권해요. {about} " + ", ".join(reasons) + ".",
            "꼭 드시고 싶다면 반 인분만 드시고 채소를 곁들인 뒤 20분쯤 걸어 보세요.",
        ]
        if len(lighter) >= 2:
            lines.append(f"대신 {_with(lighter[0], lighter[1])} 어떠세요?")
    elif heavy:
        lines = [f"{name} 드셔도 괜찮아요. {about}", "양을 조금 줄이고 채소를 곁들이면 더 좋아요."]
    else:
        lines = [f"{name} 드셔도 좋아요. {about}"]
        if reasons:
            lines.append(", ".join(reasons) + ". 양은 평소만큼만 드세요.")
    return "\n".join(lines)


def menu(
    foods: dict[str, dict[str, Any]],
    eaten_today: list[dict[str, Any]],
    now: datetime,
    glucose_trend: str | None,
) -> str:
    """2-3 meals from the food table for the next meal. Protein and vegetables when today's
    meals were heavy in carbohydrate or the health agent says glucose is rising fast, else a
    balanced meal; something light late at night; the next meal when this one was eaten."""
    slot = meal_of(now)
    target, said = slot, []
    if slot in NEXT_MEAL and slot in {m.get("meal") for m in eaten_today}:
        target = NEXT_MEAL[slot]
        said.append(f"{slot}은 이미 드셨으니 {target} 메뉴를 골라 봤어요.")
    day = {k: sum(float(m.get(k) or 0) for m in eaten_today) for k in KCAL}
    carb = _share(day, "carb_g")
    if not eaten_today:
        said.append("오늘 기록된 식사가 아직 없어요.")
    elif carb >= CARB_HEAVY_FROM:
        said.append(f"오늘 식사의 탄수화물 비율이 {round(carb * 100)}%로 높았어요.")
    elif _share(day, "protein_g") >= 0.30:
        said.append("오늘은 단백질을 잘 챙겨 드셨어요.")
    else:
        said.append("오늘 식사는 균형이 괜찮아요.")
    rising = glucose_trend == "rising_fast"
    if rising:
        said.append("건강 에이전트가 혈당이 빠르게 오르고 있다고 알려 왔어요.")

    # The food table by kind (per serving): protein mains, light vegetables, grains and fruit.
    skip = set() if target.startswith("내일") else {m.get("food") for m in eaten_today}
    table = {name: m for name, m in foods.items() if name not in skip}
    protein = [
        n
        for n, m in table.items()
        if _share(m, "protein_g") >= 0.30
        and _share(m, "carb_g") <= 0.35
        and float(m.get("protein_g") or 0) >= 6
        and float(m.get("fat_g") or 0) <= 15
    ]
    vegetables = [n for n, m in table.items() if n not in protein and _kcal(m) <= 80]
    grains = [
        n
        for n, m in table.items()
        if n not in protein and n not in vegetables and _share(m, "carb_g") >= 0.6
        if _kcal(m) <= 300
    ]
    protein.sort(key=lambda n: -_share(table[n], "protein_g"))
    vegetables.sort(key=lambda n: _kcal(table[n]))
    grains.sort(key=lambda n: float(table[n].get("carb_g") or 0))
    meal = target in ("점심", "저녁")
    mains = [n for n in protein if (_kcal(table[n]) >= 130) == meal]

    tip = None
    if target == "간식":
        late = now.hour >= 21 or now.hour < 5
        said.append("늦은 시간이라 가볍게 드시는 게 좋아요." if late else "간식은 가볍게 드세요.")
        small = sorted(protein, key=lambda n: _kcal(table[n]))
        lines = [*vegetables[:1], *small][:3]
    elif rising or carb >= CARB_HEAVY_FROM:
        said.append(f"{target}은 단백질과 채소 위주로 드셔 보세요.")
        if meal:
            sides = list(reversed(vegetables))
            half = next((g for g in grains if "반" in g), None)
            tip = f"밥은 {half} 정도로 줄여 보세요." if half else None
        else:  # breakfast: a little fruit or bread, then vegetables
            sides = [v for v in vegetables if _kcal(table[v]) <= 30]
            sides += [g for g in grains if float(table[g].get("carb_g") or 0) <= 20]
            sides += [v for v in vegetables if v not in sides]
        lines = _pairs(mains, sides)
    else:
        said.append(f"{target}으로 이런 메뉴는 어때요?")
        if meal:
            staple = next((g for g in grains if _kcal(table[g]) >= 200), None)
            lines = _pairs(mains, list(reversed(vegetables)))
            lines = [f"{line}, {staple}" if staple else line for line in lines]
        else:
            lines = _pairs(mains, [g for g in grains if _kcal(table[g]) <= 160])
    if not lines:
        return " ".join(said) + " 지금 추천할 만한 음식을 찾지 못했어요."
    text = " ".join(said) + "\n" + "\n".join(f"• {x}" for x in lines)
    return text + (f"\n{tip}" if tip else "")


def _when(t: int, now: int) -> str:
    days = day_of(t) - day_of(now)
    prefix = "" if days <= 0 else "내일 " if days == 1 else f"{days}일 뒤 "
    return f"{prefix}{clock_of(t)}"


def workout_advice(
    plan_today: str,
    session_state: str,
    body_state: str | None,
    today: Session,
    next_slot: Session,
    now: int,
    walk_min: int,
    stretch_min: int,
    minutes_since_meal: Any = None,
) -> str:
    """What to do now: the session in progress first, then the health agent's body state (a
    body warning outranks the plan), then today's plan. `minutes_since_meal` is the diet
    agent's conclusion (a small integer), if it answered."""
    plan = f"{WORKOUT_NAMES.get(today.kind, '운동')} {today.minutes}분"
    meal = ""
    if isinstance(minutes_since_meal, int | float) and not isinstance(minutes_since_meal, bool):
        meal = f"식사하고 {int(minutes_since_meal)}분이 지났어요. "
    later = f"{WORKOUT_NAMES.get(next_slot.kind, '운동')} {next_slot.minutes}분"
    if session_state == "walking":
        return f"지금 식후 걷기 중이에요. 끝나면 스트레칭 {stretch_min}분으로 마무리해요."
    if session_state == "stretching":
        return "지금 스트레칭 중이에요. 천천히 마무리하고 물 한 잔 드세요."
    when = _when(next_slot.t, now)
    if session_state == "done":
        return f"오늘 운동은 끝났어요. 푹 쉬고, 다음 운동은 {when} {later}이에요."
    if body_state == "rest":
        return (
            "건강 에이전트가 오늘은 쉬는 게 좋겠대요. "
            f"가벼운 스트레칭 {stretch_min}분 정도만 하고, {later}은 {when}에 해요."
        )
    if body_state == "caution" or plan_today == "walk20_stretch10":
        return (
            f"{meal}건강 에이전트가 지금은 무리하지 않는 게 좋겠대요. "
            f"식후 걷기 {walk_min}분과 스트레칭 {stretch_min}분을 추천해요. "
            f"{later}은 {when}에 하면 좋아요."
        )
    if body_state == "ok":
        start = f" {clock_of(today.t)}에 시작하면 돼요." if now < today.t else ""
        return f"{meal}몸 상태가 괜찮대요. 오늘 계획대로 {plan}을 해요.{start}"
    return (
        f"{meal}오늘 계획은 {plan}이에요. 건강 에이전트에게서 몸 상태를 아직 받지 못해서, "
        f"가벼운 걷기 {walk_min}분부터 시작하는 걸 추천해요."
    )


def health_summary(
    kind: str | None, latest: dict[str, dict[str, Any] | None], labels: dict[str, Any]
) -> str:
    """The person's latest readings with the trend labels, and always the medical disclaimer."""
    lines: dict[str, str] = {}
    if latest.get("glucose"):
        r = latest["glucose"]
        trend = TRENDS.get(labels.get("glucose_trend") or "")
        lines["glucose"] = f"혈당: {_stamp(r['time'])} {r['mg_dl']} mg/dL" + (
            f", 흐름은 {trend}" if trend else ""
        )
    if latest.get("heart_rate"):
        r = latest["heart_rate"]
        lines["heart_rate"] = f"심박: {_stamp(r['time'])} {r['bpm']} bpm"
    if latest.get("stress"):
        r = latest["stress"]
        level = STRESS.get(labels.get("stress") or "")
        lines["stress"] = f"스트레스: 지수 {r['index']}" + (f", {level}" if level else "")
    if latest.get("sleep"):
        r = latest["sleep"]
        lines["sleep"] = f"수면: {_date(r['night'])} 밤 {_num(r['hours'])}시간"
    if kind in lines:
        parts = [f"최근 {KINDS['health'][kind].label} 기록을 정리했어요.", f"• {lines[kind]}"]
    elif lines:
        parts = ["요즘 몸 상태를 정리했어요.", *(f"• {x}" for x in lines.values())]
    else:
        parts = ["아직 정리할 기록이 없어요."]
    body = BODY.get(labels.get("body_state") or "")
    return "\n".join([*parts, *([body] if body else []), DISCLAIMER])
