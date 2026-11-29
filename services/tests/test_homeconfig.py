import re
import shutil
from pathlib import Path

import pytest
import yaml
from support import ENV

from homeconfig import ConfigError, load_config
from homeconfig.loader import DEFAULT_CONFIG_DIR
from homeconfig.models import Role


@pytest.fixture
def cfg_dir(tmp_path: Path) -> Path:
    for name in ("devices.yaml", "agents.yaml"):
        shutil.copy(DEFAULT_CONFIG_DIR / name, tmp_path / name)
    return tmp_path


def edit(path: Path, fn) -> None:
    data = yaml.safe_load(path.read_text())
    fn(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True))


def problems(cfg_dir: Path, env: dict[str, str] = ENV) -> str:
    with pytest.raises(ConfigError) as exc:
        load_config(cfg_dir, env)
    return "\n".join(exc.value.problems)


# docs/evening-scenario.md 2: entity -> (space, kind, values). Change that document first.
EVENING_DEVICES = {
    "input_boolean.living_light": ("living_room", "light", None),
    "input_select.living_light_scene": (
        "living_room",
        "light_scene",
        ["normal", "bright", "soft", "indirect"],
    ),
    "input_boolean.living_tv": ("living_room", "tv", None),
    "input_select.living_tv_content": (
        "living_room",
        "tv_content",
        ["none", "walking", "stretching", "breathing"],
    ),
    "input_select.living_tv_speed": ("living_room", "playback_speed", ["normal", "slow", "slower"]),
    "input_select.living_music": ("living_room", "music", ["silent", "upbeat", "moderate", "calm"]),
    "input_select.living_announcement": (
        "living_room",
        "announcement",
        ["none", "meal_warning", "workout_start", "bedtime", "morning_tip"],
    ),
    "input_boolean.bedroom_light": ("bedroom", "light", None),
    "input_boolean.bedroom_ac": ("bedroom", "ac", None),
    "input_number.bedroom_ac_temperature": ("bedroom", "ac_temperature", None),
    "input_boolean.bedroom_sleep_mode": ("bedroom", "sleep_mode", None),
}


def test_repo_config_loads():
    cfg = load_config(env=ENV)
    assert cfg.owner_of("input_select.living_music") == "root"
    assert cfg.owner_of("input_boolean.not_a_device") is None
    assert cfg.owned_by("root") == list(EVENING_DEVICES)  # LG Home Agent owns every device
    root = cfg.caller_by_token("t-root")
    assert root is not None and root.id == "root" and root.role is Role.AGENT
    assert root.url == "http://127.0.0.1:19040/plugins/a2a"
    assert cfg.caller_by_token("t-dashboard").role is Role.OPERATOR
    assert [a.id for a in cfg.agents()] == ["root"]
    assert cfg.spaces == ["living_room", "bedroom"]


def test_the_home_is_the_evening_scenarios():
    devices = load_config(env=ENV).devices
    assert {e: (d.space, d.kind, d.options) for e, d in devices.items()} == EVENING_DEVICES
    names = [d.name for d in devices.values()]
    assert names == [
        "거실 조명",
        "거실 조명 장면",
        "거실 TV",
        "거실 TV 콘텐츠",
        "거실 TV 재생 속도",
        "거실 음악",
        "거실 안내 방송",
        "침실 조명",
        "침실 에어컨",
        "침실 에어컨 온도",
        "침실 수면 모드",
    ]


AGENTS_DIR = DEFAULT_CONFIG_DIR.parents[1] / "agents"
ENTITY = re.compile(r"\binput_(?:boolean|select|number)\.[a-z0-9_]+\b")


@pytest.mark.skipif(not AGENTS_DIR.is_dir(), reason="needs the repo's agents/ folder")
def test_lg_home_agent_owns_what_devices_yaml_gives_it():
    """Agent ids and ownership agree across agents.yaml and devices.yaml, the agents' profiles
    (`owned`) and their AGENTS.md device tables (../CLAUDE.md)."""
    config = load_config(env=ENV)
    profiles = {
        p.parent.name
        for folder in ("internal", "external")
        for p in (AGENTS_DIR / folder).glob("*/openclaw.json5")
    }
    assert profiles == {a.id for a in config.agents()} == {"root"}
    devices = config.owned_by("root")
    profile = (AGENTS_DIR / "internal" / "root" / "openclaw.json5").read_text()
    owned = profile.split("owned:", 1)[1].split("]", 1)[0]
    assert ENTITY.findall(owned) == devices
    guide = (AGENTS_DIR / "internal" / "root" / "AGENTS.md").read_text()
    assert sorted(set(ENTITY.findall(guide))) == sorted(devices)


def test_every_owner_of_a_device_is_an_agent_with_a_url():
    cfg = load_config(env=ENV)
    for device in cfg.devices.values():
        assert cfg.callers[device.owner].url


