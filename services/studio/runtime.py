"""Where a generated agent runs. Studio compiles a request into a runtime-neutral AgentSpec; the
runtime turns that spec into its own files and locks them (harness). Drafts, the AgentSpec and the
Hub do not depend on the runtime, so it can be swapped.

Today there is one runtime: the agents runner (../agents/runner), which runs Studio's agents as
light agents (agent.json + AGENTS.md) without a gateway of their own. On AWS it is the cloud
runtime (RUNNER_MODE=cloud); every agent gets a public address under RUNTIME_PUBLIC_BASE_URL:
`<base>/agents/<id>`, with its Agent Card at `.../.well-known/agent-card.json` and A2A at
`.../a2a/v1`. To run generated agents on another runtime, add a class with the same members to
RUNTIMES and set STUDIO_RUNTIME to its name; nothing else in Studio or the Hub changes.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Protocol

from studio.compile import AgentSpec
from studio.harness import check_agent
from studio.render import render

# The runner's control port on this machine (scripts/run_all.sh); the cloud sets its public address.
DEFAULT_PUBLIC_BASE = "http://127.0.0.1:18700"
CARD_PATH = "/.well-known/agent-card.json"


class Runtime(Protocol):
    name: str

    def build(self, spec: AgentSpec, draft_id: str) -> tuple[dict[str, str], list[str]]:
        """(the agent's files, capability-lock problems). Studio registers and deploys the files
        only when there are no problems and the user approved."""
        ...

    def url(self, spec: AgentSpec) -> str:
        """The agent's public A2A base URL, registered in the Hub (its Agent Card is under it)."""
        ...


class RunnerRuntime:
    name = "runner"

    def __init__(self, public_base: str = DEFAULT_PUBLIC_BASE) -> None:
        self.public_base = public_base.rstrip("/")

    def build(self, spec: AgentSpec, draft_id: str) -> tuple[dict[str, str], list[str]]:
        agent, files = render(spec, draft_id)
        asked = [p.removeprefix("request:") for p in spec.permissions if p.startswith("request:")]
        return files, check_agent(agent, spec.agent_id, asked, files["AGENTS.md"])

    def url(self, spec: AgentSpec) -> str:
        return f"{self.public_base}/agents/{spec.agent_id}"


# "openclaw": the name older .env files give (STUDIO_RUNTIME=openclaw); the runner reads the files.
RUNTIMES: dict[str, type[RunnerRuntime]] = {"runner": RunnerRuntime, "openclaw": RunnerRuntime}


def choose_runtime(env: Mapping[str, str] | None = None) -> Runtime:
    """STUDIO_RUNTIME picks the runtime (default runner); RUNTIME_PUBLIC_BASE_URL is where people
    and other agents reach the agents it runs."""
    env = os.environ if env is None else env
    name = env.get("STUDIO_RUNTIME") or RunnerRuntime.name
    if name not in RUNTIMES:
        raise ValueError(f"STUDIO_RUNTIME={name!r}: choose one of {', '.join(RUNTIMES)}")
    return RUNTIMES[name](env.get("RUNTIME_PUBLIC_BASE_URL") or DEFAULT_PUBLIC_BASE)
