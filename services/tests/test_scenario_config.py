"""config/scenarios/<id>.yaml (homeconfig/scenarios.py) and the card tags people approve
(common/agentcard.py)."""

import shutil
from pathlib import Path

import pytest
import yaml
from support import ENV

from common.agentcard import card_tags
from homeconfig import ConfigError, load_config
from homeconfig.loader import DEFAULT_CONFIG_DIR


def test_the_evening_timeline():
    config = load_config(env=ENV)
    evening = config.scenarios["evening"]
    assert (evening.home, evening.agents) == ("root", ["workout", "diet", "health"])
    timeline = [(s.id, s.at, s.day, s.leads, s.wait_for) for s in evening.scenes]
    assert timeline == [
        ("meal", "19:30", 1, ["diet"], None),
        ("plan", "19:35", 1, ["workout"], "workout"),
        ("pace", "20:00", 1, ["health"], None),
        ("stretch", "20:10", 1, ["workout"], None),
        ("relax", "21:30", 1, ["health"], "health"),
        ("bedtime", "22:30", 1, ["health"], None),
        ("morning", "07:00", 2, ["diet", "workout"], None),
    ]
    assert evening.scenes[1].resume_at == "19:50"
    assert config.callers["root"].name == "LG Home Agent"


@pytest.fixture
def cfg_dir(tmp_path: Path) -> Path:
    for name in ("devices.yaml", "agents.yaml"):
        shutil.copy(DEFAULT_CONFIG_DIR / name, tmp_path / name)
    (tmp_path / "scenarios").mkdir()
    return tmp_path


def write(cfg_dir: Path, name: str, **change) -> None:
    data = yaml.safe_load((DEFAULT_CONFIG_DIR / "scenarios" / "evening.yaml").read_text())
    data.update(change)
    (cfg_dir / "scenarios" / f"{name}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))


def problems(cfg_dir: Path) -> str:
    with pytest.raises(ConfigError) as exc:
        load_config(cfg_dir, ENV)
    return "\n".join(exc.value.problems)


def test_scenario_files_are_checked(cfg_dir):
    write(cfg_dir, "evening")
    assert list(load_config(cfg_dir, ENV).scenarios) == ["evening"]
    write(cfg_dir, "other")
    assert "id 'evening' must match the file name" in problems(cfg_dir)
    (cfg_dir / "scenarios" / "other.yaml").unlink()
    write(cfg_dir, "evening", home="kitchen")
    assert "home 'kitchen' is not an agent" in problems(cfg_dir)
    scenes = yaml.safe_load((DEFAULT_CONFIG_DIR / "scenarios" / "evening.yaml").read_text())
    scenes = scenes["scenes"]
    write(cfg_dir, "evening", scenes=[scenes[1], scenes[0]])
    assert "story order" in problems(cfg_dir)
    write(cfg_dir, "evening", scenes=[scenes[0] | {"leads": ["nobody"]}])
    assert "'nobody' is not in agents" in problems(cfg_dir)
    write(cfg_dir, "evening", scenes=[scenes[0] | {"at": "7:00"}])
    assert "scenes.0.at" in problems(cfg_dir)


def test_without_scenario_files_there_are_none(cfg_dir):
    shutil.rmtree(cfg_dir / "scenarios")
    assert load_config(cfg_dir, ENV).scenarios == {}


def test_request_and_context_tags():
    card = {
        "skills": [
            {
                "tags": [
                    "external",
                    "request:input_boolean.living_tv",
                    "context:health.body_state",
                    "context:health",  # no field
                    "context:Health.x",  # not an id
                    "setting:google:oauth:google",
                ]
            }
        ]
    }
    tags = card_tags(card)
    assert tags.requested_devices == ["input_boolean.living_tv"]
    assert tags.context_fields == ["health.body_state"]
    assert tags.owned_devices == [] and tags.role == "external"