def test_devices_start_off_on_their_first_option_or_their_initial_number():
    devices = load_config(env=ENV).devices
    assert devices["input_boolean.bedroom_light"].initial_state == "off"
    scene = devices["input_select.living_light_scene"]
    assert (scene.initial_state, scene.name) == ("normal", "거실 조명 장면")
    assert devices["input_select.living_music"].initial_state == "silent"
    temp = devices["input_number.bedroom_ac_temperature"]
    assert (temp.min, temp.max, temp.step, temp.initial, temp.unit) == (18, 28, 0.5, 24, "°C")
    assert temp.initial_state == "24.0"


def test_missing_token_is_reported(cfg_dir):
    env = {k: v for k, v in ENV.items() if k != "AGENT_TOKEN_ROOT"}
    assert "root: environment variable AGENT_TOKEN_ROOT is not set" in problems(cfg_dir, env)


def test_shared_token_is_reported(cfg_dir):
    env = {**ENV, "DASHBOARD_TOKEN": "t-root"}
    assert "dashboard: same token as 'root'" in problems(cfg_dir, env)


def test_device_checks(cfg_dir):
    def bad(data):
        data["devices"] += [
            {"entity": "input_boolean.x", "space": "attic", "owner": "root"},
            {"entity": "input_boolean.y", "space": "bedroom", "owner": "dashboard"},
            {"entity": "input_boolean.z", "space": "bedroom", "owner": "health"},
            {"entity": "input_boolean.bedroom_light", "space": "bedroom", "owner": "root"},
            {"entity": "Not An Entity", "space": "bedroom", "owner": "root"},
        ]

    edit(cfg_dir / "devices.yaml", bad)
    found = problems(cfg_dir)
    assert ".entity: String should match pattern" in found  # schema errors come first, alone
    edit(cfg_dir / "devices.yaml", lambda d: d["devices"].pop())
    found = problems(cfg_dir)
    assert "device 'input_boolean.x': unknown space 'attic'" in found
    assert "device 'input_boolean.y': owner 'dashboard' is not an agent" in found
    assert "device 'input_boolean.z': owner 'health' is not an agent" in found  # Hub, not config
    assert "duplicate device 'input_boolean.bedroom_light'" in found


def test_the_gateway_keeps_only_simple_devices(cfg_dir):
    def bad(data):
        data["devices"] += [
            {"entity": "light.lamp", "space": "bedroom", "owner": "root"},
            {"entity": "input_select.fan", "space": "bedroom", "owner": "root"},
            {"entity": "input_boolean.z", "space": "bedroom", "owner": "root", "options": ["a"]},
        ]

    edit(cfg_dir / "devices.yaml", bad)
    found = problems(cfg_dir)
    assert "device 'light.lamp': the Gateway keeps only" in found
    assert "device 'input_select.fan': options are for (and required by) input_select" in found
    assert "device 'input_boolean.z': options are for (and required by) input_select" in found


def number(**kw) -> dict:
    """An input_number in the living room, like the bedroom's air conditioner temperature."""
    device = {"entity": "input_number.x", "space": "living_room", "owner": "root", "kind": "volume"}
    return device | {"min": 18, "max": 28, "step": 0.5} | kw


def add(cfg_dir: Path, *devices: dict) -> None:
    edit(cfg_dir / "devices.yaml", lambda d: d["devices"].extend(devices))


def test_a_number_has_a_range_a_step_and_starts_on_it(cfg_dir):
    add(cfg_dir, number(initial=24, unit="°C"), number(entity="input_number.y"))
    devices = load_config(cfg_dir, ENV).devices
    x, y = devices["input_number.x"], devices["input_number.y"]
    assert (x.min, x.max, x.step, x.initial, x.unit) == (18, 28, 0.5, 24, "°C")
    assert x.initial_state == "24.0"  # Home Assistant's state string for a number
    assert (y.initial, y.initial_state, y.unit) == (18, "18.0", None)  # starts at min
    assert x.value_problem(26.5) is None
    assert x.value_problem(28.5) == "28.5 is outside 18..28"
    assert x.value_problem(24.3) == "24.3 is not a step of 0.5 from 18"


@pytest.mark.parametrize(
    "device, problem",
    [
        (number(step=None), "device 'input_number.x': input_number needs step"),
        (number(min=None, max=None), "input_number needs min, max"),
        (number(min=28, max=18), "min 28 must be less than max 18"),
        (number(min=18, max=18), "min 18 must be less than max 18"),
        (number(step=0), "step 0 must be greater than 0"),
        (number(step=-0.5), "step -0.5 must be greater than 0"),
        (number(initial=30), "initial 30 is outside 18..28"),
        (number(initial=17.5), "initial 17.5 is outside 18..28"),
        (number(initial=24.3), "initial 24.3 is not a step of 0.5 from 18"),
        (
            {"entity": "input_boolean.x", "space": "living_room", "owner": "root", "min": 1},
            "min, max, step, initial and unit are for input_number only (it has min)",
        ),
        (
            {
                "entity": "input_select.x",
                "space": "living_room",
                "owner": "root",
                "options": ["a"],
                "initial": 1,
                "unit": "%",
            },
            "are for input_number only (it has initial, unit)",
        ),
    ],
)
def test_number_checks(cfg_dir, device, problem):
    add(cfg_dir, device)
    assert problem in problems(cfg_dir)


