"""One message of the phone chat on its way through LG Home Agent (main.py `door_chat`).

Every message goes to LG Home Agent first. The Hub opens a turn for it (the person, their photos)
and gives LG Home Agent its id; while LG Home Agent answers, its door tools (agents/runner
orchestrate.ts) read the A2A cards of the agents this person may use (GET /turns/{id}/cards) and
ask the one that fits (POST /turns/{id}/ask): the Hub carries that A2A call as the person, keeps
the agent's answer for the person and records the steps. The screen asks GET /turns/{id} while it
waits, to say who is talking now. Turns live in memory for a few minutes; nothing of a message is
logged.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

TTL = 300.0  # seconds a turn is kept (a turn's chat ends long before)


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
