"""The deterministic rules on the person's records: one assertion per timeline conclusion."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from partners import rules
from partners.config import DATA_DIR, load_config
from partners.feed import Meal, MealItem, clock_of, day_of, load_feed, sim_time
from partners.records import RecordBook

DAY1 = load_config().scenario_date
WORK = Path(tempfile.mkdtemp(prefix="partners-rules-"))
BOOKS = {a: RecordBook(a, DATA_DIR, WORK / a) for a in ("diet", "health", "workout")}
DIET = load_feed("diet", BOOKS["diet"], DAY1)
HEALTH = load_feed("health", BOOKS["health"], DAY1)
WORKOUT = load_feed("workout", BOOKS["workout"], DAY1)


def at(clock: str, day: int = 1) -> int:
    return sim_time(clock, day)


def test_sim_time_round_trip() -> None:
    assert at("07:00", 2) == 1860
    assert (clock_of(at("07:00", 2)), day_of(at("07:00", 2))) == ("07:00", 2)
    assert (clock_of(at("19:35")), day_of(at("19:35"))) == ("19:35", 1)


def test_each_agent_reads_only_its_own_records() -> None:
    assert not hasattr(DIET, "glucose") and not hasattr(HEALTH, "meals")
    with pytest.raises(ValueError):
        load_feed("root", BOOKS["diet"], DAY1)


def test_meal_balance_from_energy_shares() -> None:
    meals = {m.t: m for m in DIET.meals}
    assert rules.meal_balance(meals[at("19:10")]) == "carb_heavy"  # ramen and gimbap
    assert rules.meal_balance(meals[at("12:30")]) == "balanced"  # lunch
    assert rules.meal_balance(meals[at("19:20", 0)]) == "protein_rich"  # yesterday's salad
    assert rules.meal_balance(DIET.breakfast_plan) == "protein_rich"
    assert rules.meal_balance(Meal(0, ())) == "balanced"
    fish = Meal(0, (MealItem("x", carb_g=10, protein_g=40, fat_g=5),))
    assert rules.meal_balance(fish) == "protein_rich"


def test_diet_fields_at_the_scenes() -> None:
    assert rules.diet_fields(DIET, at("19:30")) == {
        "meal_balance": "carb_heavy",
        "minutes_since_meal": 20,
    }
    assert rules.diet_fields(DIET, at("19:35"))["minutes_since_meal"] == 25
    assert rules.diet_fields(DIET, at("07:00"))["minutes_since_meal"] == 700  # since last night
    assert rules.diet_fields(DIET, at("08:00", -2))["meal_balance"] is None  # before any meal


def test_glucose_trend() -> None:
    assert rules.glucose_trend(HEALTH, at("19:30")) == "rising_fast"
    assert rules.glucose_trend(HEALTH, at("19:35")) == "rising_fast"
    assert rules.glucose_trend(HEALTH, at("20:00")) == "stable"
    assert rules.glucose_trend(HEALTH, at("20:10")) == "falling"
    assert rules.glucose_trend(HEALTH, at("07:00", 2)) == "stable"
    assert rules.glucose_trend(HEALTH, at("00:00", -3)) is None  # before any reading


def test_heart_rate_zone_against_the_walking_target() -> None:
    assert rules.heart_rate_zone(HEALTH, at("19:35")) == "below"
    assert rules.heart_rate_zone(HEALTH, at("20:00")) == "above_target"
    assert rules.heart_rate_zone(HEALTH, at("20:10")) == "in_target"


def test_stress_and_body_state() -> None:
    assert rules.stress(HEALTH, at("21:30")) == "high"
    assert rules.stress(HEALTH, at("20:00")) == "normal"
    assert rules.body_state(HEALTH, at("19:35"), None) == "caution"  # glucose rising fast
    assert rules.body_state(HEALTH, at("20:00"), "walking") == "caution"  # heart rate too high
    assert rules.body_state(HEALTH, at("20:00"), "idle") == "ok"
    assert rules.body_state(HEALTH, at("21:30"), "done") == "rest"  # stress
    assert rules.body_state(HEALTH, at("23:30"), "done") == "rest"  # night
    assert rules.body_state(HEALTH, at("07:00", 2), None) == "ok"


def test_health_fields_are_labels_only() -> None:
    values = rules.health_fields(HEALTH, at("19:30"), None)
    assert values == {
        "glucose_trend": "rising_fast",
        "heart_rate_zone": "below",
        "body_state": "caution",
        "stress": "normal",
    }


def test_breathing_break_only_when_stressed_and_not_exercising() -> None:
    assert rules.needs_breathing_break("high", "done")
    assert rules.needs_breathing_break("high", None)
    assert not rules.needs_breathing_break("high", "walking")
    assert not rules.needs_breathing_break("normal", "done")


def test_body_warning_outranks_the_workout_plan() -> None:
    assert rules.plan_for("caution") == "walk20_stretch10"
    assert rules.plan_for("rest") == "walk20_stretch10"
    assert rules.plan_for(None) == "walk20_stretch10"  # no health data: the lighter plan
    assert rules.plan_for("ok") == "strength_40"


def test_stretching_ends_by_itself() -> None:
    start = at("20:10")
    assert rules.session_state_at("stretching", start, start + 9) == "stretching"
    assert rules.session_state_at("stretching", start, start + 10) == "done"
    assert rules.session_state_at("walking", start, start + 60) == "walking"


def test_workout_plan_records() -> None:
    assert (WORKOUT.today.kind, WORKOUT.today.minutes) == ("lower_body_strength", 40)
    assert (clock_of(WORKOUT.next_slot.t), WORKOUT.next_slot.minutes) == ("07:00", 30)