def append_yaml(cfg_dir: Path, fields: str) -> None:
    """One more device, written as YAML text (so YAML itself reads the values)."""
    text = (cfg_dir / "devices.yaml").read_text().rstrip("\n")
    device = f"{{space: living_room, owner: root, {fields}}}"
    (cfg_dir / "devices.yaml").write_text(f"{text}\n  - {device}\n")


@pytest.mark.parametrize("raw", ["yes", "'18'", ".nan", ".inf", "-.inf", "[18]"])
def test_number_fields_are_finite_numbers(cfg_dir, raw):
    append_yaml(cfg_dir, f"entity: input_number.x, min: {raw}, max: 28, step: 0.5")
    assert ".min: Input should be a" in problems(cfg_dir)  # a valid / a finite number


@pytest.mark.parametrize(
    "options, problem",
    [
        ("[on, off]", "booleans in YAML"),  # YAML reads them as true and false
        ("[normal, yes]", "booleans in YAML"),
        ("[normal, 'on']", "booleans in YAML"),  # quoted: still not an option name
        ("[Bright]", "String should match pattern"),
        ("['very bright']", "String should match pattern"),
        (f"[{'a' * 33}]", "String should match pattern"),
        ("[1]", "Input should be a valid string"),
        ("[normal, normal]", "device 'input_select.x': options must be unique"),
    ],
)
def test_option_names(cfg_dir, options, problem):
    append_yaml(cfg_dir, f"entity: input_select.x, options: {options}")
    assert problem in problems(cfg_dir)


def test_ordinary_option_names_pass(cfg_dir):
    names = ["none", "meal_warning", "x2.5", "slow-er", "a" * 32]
    append_yaml(cfg_dir, f"entity: input_select.x, options: [{', '.join(names)}]")
    assert load_config(cfg_dir, ENV).devices["input_select.x"].options == names


def test_skills_subscribe_only_to_agents(cfg_dir):
    skill = {
        "id": "meeting_mode",
        "name": "Meeting Mode",
        "description": "x",
        "templates": ["room_agent"],
        "subscribes": {"desktop": ["meeting_app_active"]},  # an agent this home no longer has
    }
    (cfg_dir / "skills.yaml").write_text(yaml.safe_dump({"skills": [skill]}))
    found = problems(cfg_dir)
    assert "skill 'meeting_mode': subscribes to 'desktop', which is not an agent" in found


def test_caller_cannot_be_agent_and_operator(cfg_dir):
    edit(cfg_dir / "agents.yaml", lambda d: d["operators"].update(root={"token_env": "X"}))
    assert "'root' is listed as both an agent and an operator" in problems(cfg_dir)
    edit(cfg_dir / "agents.yaml", lambda d: d["operators"].pop("root"))
    edit(cfg_dir / "agents.yaml", lambda d: d["users"].update(dashboard={"token_env": "X"}))
    assert "'dashboard' is listed as both an operator and a user" in problems(cfg_dir)


def test_user_and_service_tokens_are_optional():
    cfg = load_config(env=ENV)
    assert cfg.caller_by_token("t-user").role is Role.USER
    assert cfg.optional_problems == []
    env = {k: v for k, v in ENV.items() if k not in ("HOME_USER_TOKEN", "STUDIO_TOKEN")}
    cfg = load_config(env=env)  # the Gateway and the Collector run without them
    assert "home_user" not in cfg.callers and "studio" not in cfg.callers
    assert cfg.optional_problems == [
        "home_user: environment variable HOME_USER_TOKEN is not set",
        "studio: environment variable STUDIO_TOKEN is not set",
    ]


def test_bad_user_token_does_not_stop_the_other_services():
    cfg = load_config(env={**ENV, "HOME_USER_TOKEN": "t-dashboard"})  # reused for convenience
    assert cfg.caller_by_token("t-dashboard").id == "dashboard"  # still read-only
    assert "home_user" not in cfg.callers
    assert cfg.optional_problems == ["home_user: same token as 'dashboard'"]


def test_unknown_keys_rejected(cfg_dir):
    edit(cfg_dir / "agents.yaml", lambda d: d["agents"]["root"].update(token="plain"))
    assert "agents.root.token: Extra inputs are not permitted" in problems(cfg_dir)


def test_cors_origins():
    assert load_config(env=ENV).cors_origins == []
    env = {**ENV, "CORS_ORIGINS": " http://localhost:5173, https://dash.example "}
    assert load_config(env=env).cors_origins == ["http://localhost:5173", "https://dash.example"]
    with pytest.raises(ConfigError, match="not an origin"):
        load_config(env={**ENV, "CORS_ORIGINS": "http://localhost:5173/"})
    with pytest.raises(ConfigError, match="not an origin"):
        load_config(env={**ENV, "CORS_ORIGINS": "*"})
