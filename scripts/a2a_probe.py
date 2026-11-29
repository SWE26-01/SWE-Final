"""Standard a2a-sdk client for the LG Home Agent (interop check + negative tests).

  python scripts/a2a_probe.py cards
  python scripts/a2a_probe.py send root <as-agent|bad> '<json DataPart>' [expected reason_code]

<as-agent> picks AGENT_TOKEN_<AS> from the environment (.env); A2A_TOKEN, when set, is sent instead
(a Hub-issued token, e.g. a stand-in agent's in scripts/scenario.sh --evening); "bad" sends a bogus
token. With an expected reason_code the exit status is 1 when the answer has another one; `cards`
exits 1 when a card cannot be read.
"""

import asyncio
import json
import os
import sys
import uuid

import httpx
from a2a.client import ClientConfig, create_client
from a2a.client.card_resolver import A2ACardResolver
from a2a.types import Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict, ParseDict

PORTS = {"root": 19040}
url = lambda agent: f"http://127.0.0.1:{PORTS[agent]}/plugins/a2a"


async def cards() -> int:
    down = 0
    async with httpx.AsyncClient() as http:
        for agent in PORTS:
            try:
                card = await A2ACardResolver(http, url(agent)).get_agent_card()
            except Exception as e:  # noqa: BLE001 - report and continue
                print(f"{agent:12} DOWN ({e.__class__.__name__})")
                down += 1
                continue
            # Standard card only: role, space, devices and fields are skill tags.
            tags = list(dict.fromkeys(t for s in card.skills for t in s.tags))
            extensions = len(card.capabilities.extensions)
            print(f"{agent:12} {card.name!r} {card.supported_interfaces[0].url}  extensions={extensions}  {json.dumps(tags, ensure_ascii=False)}")
    return 1 if down else 0


async def send(target: str, as_agent: str, data: dict, expect: str | None = None) -> int:
    if as_agent == "bad":
        token = "bad-token"
    else:
        token = os.environ.get("A2A_TOKEN") or os.environ[f"AGENT_TOKEN_{as_agent.upper()}"]
    data.setdefault("requester", as_agent)
    code = None
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        client = await create_client(url(target), client_config=ClientConfig(streaming=False, httpx_client=http))
        msg = Message(message_id=str(uuid.uuid4()), role=Role.ROLE_USER, parts=[ParseDict({"data": data}, Part())])
        async for resp in client.send_message(SendMessageRequest(message=msg)):
            task = MessageToDict(resp).get("task", {})
            result = task.get("artifacts", [{}])[0].get("parts", [{}])[0].get("data")
            code = (result or {}).get("reason_code")
            print(task.get("status", {}).get("state"), json.dumps(result, ensure_ascii=False, indent=2))
    if expect and code != expect:
        print(f"expected {expect}, got {code}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or ["cards"]
    if cmd == "cards":
        sys.exit(asyncio.run(cards()))
    sys.exit(asyncio.run(send(args[0], args[1], json.loads(args[2]), args[3] if len(args) > 3 else None)))
