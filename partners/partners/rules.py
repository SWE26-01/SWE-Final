"""Deterministic rules: raw records (feed.py) in, conclusion labels out. No I/O.

Every value returned here is a label from config.yaml or a small integer. These functions are
the only place that looks at the raw numbers.
"""

from __future__ import annotations

from .feed import DAY, DietFeed, HealthFeed, Meal, Reading

KCAL_PER_G = {"carb": 4, "protein": 4, "fat": 9}
CARB_HEAVY_FROM = 0.60  # share of energy from carbohydrate
PROTEIN_RICH_FROM = 0.30  # share of energy from protein
TREND_WINDOW_MIN = 20  # glucose trend: change since the reading ~20 minutes earlier
ACTIVE = ("walking", "stretching")
STRETCH_MIN = 10


# --- diet --------------------------------------------------------------------------------------


def meal_balance(meal: Meal) -> str:
    carb = sum(i.carb_g for i in meal.items) * KCAL_PER_G["carb"]
    protein = sum(i.protein_g for i in meal.items) * KCAL_PER_G["protein"]
    fat = sum(i.fat_g for i in meal.items) * KCAL_PER_G["fat"]
    total = carb + protein + fat
    if total <= 0:
        return "balanced"
    if carb / total >= CARB_HEAVY_FROM:
        return "carb_heavy"
    if protein / total >= PROTEIN_RICH_FROM:
        return "protein_rich"
    return "balanced"


def last_meal(feed: DietFeed, t: int) -> Meal | None:
    eaten = [m for m in feed.meals if m.t <= t]
    return eaten[-1] if eaten else None


def diet_fields(feed: DietFeed, t: int) -> dict[str, object]:
    meal = last_meal(feed, t)
    if meal is None:
        return {"meal_balance": None, "minutes_since_meal": None}
    return {"meal_balance": meal_balance(meal), "minutes_since_meal": t - meal.t}


# --- health ------------------------------------------------------------------------------------


def _latest(series: tuple[Reading, ...], t: int) -> Reading | None:
    seen = [r for r in series if r.t <= t]
    return seen[-1] if seen else None


def glucose_trend(feed: HealthFeed, t: int) -> str | None:
    now = _latest(feed.glucose, t)
    if now is None:
        return None
    before = _latest(feed.glucose, t - TREND_WINDOW_MIN) or feed.glucose[0]
    if before.t >= now.t:
        return "stable"
    per_10min = (now.value - before.value) / ((now.t - before.t) / 10)
    if per_10min >= feed.glucose_fast_per_10min:
        return "rising_fast"
    if per_10min <= -feed.glucose_fast_per_10min:
        return "falling"
    return "stable"


def heart_rate_zone(feed: HealthFeed, t: int) -> str | None:
    """Against the person's target zone for a brisk walk; at rest the heart rate is `below`."""
    now = _latest(feed.heart_rate, t)
    if now is None:
        return None
    low, high = feed.walking_hr
    if now.value > high:
        return "above_target"
    return "below" if now.value < low else "in_target"


def stress(feed: HealthFeed, t: int) -> str | None:
    now = _latest(feed.stress, t)
    if now is None:
        return None
    return "high" if now.value >= feed.stress_high_from else "normal"


def body_state(feed: HealthFeed, t: int, session_state: str | None) -> str:
    """A body warning (caution) outranks rest; rest outranks ok."""
    if glucose_trend(feed, t) == "rising_fast":
        return "caution"
    if session_state in ACTIVE and heart_rate_zone(feed, t) == "above_target":
        return "caution"
    bed, wake = feed.night  # minutes of the day
    minute = t % DAY
    if stress(feed, t) == "high" or minute >= bed or minute < wake:
        return "rest"
    return "ok"


def health_fields(feed: HealthFeed, t: int, session_state: str | None) -> dict[str, object]:
    return {
        "glucose_trend": glucose_trend(feed, t),
        "heart_rate_zone": heart_rate_zone(feed, t),
        "body_state": body_state(feed, t, session_state),
        "stress": stress(feed, t),
    }


def needs_breathing_break(stress_label: str | None, session_state: str | None) -> bool:
    """Relax scene: propose a breathing guide when stress is high and no workout is running."""
    return stress_label == "high" and session_state not in ACTIVE


# --- workout -----------------------------------------------------------------------------------


def plan_for(body_state_label: str | None) -> str:
    """A body warning outranks the workout plan; without health data, choose the lighter plan."""
    return "strength_40" if body_state_label == "ok" else "walk20_stretch10"


def session_state_at(state: str, since: int | None, t: int) -> str:
    """Stretching ends by itself after STRETCH_MIN minutes."""
    if state == "stretching" and since is not None and t >= since + STRETCH_MIN:
        return "done"
    return state
