"""The Hub keeps the platform agents in line with config at startup (agenthub/reconcile.py): here a
database made by the six-agent home of 2026-11 meets today's config, LG Home Agent alone."""

from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from support import ENV, STUDIO, USER, config_with

from agenthub.main import create_app
from homeconfig import load_config

CONFIG = load_config(env=ENV)

OLD_AGENTS = {
    "agents": {
        a: {"token_env": f"AGENT_TOKEN_{a.upper()}", "url": f"http://127.0.0.1:{p}/plugins/a2a"}
        for a, p in [
            ("desktop", 18800),
            ("smartphone", 18920),
            ("root", 19040),
            ("room1", 19160),
            ("room2", 19280),
            ("kitchen", 18680),
        ]
    },
    "operators": {"dashboard": {"token_env": "DASHBOARD_TOKEN"}},
    "users": {"home_user": {"token_env": "HOME_USER_TOKEN"}},
    "services": {
        "studio": {"token_env": "STUDIO_TOKEN"},
        "runtime": {"token_env": "RUNTIME_TOKEN"},
    },
}


def _dev(entity: str, space: str, owner: str, kind: str, **kw) -> dict:
    return {"entity": entity, "space": space, "owner": owner, "kind": kind, **kw}


OLD_DEVICES = {
    "spaces": ["living_room", "my_room", "protected_room", "kitchen"],
    "devices": [
        _dev("input_boolean.living_light", "living_room", "root", "light"),
        _dev("input_boolean.living_tv", "living_room", "root", "tv"),
        _dev("input_boolean.living_tv_muted", "living_room", "root", "tv_muted"),
        _dev("input_boolean.room1_light", "my_room", "room1", "light"),
        _dev(
            "input_select.room1_light_mode",
            "my_room",
            "room1",
            "light_mode",
            options=["normal", "meeting", "eco"],
        ),
        _dev("input_boolean.room1_ac", "my_room", "room1", "ac"),
        _dev("input_boolean.room1_occupied", "my_room", "room1", "occupancy"),
        _dev("input_boolean.room2_light", "protected_room", "room2", "light"),
        _dev("input_boolean.room2_ac", "protected_room", "room2", "ac"),
        _dev("input_boolean.room2_sleep_mode", "protected_room", "room2", "sleep_mode"),
        _dev("input_boolean.kitchen_coffee_machine", "kitchen", "kitchen", "coffee_machine"),
        _dev("input_boolean.kitchen_beans_low", "kitchen", "kitchen", "beans_low"),
        _dev("input_boolean.kitchen_light", "kitchen", "kitchen", "light"),
    ],
}
OLD_ENV = {
    **ENV,
    **{f"AGENT_TOKEN_{a.upper()}": f"t-{a}" for a in ["desktop", "smartphone", "room1", "room2"]},
    "AGENT_TOKEN_KITCHEN": "t-kitchen",
}


def old_config(folder: Path):
    folder.mkdir()
    (folder / "agents.yaml").write_text(yaml.safe_dump(OLD_AGENTS))
    (folder / "devices.yaml").write_text(yaml.safe_dump(OLD_DEVICES, allow_unicode=True))
    return load_config(folder, OLD_ENV)


def studio_agent(agent_id: str, space: str, devices: list[str], asks: list[str] = ()) -> dict:
    return {
        "id": agent_id,
        "name": agent_id,
        "role": "room",
        "space": space,
        "url": "http://127.0.0.1:19400/plugins/a2a",
        "owned_devices": devices,
        "permissions": [f"device:{d}" for d in devices] + [f"request:{d}" for d in asks],
    }


def conn_of(hub: TestClient, agent_id: str) -> dict | None:
    found = hub.get(f"/connections?agent_id={agent_id}&active=true", headers=USER).json()
    return found[0] if found else None


