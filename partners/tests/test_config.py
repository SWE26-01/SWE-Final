"""config.yaml agrees with docs/evening-scenario.md and with itself; bad edits fail at startup."""

from __future__ import annotations

import copy

import pytest
import yaml
from pydantic import ValidationError

from partners.config import CONFIG_PATH, Config, Settings, load_config

CONFIG = load_config()
RAW = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def test_agents_ports_and_scenes_follow_the_contract() -> None:
    assert {a: c.port for a, c in CONFIG.agents.items()} == {
        "workout": 9101,
        "diet": 9102,
        "health": 9103,
    }
    assert {s: (c.at, c.day, c.agents) for s, c in CONFIG.scenes.items()} == {
        "meal": ("19:30", 1, ("diet",)),
        "plan": ("19:35", 1, ("workout",)),
        "pace": ("20:00", 1, ("health",)),
        "stretch": ("20:10", 1, ("workout",)),
        "relax": ("21:30", 1, ("health",)),
        "bedtime": ("22:30", 1, ("health",)),
        "morning": ("07:00", 2, ("diet", "workout")),
    }


def test_fields_and_grants_follow_the_contract() -> None:
    fields = {a: dict(c.fields) for a, c in CONFIG.agents.items()}
    assert fields["diet"] == {
        "meal_balance": ("carb_heavy", "balanced", "protein_rich"),
        "minutes_since_meal": "int",
    }
    assert fields["health"]["glucose_trend"] == ("rising_fast", "stable", "falling")
    assert fields["workout"]["session_state"] == ("idle", "walking", "stretching", "done")
    reads = {a: c.reads for a, c in CONFIG.agents.items()}
    assert reads == {
        "workout": ("health.body_state", "health.heart_rate_zone", "diet.minutes_since_meal"),
        "diet": ("health.glucose_trend",),
        "health": ("diet.meal_balance", "workout.session_state"),
    }
    assert CONFIG.agents["diet"].requests == ("living_announcement",)
    assert len(CONFIG.agents["health"].requests) == 7
    assert len(CONFIG.agents["workout"].requests) == 6


def test_devices_have_entity_ids_and_values() -> None:
    assert len(CONFIG.devices) == 11
    temperature = CONFIG.devices["bedroom_ac_temperature"]
    assert temperature.problem("SET", 26) is None
    assert temperature.problem("SET", 26.5) is None
    assert temperature.problem("SET", 26.3) == "off step"
    assert temperature.problem("SET", 30) == "out of range"
    assert temperature.problem("SET", True) == "not a finite number"
    assert temperature.problem("SET", float("nan")) == "not a finite number"
    music = CONFIG.devices["living_music"]
    assert music.problem("SET", "calm") is None
    assert music.problem("SET", "loud") == "not an option"
    assert (
        CONFIG.devices["living_tv"].problem("SET", "on") == "input_boolean takes TURN_ON / TURN_OFF"
    )


def broken(edit) -> dict:  # noqa: ANN001 - a function editing the raw dict
    raw = copy.deepcopy(RAW)
    edit(raw)
    return raw


@pytest.mark.parametrize(
    "edit",
    [
        # a step uses a device the agent does not request
        lambda r: r["agents"]["diet"]["steps"]["meal_warning"].append(
            {"device": "living_music", "command": "SET", "value": "calm"}
        ),
        # a value the device does not take
        lambda r: r["agents"]["health"]["steps"]["bedtime"].append(
            {"device": "bedroom_ac_temperature", "command": "SET", "value": 31}
        ),
        # YAML reads `on` as a boolean: never an option name
        lambda r: r["devices"]["living_music"]["options"].append("on"),
        # a read of a field nobody shares
        lambda r: r["agents"]["diet"]["reads"].append("health.blood_pressure"),
        # a proposal running an unknown step
        lambda r: r["agents"]["health"]["proposals"]["relax"].update(step="nap"),
        # a scene led by an unknown agent
        lambda r: r["scenes"]["meal"].update(agents=["kitchen"]),
    ],
)
def test_inconsistent_config_is_refused(edit) -> None:  # noqa: ANN001
    with pytest.raises(ValidationError):
        Config.model_validate(broken(edit))


def test_settings_from_the_environment() -> None:
    s = Settings.from_env(
        "health",
        {
            "PUBLIC_URL": "http://health:9103/",
            "HUB_URL": "http://hub:8400",
            "ROOT_URL": "http://agents:19040/plugins/a2a",
            "WORKOUT_URL": "http://workout:9101",
            "PARTNER_LLM": "off",
            "SCENARIO_TOKEN": "s",
        },
    )
    assert s.public_url == "http://health:9103"
    assert s.peers == {"workout": "http://workout:9101", "diet": "http://127.0.0.1:9102"}
    assert (s.llm, s.scenario_token, s.collector_url) == (False, "s", None)
    assert Settings.from_env("diet", {}).llm is True
    with pytest.raises(ValueError):
        Settings.from_env("root", {})
