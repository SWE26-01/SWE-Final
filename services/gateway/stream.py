"""Messages the Gateway sends to dashboards over WebSocket /ws (contracts/gateway/)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field


class DeviceState(BaseModel):
    entity: str = Field(description="device id (HA entity id format), from config/devices.yaml")
    space: str
    owner: str = Field(description="the only agent that may command this device")
    state: str | None = Field(
        description="device state ('on', 'bright', '24.0' ...); null if unknown"
    )
    attributes: dict[str, Any] = Field(
        default_factory=dict,
        description="friendly_name and kind (config/devices.yaml); options of an input_select; "
        "min, max, step and unit_of_measurement of an input_number",
    )
    last_changed: AwareDatetime | None = None


class Snapshot(BaseModel):
    """Sent first on connect: every device of the virtual home."""

    type: Literal["snapshot"] = "snapshot"
    devices: list[DeviceState]


class StateChanged(BaseModel):
    type: Literal["device.state_changed"] = "device.state_changed"
    at: AwareDatetime
    device: DeviceState
    previous: str | None = None
