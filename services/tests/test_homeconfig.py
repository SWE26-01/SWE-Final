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


def test_repo_config_loads():
    cfg = load_config(env=ENV)
    assert cfg.owner_of("input_boolean.living_tv_muted") == "root"
    assert cfg.owner_of("input_boolean.not_a_device") is None
    assert set(cfg.owned_by("room2")) == {
        "input_boolean.room2_light",
        "input_boolean.room2_ac",
        "input_boolean.room2_sleep_mode",
    }
    room1 = cfg.caller_by_token("t-room1")
    assert room1 is not None and room1.id == "room1" and room1.role is Role.AGENT
    assert room1.url == "http://127.0.0.1:19160/plugins/a2a"
    assert cfg.caller_by_token("t-dashboard").role is Role.OPERATOR
    agents = [a.id for a in cfg.agents()]
    assert agents == ["desktop", "smartphone", "root", "room1", "room2", "kitchen"]


def test_every_owner_of_a_device_is_an_agent_with_a_url():
    cfg = load_config(env=ENV)
    for device in cfg.devices.values():
        assert cfg.callers[device.owner].url


def test_devices_start_off_or_on_their_first_option():
    devices = load_config(env=ENV).devices
    assert devices["input_boolean.room1_light"].initial_state == "off"
    mode = devices["input_select.room1_light_mode"]
    assert (mode.initial_state, mode.name) == ("normal", "내 방 조명 모드")


def test_missing_token_is_reported(cfg_dir):
    env = {k: v for k, v in ENV.items() if k != "AGENT_TOKEN_ROOM2"}
    assert "room2: environment variable AGENT_TOKEN_ROOM2 is not set" in problems(cfg_dir, env)


def test_shared_token_is_reported(cfg_dir):
    env = {**ENV, "AGENT_TOKEN_ROOM2": "t-room1"}
    assert "room2: same token as 'room1'" in problems(cfg_dir, env)


def test_device_checks(cfg_dir):
    def bad(data):
        data["devices"] += [
            {"entity": "input_boolean.x", "space": "attic", "owner": "room1"},
            {"entity": "input_boolean.y", "space": "my_room", "owner": "dashboard"},
            {"entity": "input_boolean.room1_light", "space": "my_room", "owner": "room1"},
            {"entity": "Not An Entity", "space": "my_room", "owner": "room1"},
        ]

    edit(cfg_dir / "devices.yaml", bad)
    found = problems(cfg_dir)
    assert ".entity: String should match pattern" in found  # schema errors come first, alone
    edit(cfg_dir / "devices.yaml", lambda d: d["devices"].pop())
    found = problems(cfg_dir)
    assert "device 'input_boolean.x': unknown space 'attic'" in found
    assert "device 'input_boolean.y': owner 'dashboard' is not an agent" in found
    assert "duplicate device 'input_boolean.room1_light'" in found


def test_the_gateway_keeps_only_simple_devices(cfg_dir):
    def bad(data):
        data["devices"] += [
            {"entity": "light.lamp", "space": "my_room", "owner": "room1"},
            {"entity": "input_select.fan", "space": "my_room", "owner": "room1"},
            {"entity": "input_boolean.z", "space": "my_room", "owner": "room1", "options": ["a"]},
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


def test_caller_cannot_be_agent_and_operator(cfg_dir):
    edit(cfg_dir / "agents.yaml", lambda d: d["operators"].update(room1={"token_env": "X"}))
    assert "'room1' is listed as both an agent and an operator" in problems(cfg_dir)
    edit(cfg_dir / "agents.yaml", lambda d: d["operators"].pop("room1"))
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
    edit(cfg_dir / "agents.yaml", lambda d: d["agents"]["room1"].update(token="plain"))
    assert "agents.room1.token: Extra inputs are not permitted" in problems(cfg_dir)


def test_cors_origins():
    assert load_config(env=ENV).cors_origins == []
    env = {**ENV, "CORS_ORIGINS": " http://localhost:5173, https://dash.example "}
    assert load_config(env=env).cors_origins == ["http://localhost:5173", "https://dash.example"]
    with pytest.raises(ConfigError, match="not an origin"):
        load_config(env={**ENV, "CORS_ORIGINS": "http://localhost:5173/"})
    with pytest.raises(ConfigError, match="not an origin"):
        load_config(env={**ENV, "CORS_ORIGINS": "*"})
