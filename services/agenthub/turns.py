"""One message of the phone chat on its way through LG Home Agent (main.py `door_chat`).

Every message goes to LG Home Agent first. The Hub opens a turn for it (the person, their photos)
and gives LG Home Agent its id; while LG Home Agent answers, its door tools (agents/runner
orchestrate.ts) read the A2A cards of the agents this person may use (GET /turns/{id}/cards) and
ask the one that fits. A cloud agent asked for the home gets the A2A call from LG Home Agent
itself: the Hub gives it a pass for that one agent and this turn (POST /turns/{id}/pass), the agent
checks the pass (POST /turns/verify) and LG Home Agent says what came of it (POST
/turns/{id}/answered). Any other ask the Hub carries as the person (POST /turns/{id}/ask) and keeps
the agent's answer for the person. The Hub records the steps either way. The screen asks GET
/turns/{id} while it waits, to say who is talking now. Turns and their passes live in memory for a
few minutes; nothing of a message is logged, and a pass only as its sha256.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

TTL = 300.0  # seconds a turn is kept (a turn's chat ends long before)
PASS_PREFIX = "turn."  # a pass is never a Hub-issued token ("." is not in their alphabet)

# One line per step of a turn, for scripts/a2a_log.sh: who to whom, the kind and the step's short
# label (never a message, a photo or a value). Its handler is set where the Hub runs (main.build).
a2a_log = logging.getLogger("agenthub.a2a")


def loggable(label: str) -> str:
    """A step's label as a log may hold it: a query names the conclusion it asks for; an answer's
    label ("몸 상태: 무리하지 않기") loses its value ("몸 상태 답함")."""
    if label.startswith("context.query") or ":" not in label:
        return label
    return f"{label.split(':', 1)[0].strip()} 답함"


def log_step(turn_id: str, sender: str, to: str, kind: str, label: str) -> None:
    a2a_log.info(
        "A2A turn=%s from=%s to=%s kind=%s | %s", turn_id[:8], sender, to, kind, loggable(label)
    )


@dataclass
class Turn:
    id: str
    user: str  # the person's id (who.id)
    caller: Any  # the person (homeconfig Caller), for what they may see and connect
    images: list[str] = field(default_factory=list)
    opened: float = field(default_factory=time.monotonic)
    steps: list[Any] = field(default_factory=list)  # TraceStep: how the answer came about
    consulted: list[dict[str, Any]] = field(default_factory=list)  # agents' answers, in order
    connected: list[Any] = field(default_factory=list)  # ConnectedAgent: connected for this turn
    stage: dict[str, str] = field(default_factory=lambda: {"stage": "home"})
    passes: dict[str, str] = field(default_factory=dict)  # sha256 of a pass -> the agent it is for

    def add(self, *steps: Any) -> None:
        """Record steps (TraceStep) of how the answer came about, and log each (labels only)."""
        for s in steps:
            self.steps.append(s)
            log_step(self.id, s.from_, s.to, s.kind, s.label)


class Turns:
    def __init__(self, clock: Any = time.monotonic) -> None:
        self._turns: dict[str, Turn] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def open(self, turn_id: str, caller: Any, images: list[str]) -> Turn:
        now = self._clock()
        with self._lock:
            for k in [k for k, t in self._turns.items() if now - t.opened > TTL]:
                del self._turns[k]
            turn = Turn(turn_id, caller.id, caller, list(images), opened=now)
            self._turns[turn_id] = turn
            return turn

    def get(self, turn_id: str) -> Turn | None:
        with self._lock:
            turn = self._turns.get(turn_id)
            if turn is not None and self._clock() - turn.opened > TTL:
                del self._turns[turn_id]
                return None
            return turn

    def close(self, turn_id: str) -> None:
        with self._lock:
            self._turns.pop(turn_id, None)

    def grant(self, turn: Turn, agent_id: str) -> str:
        """A pass for LG Home Agent to send this turn's A2A message to `agent_id` itself. It names
        LG Home Agent to that agent only, for as long as the turn lasts; it is no connection token,
        so the Gateway and every other agent refuse it. Only its sha256 is kept."""
        token = PASS_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            turn.passes[_digest(token)] = agent_id
        return token

    def passed(self, token: str, agent_id: str) -> Turn | None:
        """The open turn whose pass this is, when `agent_id` is the agent it was given for."""
        digest = _digest(token)
        with self._lock:
            for turn in self._turns.values():
                if turn.passes.get(digest) == agent_id and self._clock() - turn.opened <= TTL:
                    return turn
        return None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
