"""Task storage and callers for the a2a-sdk request handler.

Tasks are owned by the caller that created them (the SDK scopes the store by
`ServerCallContext.user.user_name`): a peer can read or continue only its own Tasks. A proposal
Task is created by the agent itself and saved under the Hub's caller name (`HUB_CALLER`), so only
the Hub, calling with this agent's `hub_key`, can continue it with `user.decision`
(spec/home-a2a.md §5). a2a-sdk 1.2.2's DefaultRequestHandler resumes such a Task: it reads the
stored INPUT_REQUIRED Task for that owner and hands it to the executor as `current_task`.
"""

from __future__ import annotations

from collections import OrderedDict

from a2a.auth.user import User
from a2a.server.context import ServerCallContext
from a2a.server.tasks import InMemoryTaskStore, TaskStore
from a2a.types import a2a_pb2
from a2a.types.a2a_pb2 import Task, TaskState

HUB_CALLER = "@hub"  # not a valid agent id, so no agent token can map to it
HOME_TURN = "@root-turn"  # LG Home Agent with the Hub's pass for one chat turn (spec §6)
FINISHED = {
    TaskState.TASK_STATE_COMPLETED,
    TaskState.TASK_STATE_CANCELED,
    TaskState.TASK_STATE_FAILED,
    TaskState.TASK_STATE_REJECTED,
}


class Caller(User):
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


def as_caller(name: str) -> ServerCallContext:
    return ServerCallContext(user=Caller(name))


class PrunedTaskStore(TaskStore):
    """The SDK's in-memory store, forgetting the oldest finished Tasks beyond `keep` per owner
    (every context.* message is a Task; a long-running agent would otherwise keep them all)."""

    def __init__(self, keep: int = 500) -> None:
        self._inner = InMemoryTaskStore()
        self._keep = keep
        self._seen: dict[str, OrderedDict[str, bool]] = {}  # owner -> task id -> finished

    async def save(self, task: Task, context: ServerCallContext) -> None:
        await self._inner.save(task, context)
        seen = self._seen.setdefault(context.user.user_name, OrderedDict())
        seen[task.id] = task.status.state in FINISHED
        extra = len(seen) - self._keep
        for task_id in [t for t, done in seen.items() if done][: max(extra, 0)]:
            await self._inner.delete(task_id, context)
            del seen[task_id]

    async def get(self, task_id: str, context: ServerCallContext) -> Task | None:
        return await self._inner.get(task_id, context)

    async def list(
        self, params: a2a_pb2.ListTasksRequest, context: ServerCallContext
    ) -> a2a_pb2.ListTasksResponse:
        return await self._inner.list(params, context)

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        await self._inner.delete(task_id, context)
        self._seen.get(context.user.user_name, OrderedDict()).pop(task_id, None)
