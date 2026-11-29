"""The Agent Card: standard A2A v1.0 fields only, no extension (spec/home-a2a.md §1).

What the agent shares and asks for is told in the standard `skills[].tags`: `external`,
`field:<name>`, `context:<agent>.<field>` and `request:<entity id>`. The card is not a permission:
the person approves `context:` and `request:` grants when connecting the agent in the Hub.
Two more skills, `<agent>.records.read` and `<agent>.records.write` (tags `records:read` /
`records:write` and the record kinds), let the person read and add their own records, and one
(`diet.recommend`, `workout.recommend`, `health.summary`; config.yaml `recommend`) answers the
person's request for advice in chat. Its examples are what the Hub's router matches a message
against when the person talks to LG Home Agent.

People read the skills in the card's order (the agent's 기능 tab in the screens), so the ones they
use come first: the agent's own (config.yaml `skills`), adding records, advice, reading records;
the skill that shares conclusions with other agents comes last. The Hub and LG Home Agent read the
tags of every skill, whatever the order.
"""

from __future__ import annotations

from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.constants import PROTOCOL_VERSION_1_0

from .codec import MEDIA_TYPE
from .config import Settings

VERSION = "0.2.0"
TEXT = "text/plain"
PHOTOS = ["image/jpeg", "image/png", "image/webp"]  # what a skill that reads photos takes


def card_tags(settings: Settings) -> list[str]:
    conf, config = settings.agent, settings.config
    return [
        "external",
        *(f"field:{name}" for name in conf.fields),
        *(f"context:{read}" for read in conf.reads),
        *(f"request:{config.entity(device)}" for device in conf.requests),
    ]


def build_card(settings: Settings) -> AgentCard:
    conf = settings.agent
    records_read, records_write = record_skills(settings)
    return AgentCard(
        name=settings.agent_id,  # the Hub registers an external agent under its lowercased name
        description=conf.description,
        version=VERSION,
        supported_interfaces=[
            AgentInterface(
                url=f"{settings.public_url}/a2a/v1",
                protocol_binding="JSONRPC",
                protocol_version=PROTOCOL_VERSION_1_0,
            )
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="Bearer", description="The caller's Hub-issued agent token"
                )
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList()})],
        default_input_modes=[MEDIA_TYPE],
        default_output_modes=[MEDIA_TYPE],
        skills=[
            *[
                AgentSkill(
                    id=s.id,
                    name=s.name,
                    description=s.description,
                    tags=["chat"],
                    examples=list(s.examples),
                    input_modes=[TEXT, *PHOTOS] if s.photos else [TEXT],
                    output_modes=[TEXT],
                )
                for s in conf.skills
            ],
            records_write,
            recommend_skill(settings),
            records_read,
            AgentSkill(
                id=conf.skill.id,
                name=conf.skill.name,
                description=conf.skill.description or conf.description,
                tags=card_tags(settings),
                input_modes=[MEDIA_TYPE],
                output_modes=[MEDIA_TYPE],
            ),
        ],
    )


def recommend_skill(settings: Settings) -> AgentSkill:
    """Advice for the person in chat (chat.py `recommend`), from its own records and labels."""
    recommend = settings.agent.recommend
    return AgentSkill(
        id=recommend.id,
        name=recommend.name,
        description=recommend.description,
        tags=["recommend", *settings.agent.records.kinds],
        examples=list(recommend.examples),
        input_modes=[TEXT],
        output_modes=[TEXT],
    )


def record_skills(settings: Settings) -> list[AgentSkill]:
    """The person's own records (spec §3 records.*): read and write, only for that person."""
    agent, records = settings.agent_id, settings.agent.records
    modes = [TEXT, MEDIA_TYPE]
    return [
        AgentSkill(
            id=f"{agent}.records.read",
            name=records.read_name,
            description=records.read,
            tags=["records:read", *records.kinds],
            examples=list(records.read_examples),
            input_modes=modes,
            output_modes=modes,
        ),
        AgentSkill(
            id=f"{agent}.records.write",
            name=records.write_name,
            description=records.write,
            tags=["records:write", *records.kinds],
            examples=list(records.write_examples),
            input_modes=[*modes, *PHOTOS] if records.write_photos else modes,
            output_modes=modes,
        ),
    ]
