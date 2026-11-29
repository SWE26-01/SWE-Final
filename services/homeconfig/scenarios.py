"""Typed model for config/scenarios/<id>.yaml: the timelines the Agent Hub's scenario runner plays
(agenthub/scenario.py, docs/evening-scenario.md 4).

A scene names the agents that lead it; the runner only asks them to act (`POST <base>/sim/scene`)
and never commands a device itself."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ClockTime = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]  # "19:35"
AgentRef = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=64)]
SceneId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=32)]
DAY = 24 * 60


def story_minute(at: str, day: int = 1) -> int:
    """Minutes since 00:00 of day 1 in the story."""
    hours, minutes = at.split(":")
    return (day - 1) * DAY + int(hours) * 60 + int(minutes)


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Scene(_Cfg):
    id: SceneId
    at: ClockTime
    day: Literal[1, 2] = 1
    leads: list[AgentRef] = Field(min_length=1, description="asked to act, in this order")
    wait_for: AgentRef | None = Field(
        default=None, description="the scene waits while this agent's proposal is pending"
    )
    resume_at: ClockTime | None = Field(default=None, description="story time after the decision")
    title: Annotated[str, Field(min_length=1, max_length=40)]
    summary: Annotated[str, Field(min_length=1, max_length=300)]

    @property
    def minute(self) -> int:
        return story_minute(self.at, self.day)


class Scenario(_Cfg):
    id: SceneId
    title: Annotated[str, Field(min_length=1, max_length=40)]
    home: AgentRef = Field(default="root", description="the agent whose exec events are devices")
    speed: Annotated[float, Field(gt=0, le=36000)] = Field(
        default=1200, description="how much faster than real time the clock runs while playing"
    )
    agents: list[AgentRef] = Field(min_length=1, description="the agents the scenes involve")
    scenes: list[Scene] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Scenario:
        ids = [s.id for s in self.scenes]
        if len(set(ids)) != len(ids):
            raise ValueError("scene ids must be unique")
        for scene in self.scenes:
            for agent in [*scene.leads, *([scene.wait_for] if scene.wait_for else [])]:
                if agent not in self.agents:
                    raise ValueError(f"scene {scene.id!r}: {agent!r} is not in agents")
            if scene.resume_at is not None and story_minute(scene.resume_at, scene.day) < (
                scene.minute
            ):
                raise ValueError(f"scene {scene.id!r}: resume_at is before at")
        minutes = [s.minute for s in self.scenes]
        if minutes != sorted(minutes) or len(set(minutes)) != len(minutes):
            raise ValueError("scenes must be in story order, one per time")
        return self