def test_a_six_agent_database_becomes_lg_home_agent_alone(tmp_path: Path):
    db = f"sqlite:///{tmp_path / 'hub.sqlite'}"
    with TestClient(create_app(old_config(tmp_path / "old"), db, sync_cards=False)) as hub:
        assert len(hub.get("/agents", headers=USER).json()) == 6
        # A Studio agent got the living room light from root, and another one asks for a device
        # the new home no longer has.
        root = conn_of(hub, "root")
        hub.delete(f"/connections/{root['id']}", headers=USER)
        lamp = studio_agent("lamp-aa11", "living_room", ["input_boolean.living_light"])
        assert hub.post("/agents", json=lamp, headers=STUDIO).status_code == 201
        assert hub.post("/connections", json={"agent_id": "lamp-aa11"}, headers=USER).status_code
        keep = ["device:input_boolean.living_tv", "device:input_boolean.living_tv_muted"]
        back = hub.post(
            "/connections", json={"agent_id": "root", "permissions": keep}, headers=USER
        )
        assert back.status_code == 201
        coffee = studio_agent(
            "coffee-bb22", "kitchen", [], asks=["input_boolean.kitchen_coffee_machine"]
        )
        assert hub.post("/agents", json=coffee, headers=STUDIO).status_code == 201
        assert hub.post("/connections", json={"agent_id": "coffee-bb22"}, headers=USER)

    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:
        agents = {a["id"]: a for a in hub.get("/agents", headers=USER).json()}
        assert set(agents) == {"root", "lamp-aa11", "coffee-bb22"}
        root = agents["root"]
        assert root["name"] == "LG Home Agent" and root["space"] is None and root["connected"]
        assert root["owned_devices"] == list(CONFIG.devices)
        assert root["permissions"] == [f"device:{d}" for d in CONFIG.devices]

        # Every device has an owner; the light stays with the agent a person gave it to.
        owners = hub.get("/ownership", headers=USER).json()
        assert owners.pop("input_boolean.living_light") == "lamp-aa11"
        assert set(owners.values()) == {"root"}
        devices = [p.removeprefix("device:") for p in conn_of(hub, "root")["permissions"]]
        assert sorted(devices) == sorted(owners)  # tv_muted is gone, the rest is new

        assert conn_of(hub, "coffee-bb22") is None  # it asked for a device that is gone
        assert not agents["coffee-bb22"]["connected"]
        audit = hub.get("/audit?limit=100", headers=USER).json()
        removed = {a["agent_id"] for a in audit if a["action"] == "remove"}
        assert removed == {"desktop", "smartphone", "room1", "room2", "kitchen"}
        reconciled = {a["agent_id"]: a["detail"] for a in audit if a["action"] == "reconcile"}
        assert "kitchen_coffee_machine" in reconciled["coffee-bb22"]
        dropped = "config/devices.yaml: -input_boolean.living_tv_muted; +"
        assert reconciled["root"].startswith(dropped)
        gone = hub.get("/agents?include_removed=true&origin=platform", headers=USER).json()
        assert {a["id"] for a in gone if a["removed"]} == removed

    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:  # nothing left to change
        audit = hub.get("/audit?limit=100", headers=USER).json()
        assert [a["action"] for a in audit].count("reconcile") == 2
        assert conn_of(hub, "lamp-aa11") is not None


def test_a_platform_agent_back_in_config_is_restored(tmp_path: Path):
    db = f"sqlite:///{tmp_path / 'hub.sqlite'}"
    bedroom = ["input_boolean.bedroom_light", "input_boolean.bedroom_ac"]
    with_room = config_with(
        tmp_path / "room", {"bedroom": 19160}, owners=dict.fromkeys(bedroom, "bedroom")
    )
    with TestClient(create_app(with_room, db, sync_cards=False)) as hub:
        assert hub.get("/ownership", headers=USER).json()[bedroom[0]] == "bedroom"
    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:  # dropped from config
        assert hub.get("/ownership", headers=USER).json() == dict.fromkeys(CONFIG.devices, "root")
    with TestClient(create_app(with_room, db, sync_cards=False)) as hub:  # back again
        agent = hub.get("/agents/bedroom", headers=USER).json()
        assert not agent["removed"] and agent["connected"]
        owners = hub.get("/ownership", headers=USER).json()
        assert {owners[d] for d in bedroom} == {"bedroom"}
        assert {o for d, o in owners.items() if d not in bedroom} == {"root"}
        actions = [a["action"] for a in hub.get("/audit?limit=100", headers=USER).json()]
        assert "restore" in actions


def test_a_platform_agent_someone_disconnected_stays_disconnected(tmp_path: Path):
    db = f"sqlite:///{tmp_path / 'hub.sqlite'}"
    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:
        hub.delete(f"/connections/{conn_of(hub, 'root')['id']}", headers=USER)
    with TestClient(create_app(CONFIG, db, sync_cards=False)) as hub:
        assert conn_of(hub, "root") is None
        assert set(hub.get("/ownership", headers=USER).json().values()) == {None}
