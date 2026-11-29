"""The simulated raw records (feeds/evening.yaml) and the scenario clock.

Each agent loads only its own section. Nothing here is ever sent anywhere: the agents turn these
records into conclusion labels (rules.py) and share only those.

Simulated time is minutes since 00:00 of day 1, so day 2 07:00 is 1860.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DAY = 24 * 60


def sim_time(at: str, day: int = 1) -> int:
    hours, minutes = at.split(":")
    return (day - 1) * DAY + int(hours) * 60 + int(minutes)


def clock_of(t: int) -> str:
    """The "HH:MM" of a simulated time (the day is dropped)."""
    return f"{t % DAY // 60:02d}:{t % 60:02d}"


def day_of(t: int) -> int:
    return t // DAY + 1


def _t(entry: dict[str, Any]) -> int:
    return sim_time(str(entry["at"]), int(entry.get("day", 1)))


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
    night: tuple[int, int]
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


def _meal(entry: dict[str, Any]) -> Meal:
    return Meal(t=_t(entry), items=tuple(MealItem(**item) for item in entry["items"]))


def _series(entries: list[dict[str, Any]]) -> tuple[Reading, ...]:
    return tuple(sorted((Reading(_t(e), float(e["value"])) for e in entries), key=lambda r: r.t))


def _session(entry: dict[str, Any]) -> Session:
    return Session(_t(entry), str(entry["kind"]), int(entry["minutes"]))


def load_feed(agent_id: str, path: Path) -> DietFeed | HealthFeed | WorkoutFeed:
    """Only `agent_id`'s own records."""
    if agent_id not in ("diet", "health", "workout"):
        raise ValueError(f"no feed for {agent_id!r}")
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)[agent_id]
    if agent_id == "diet":
        meals = tuple(sorted((_meal(m) for m in raw["meals"]), key=lambda m: m.t))
        return DietFeed(meals=meals, breakfast_plan=_meal(raw["breakfast_plan"]))
    if agent_id == "health":
        targets, night = raw["targets"], raw["sleep"]["night"]
        hr = targets["walking_heart_rate_bpm"]
        return HealthFeed(
            glucose=_series(raw["glucose_mg_dl"]),
            heart_rate=_series(raw["heart_rate_bpm"]),
            stress=_series(raw["stress_index"]),
            night=(_t(night["from"]), _t(night["to"])),
            walking_hr=(float(hr["low"]), float(hr["high"])),
            stress_high_from=float(targets["stress_high_from"]),
            glucose_fast_per_10min=float(targets["glucose_fast_mg_dl_per_10min"]),
        )
    if agent_id == "workout":
        plan = raw["plan"]
        return WorkoutFeed(
            today=_session(plan["today"]),
            next_slot=_session(plan["next_slot"]),
            inbody=dict(raw["inbody"]),
        )
    raise AssertionError(agent_id)
