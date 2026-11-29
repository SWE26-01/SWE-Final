"""The person's records (records.py) as the rules see them, and the scenario clock.

Simulated time is minutes since 00:00 of the scenario's day 1 (config.yaml `scenario_date`), so
day 2 07:00 is 1860 and earlier days are negative. Each agent builds only its own feed, from its
own records, every time it decides (records written by the person count at once).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from .records import STAMP, RecordBook

DAY = 24 * 60


def sim_time(at: str, day: int = 1) -> int:
    hours, minutes = at.split(":")
    return (day - 1) * DAY + int(hours) * 60 + int(minutes)


def clock_of(t: int) -> str:
    """The "HH:MM" of a simulated time (the day is dropped)."""
    return f"{t % DAY // 60:02d}:{t % 60:02d}"


def day_of(t: int) -> int:
    return t // DAY + 1


def sim_of(stamp: str, day1: date) -> int:
    """'2026-11-30 19:10' -> minutes since day 1 00:00."""
    when = datetime.strptime(stamp, STAMP)
    return int((when - datetime.combine(day1, datetime.min.time())).total_seconds() // 60)


def when_of(t: int, day1: date) -> datetime:
    return datetime.combine(day1, datetime.min.time()) + timedelta(minutes=t)


@dataclass(frozen=True)
class Reading:
    t: int
    value: float


@dataclass(frozen=True)
class MealItem:
    name: str
    carb_g: float
    protein_g: float
    fat_g: float


@dataclass(frozen=True)
class Meal:
    t: int
    items: tuple[MealItem, ...]


@dataclass(frozen=True)
class DietFeed:
    meals: tuple[Meal, ...]
    breakfast_plan: Meal


@dataclass(frozen=True)
class HealthFeed:
    glucose: tuple[Reading, ...]
    heart_rate: tuple[Reading, ...]
    stress: tuple[Reading, ...]
    night: tuple[int, int]  # minutes of the day: bedtime, wake-up
    walking_hr: tuple[float, float]
    stress_high_from: float
    glucose_fast_per_10min: float


@dataclass(frozen=True)
class Session:
    t: int
    kind: str
    minutes: int


@dataclass(frozen=True)
class WorkoutFeed:
    today: Session
    next_slot: Session
    inbody: dict[str, Any]


def _item(row: dict[str, Any]) -> MealItem:
    return MealItem(
        name=row["food"],
        carb_g=float(row.get("carb_g") or 0),
        protein_g=float(row.get("protein_g") or 0),
        fat_g=float(row.get("fat_g") or 0),
    )


def _series(rows: list[dict[str, Any]], value: str, day1: date) -> tuple[Reading, ...]:
    return tuple(Reading(sim_of(r["time"], day1), float(r[value])) for r in rows)


def _session(entry: dict[str, Any], day1: date) -> Session:
    return Session(sim_of(entry["time"], day1), str(entry["kind"]), int(entry["minutes"]))


def load_feed(agent_id: str, book: RecordBook, day1: date) -> DietFeed | HealthFeed | WorkoutFeed:
    """Only `agent_id`'s own records."""
    if agent_id == "diet":
        groups: dict[str, list[MealItem]] = {}
        for row in book.all("meals"):
            groups.setdefault(row["time"], []).append(_item(row))
        meals = tuple(Meal(sim_of(t, day1), tuple(items)) for t, items in sorted(groups.items()))
        plan = book.document("plan.json")["breakfast"]
        breakfast = Meal(sim_of(plan["time"], day1), tuple(_item(i) for i in plan["items"]))
        return DietFeed(meals=meals, breakfast_plan=breakfast)
    if agent_id == "health":
        profile = book.document("profile.json")
        targets, window = profile["targets"], profile["sleep_window"]
        hr = targets["walking_heart_rate_bpm"]
        return HealthFeed(
            glucose=_series(book.all("glucose"), "mg_dl", day1),
            heart_rate=_series(book.all("heart_rate"), "bpm", day1),
            stress=_series(book.all("stress"), "index", day1),
            night=(sim_time(window["bed"]), sim_time(window["wake"])),
            walking_hr=(float(hr["low"]), float(hr["high"])),
            stress_high_from=float(targets["stress_high_from"]),
            glucose_fast_per_10min=float(targets["glucose_fast_mg_dl_per_10min"]),
        )
    if agent_id == "workout":
        plan = book.document("plan.json")
        measurements = book.all("inbody")
        return WorkoutFeed(
            today=_session(plan["today"], day1),
            next_slot=_session(plan["spare_slot"], day1),
            inbody=dict(measurements[-1]) if measurements else {},
        )
    raise ValueError(f"no feed for {agent_id!r}")
