"""The virtual home: the state of every device in config/devices.yaml, kept by the Gateway.

There is no real hardware and no Home Assistant. Devices start in their initial state
(`Device.initial_state`) and change only through `call()`, which the Gateway runs after its
ownership check. States are in memory: restarting the Gateway resets the home. State objects use
Home Assistant's shape, so agents keep calling the Gateway like the HA REST API.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeconfig import HomeConfig
from homeconfig.models import Device

State = dict[str, Any]  # {entity_id, state, attributes, last_changed, last_updated}


@dataclass(frozen=True)
class Change:
    state: State
    previous: str


class BadValue(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _short(value: Any) -> str:
    """A rejected value for an error message, cut short (it is never logged)."""
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def attributes_of(device: Device) -> dict[str, Any]:
    """Home Assistant's attributes of the device, plus `kind` (devices.yaml) for the screens."""
    attributes: dict[str, Any] = {"friendly_name": device.name or device.entity}
    if device.kind:
        attributes["kind"] = device.kind
    if device.options:
        attributes["options"] = list(device.options)
    if device.domain == "input_number":
        attributes |= {"min": device.min, "max": device.max, "step": device.step}
        if device.unit:
            attributes["unit_of_measurement"] = device.unit
    return attributes


class VirtualHome:
    def __init__(self, config: HomeConfig) -> None:
        self._devices = config.devices
        self._states: dict[str, State] = {}
        at = _now()
        for entity, device in config.devices.items():
            self._states[entity] = {
                "entity_id": entity,
                "state": device.initial_state,
                "attributes": attributes_of(device),
                "last_changed": at,
                "last_updated": at,
            }

    def get(self, entity: str) -> State | None:
        state = self._states.get(entity)
        return None if state is None else {**state, "attributes": dict(state["attributes"])}

    def new_state(self, service: str, entity: str, data: dict[str, Any]) -> str:
        """The state a checked service call (gateway.main.SERVICES) would give `entity`, without
        changing anything. Raises BadValue for a value the device cannot take."""
        previous = self._states[entity]["state"]
        if service == "turn_on":
            return "on"
        if service == "turn_off":
            return "off"
        if service == "toggle":
            return "off" if previous == "on" else "on"
        if service == "select_option":
            option = str(data["option"])
            if option not in (self._devices[entity].options or []):
                raise BadValue(f"{_short(data['option'])} is not an option of {entity}")
            return option
        if service == "set_value":
            return str(self._number(entity, data["value"]))
        raise BadValue(f"unknown service {service}")

    def _number(self, entity: str, value: Any) -> float:
        """A JSON number the input_number takes: in its range and on its steps."""
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise BadValue(f"{_short(value)} is not a number")
        try:
            number = float(value)
        except OverflowError:
            raise BadValue("the value is too large") from None
        if not math.isfinite(number):
            raise BadValue(f"{_short(value)} is not a finite number")
        problem = self._devices[entity].value_problem(number)
        if problem:
            raise BadValue(f"{entity}: {problem}")
        return number

    def call(self, service: str, entity: str, data: dict[str, Any]) -> Change:
        """Run one checked service call (gateway.main.SERVICES) on one device."""
        new = self.new_state(service, entity, data)
        current = self._states[entity]
        previous = current["state"]
        at = _now()
        current["last_updated"] = at
        if new != previous:
            current["state"] = new
            current["last_changed"] = at
        return Change(state=self.get(entity) or {}, previous=previous)
