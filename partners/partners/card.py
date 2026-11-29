"""The Agent Card: standard A2A v1.0 fields only, no extension (spec/home-a2a.md §1).

What the agent shares and asks for is told in the standard `skills[].tags`: `external`,
`field:<name>`, `context:<agent>.<field>` and `request:<entity id>`. The card is not a permission:
the person approves `context:` and `request:` grants when connecting the agent in the Hub.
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

VERSION = "0.1.0"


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
            AgentSkill(
                id=conf.skill.id,
                name=conf.skill.name,
                description=conf.description,
                tags=card_tags(settings),
                input_modes=[MEDIA_TYPE],
                output_modes=[MEDIA_TYPE],
            )
        ],
    )
