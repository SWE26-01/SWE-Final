"""The partner agents: what workout, diet and health do in the evening scenario.

`Partner` holds what all three share: the Hub link, context sharing (spec §3-4), device requests
to the LG Home Agent (`root`), chat messages and proposals for the person (spec §5), the scenario
clock and reset. `Workout`, `Diet` and `Health` add their own rules for the scenes of
docs/evening-scenario.md §4.

Request ids follow `<run>-<HHMM>[/<step>]`: a scene's id is `<run>-<HHMM>` and each step under it
(`share`, `ask`, `announce`, `accept` ...) uses `<run>-<HHMM>/<step>`; every device.control of one
step carries the same id. A peer learns the run and the simulated time from these ids, so only the
leading agent of a scene needs the scenario runner's call.

Each agent also keeps its person's own records (records.py, files in data/<agent>/). Only the
person sees or adds them, through the Hub with this agent's hub_key: as `records.read` /
`records.write` DataParts or as plain Korean chat (chat.py). Other agents get FIELD_NOT_ALLOWED.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from a2a.helpers.proto_helpers import new_text_part
from a2a.types.a2a_pb2 import Message, Role, Task, TaskState, TaskStatus

from . import chat, rules, wire
from .assistant import Assistant
from .client import A2AClient, event_fields
from .codec import data_part
from .config import Action, Settings
from .context import ContextStore, Publisher, iso, result
from .feed import (
    DAY,
    DietFeed,
    HealthFeed,
    WorkoutFeed,
    clock_of,
    day_of,
    load_feed,
    sim_time,
    when_of,
)
from .hub import EventLog, HubError, HubLink
from .llm import Composer
from .records import STAMP, RecordBook, RecordError
from .tasks import HOME_TURN, HUB_CALLER, PrunedTaskStore, as_caller

log = logging.getLogger(__name__)

RUN = re.compile(r"^[a-z0-9]{1,32}$")
REQUEST_ID = re.compile(r"^(?P<run>[a-z0-9]{1,32})-(?:(?P<hhmm>\d{4})|reset)(?:/.*)?$")
USER = "user"  # `to`/`from` of Collector events for what an agent exchanges with the person


class Busy(Exception):
    """A scene or reset is already running in this agent."""


def summary_code(results: list[dict[str, Any]]) -> str:
    """OK if every request was accepted, PARTIAL if some were, else the first refusal."""
    if all(r.get("accepted") for r in results):
        return "OK"
    if any(r.get("accepted") for r in results):
        return "PARTIAL"
    return str(results[0].get("reason_code") or "EXECUTION_FAILED")


def flow_of(request_id: str) -> str:
    return request_id.split("/", 1)[0]


@dataclass
class Proposal:
    name: str  # key in the agent's `proposals` config
    proposal_id: str
    task_id: str
    context_id: str
    run: str | None
    request_id: str
    expires_at: datetime
    status: str = "pending"  # pending | accepted | declined | expired


class Partner:
    """One agent process. Subclasses implement `fields_at`, `lead`, `recommend` and optionally
    `on_update`."""

    ADVICE_TIMEOUT = 3.0  # seconds for a peer's conclusion while the person waits in chat

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.conf = settings.agent
        self.id = settings.agent_id
        self.scenes = settings.config.scenes
        # One client for A2A (it carries A2A-Version), one for the Hub, Collector and LLM
        # (`transport` replaces the latter's, e.g. to stub the LLM in tests).
        # Its A2A requests and answers go to the wire log too, masked (wire.py, scripts/a2a_log.sh).
        ports = {a.port: aid for aid, a in settings.config.agents.items()}
        self.a2a_http = httpx.AsyncClient(
            timeout=settings.a2a_timeout,
            event_hooks=wire.hooks(settings.agent_id, settings.root_url, ports),
        )
        self.http = httpx.AsyncClient(timeout=10.0, transport=transport)
        self.hub = HubLink(settings.hub_url, self.id, self.http)
        self.events = EventLog(settings.collector_url, self.id, self.http, self.hub)
        self.a2a = A2AClient(self.id, self.a2a_http, self.events, settings.a2a_timeout)
        self.llm = Composer(
            enabled=settings.llm,
            api_key=settings.openrouter_key,
            model=settings.llm_model,
            base_url=settings.llm_base_url,
            http=self.http,
            timeout=settings.llm_timeout,
        )
        self.publisher = Publisher(
            self.id,
            settings.config.subject,
            tuple(self.conf.fields),
            settings.config.context_ttl_sec,
        )
        self.store = ContextStore(self.conf.reads)
        self.task_store = PrunedTaskStore()
        self.proposals: dict[str, Proposal] = {}
        self.day1 = settings.config.scenario_date
        self.book = RecordBook(self.id, settings.data_dir, settings.records_dir)
        self.assistant = Assistant(self)  # the person's chat, answered by the LLM with tools
        self.start = min(sim_time(s.at, s.day) for s in self.scenes.values())
        self.run: str | None = None
        self.now = self.start
        self.lock = asyncio.Lock()
        self._background: set[asyncio.Task[None]] = set()
        self.reset_state()

    # --- per agent ---------------------------------------------------------------------------

    @property
    def feed(self) -> Any:
        """This agent's records as the rules read them (rebuilt each time: writes count at once)."""
        return load_feed(self.id, self.book, self.day1)

    @property
    def now_at(self) -> datetime:
        """The simulated clock as a date and time (what a record written now is stamped with)."""
        return when_of(self.now, self.day1)

    def fields_at(self, t: int) -> dict[str, Any]:
        """This agent's conclusions at simulated time `t` (labels and small ints only)."""
        raise NotImplementedError

    async def lead(self, scene: str, request_id: str) -> tuple[bool, str]:
        """Run a scene this agent leads: (finished as designed, summary reason code)."""
        raise NotImplementedError

    async def on_update(self, source: str, data: dict[str, Any], request_id: str) -> None:
        """React to a context.update just accepted from `source`."""

    async def on_accepted(self, proposal: Proposal, request_id: str) -> None:
        """After the devices of an accepted proposal were requested."""

    async def recommend(self, kind: str | None) -> tuple[str, list[dict[str, str]]]:
        """Advice the person asked for in chat (config.yaml `recommend`): (reply, trace). From
        this agent's own records and the conclusions it asks its peers for (`consult`); only for
        that person, never for the LLM or a log. The trace has labels only, never a value."""
        raise NotImplementedError

    async def check_food(self, names: list[str]) -> tuple[str, list[dict[str, str]]]:
        """ "May I eat X?" (diet answers it; the others give their advice)."""
        return await self.recommend(None)

    def step(self, to: str, kind: str, label: str, sender: str | None = None) -> dict[str, str]:
        """One trace step of the advice (the Hub shows it in LG Home Agent's chat)."""
        return {"from": sender or self.id, "to": to, "kind": kind, "label": label}

    async def consult(
        self, peer: str, field_name: str, trace: list[dict[str, str]]
    ) -> tuple[Any, tuple[str, str, str]]:
        """A live context.query for one conclusion the advice needs, within ADVICE_TIMEOUT; else
        what the peer shared before (ContextStore). (value or None, (peer's name, field, asked |
        stored | none)) for `chat.process`; the steps go into `trace`."""
        name = chat.FIELD_NAMES[field_name]
        trace.append(self.step(peer, "a2a", f"context.query: {name}"))
        request_id = f"chat-{uuid.uuid4().hex[:8]}/advice"  # not a scene's id: moves no clock
        try:
            values = await asyncio.wait_for(
                self.ask(peer, [field_name], request_id), self.ADVICE_TIMEOUT
            )
        except TimeoutError:
            values = {}
        display = self.settings.config.agents[peer].display
        value = values.get(field_name)
        if value is not None:
            trace.append(self.step(self.id, "a2a", chat.heard(field_name, value), sender=peer))
            return value, (display, field_name, "asked")
        trace.append(self.step(self.id, "a2a", f"{name}: 답 없음", sender=peer))
        stored = self.store.get(f"{peer}.{field_name}")
        if stored is not None:
            trace.append(self.step(self.id, "context", f"앞서 받은 {name} 사용"))
            return stored, (display, field_name, "stored")
        return None, (display, field_name, "none")

    def reset_state(self) -> None:
        self.publisher.state.clear()
        self.store.clear()
        for p in self.proposals.values():
            if p.status == "pending":
                p.status = "expired"

    # --- lifecycle ---------------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self.hub.ready

    async def connect(self, agent_id: str, token: str, hub_key: str) -> None:
        """The Hub's token handoff (POST /hub/connection)."""
        await self.hub.accept_handoff(agent_id, token, hub_key)
        log.info("connected to the Hub")
        if self.settings.subscribe_on_connect:
            self._spawn(self.subscribe_all())

    def disconnect(self) -> None:
        self.hub.drop()
        for p in self.proposals.values():
            if p.status == "pending":
                p.status = "expired"
        log.info("disconnected from the Hub")

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def settle(self) -> None:
        """Wait for background work (subscriptions after a handoff) and pending events."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)
        await self.events.drain()

    async def close(self) -> None:
        for task in list(self._background):
            task.cancel()
        await self.events.drain(timeout=1.0)
        self.a2a.forget()
        await self.a2a_http.aclose()
        await self.http.aclose()

    # --- clock -------------------------------------------------------------------------------

    def observe(self, request_id: Any) -> None:
        """Follow the run and the simulated time a peer's request id tells."""
        found = REQUEST_ID.match(request_id) if isinstance(request_id, str) else None
        if not found:
            return
        new_run = found["run"] != self.run
        self.run = found["run"]
        if found["hhmm"] is None:
            return
        at = f"{found['hhmm'][:2]}:{found['hhmm'][2:]}"
        days = sorted({s.day for s in self.scenes.values() if s.at == at})
        t = sim_time(at, days[0] if days else day_of(self.now))
        if not days and t < self.now - 12 * 60:
            t += DAY
        self.now = t if new_run else max(self.now, t)

    # --- inbound A2A (the executor calls these) ----------------------------------------------

    async def handle(
        self,
        caller: str,
        data: dict[str, Any] | None,
        text: str | None = None,
        photos: list[str] | None = None,
        audience: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """A new message from an authenticated caller: (result DataPart, reply text or None).
        A message with text and no DataPart is the person's chat, if the Hub sent it or LG Home
        Agent with its pass for that chat turn (`HOME_TURN`); photos may come with it (never
        stored, logged or passed on). `audience` "home" (always for LG Home Agent): the answer
        goes to LG Home Agent, which tells the person, so it carries conclusions and no record."""
        kind = data.get("type") if isinstance(data, dict) else None
        reply = None
        if data is None and text and caller in (HUB_CALLER, HOME_TURN):
            kind = "user.message"
            heard = "home" if caller == HOME_TURN else audience
            answer, reply = await self.chat(text, photos or [], heard)
        elif caller == HOME_TURN:  # the pass carries the person's question and nothing else
            answer = result(False, "UNAUTHORIZED", "a chat turn's pass carries only a TextPart")
        elif not isinstance(kind, str):
            answer = result(False, "BAD_REQUEST", "expected one DataPart with a `type`")
        else:
            answer = await self._handle(caller, kind, data)
        fields = event_fields(data) if isinstance(data, dict) else None
        if kind in ("records.read", "records.write", "user.message") and answer.get("kind"):
            fields = [answer["kind"]]  # the record kind's name, never a value
        self.events.emit(
            dir="in",
            **{"from": {HUB_CALLER: USER, HOME_TURN: "root"}.get(caller, caller)},
            type=kind if isinstance(kind, str) else None,
            request_id=data.get("request_id") if isinstance(data, dict) else None,
            fields=fields,
            accepted=answer.get("accepted"),
            reason_code=answer.get("reason_code"),
        )
        return answer, reply

    async def _handle(self, caller: str, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        on_behalf = ("user.decision", "records.read", "records.write")
        if caller == HUB_CALLER and kind not in on_behalf:
            return result(False, "UNAUTHORIZED", "the Hub key carries only the person's messages")
        if data.get("requester") not in (None, caller):
            return result(False, "UNAUTHORIZED", "requester does not match credentials")
        if kind in ("records.read", "records.write"):
            if caller != HUB_CALLER:  # raw records go only to their person (spec §3)
                return result(False, "FIELD_NOT_ALLOWED", "records are only for their person")
            return self.records(kind, data)
        self.observe(data.get("request_id"))
        fields = data.get("fields", [])
        if kind in ("context.subscribe", "context.query") and not (
            isinstance(fields, list) and all(isinstance(f, str) for f in fields)
        ):
            return result(False, "BAD_REQUEST", "fields must be a list of names")
        if kind == "context.subscribe":
            self.publisher.acl = await self.hub.acl()
            return self.publisher.subscribe(caller, fields)
        if kind == "context.unsubscribe":
            return self.publisher.unsubscribe(caller)
        if kind == "context.query":
            self.publisher.acl = await self.hub.acl()
            return self.publisher.query(caller, fields, self.fields_at(self.now))
        if kind == "context.update":
            if data.get("source") != caller:
                return result(False, "UNAUTHORIZED", "source does not match credentials")
            answer = self.store.accept(data)
            if answer["accepted"]:
                try:
                    await self.on_update(caller, data["data"], str(data.get("request_id") or ""))
                except Exception as e:  # a failed reaction must not refuse the update
                    log.warning("reaction to %s failed: %s", caller, e.__class__.__name__)
            return answer
        if kind == "device.control":
            return result(False, "NOT_OWNER", f"{self.id} owns no devices; ask root")
        if kind == "user.decision":
            if caller != HUB_CALLER:
                return result(False, "UNAUTHORIZED", "only the Hub sends user.decision")
            return result(False, "BAD_REQUEST", "user.decision must continue a proposal Task")
        return result(False, "BAD_REQUEST", f"unknown type {kind}")

    # --- the person's own records (spec §3 records.*) ----------------------------------------

    def records(self, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        """records.read / records.write for the person (the caller is already the Hub)."""
        try:
            if kind == "records.read":
                rows = self.book.read(
                    data.get("kind"), data.get("since"), data.get("limit", 20), self.now_at
                )
                return result(True, "OK", f"{len(rows)} records", kind=data["kind"], records=rows)
            row = self.book.write(data.get("kind"), data.get("record"), self.now_at)
            return result(True, "OK", "saved", kind=data["kind"], record=row)
        except RecordError as e:
            return result(False, "BAD_REQUEST", str(e))

    async def chat(
        self, text: str, photos: list[str] | None = None, audience: str | None = None
    ) -> tuple[dict[str, Any], str]:
        """The person's words (TextPart through the Hub) and their photos, if any. The LLM answers
        with its tools (its own records, the other agents' conclusions over A2A); without it,
        chat.py's rules do (from the words only). For LG Home Agent (`audience` "home") the answer
        holds conclusions only; without the LLM it is one line, never the rules' records."""
        answered = await self.assistant.answer(text, photos or [], audience)
        if answered is None and audience == "home":
            line = (
                f"{self.conf.display}가 지금 답을 정리하지 못했어요. "
                "자세한 건 에이전트 화면에서 물어봐 주세요."
            )
            return result(True, "OK", "chat", trace=[]), line
        if answered is not None:
            reply, trace, home = answered
            # The device changes it asked LG Home Agent for (ids, values, results; no record):
            # the Hub tells LG Home Agent when it closes the conversation.
            extra = {"home": home} if home else {}
            return result(True, "OK", "chat", trace=trace, **extra), reply
        intent = chat.understand(self.id, text, self.now_at, self.book.foods)
        label = chat.KINDS[self.id].get(intent.kind or "")
        if intent.action == "read" and label is not None:
            since = intent.since.strftime(STAMP) if intent.since else None
            rows = self.book.read(intent.kind, since, intent.limit, self.now_at)
            reply = chat.show(intent.kind, rows, intent.since_label, label.label)
            return result(True, "OK", "records", kind=intent.kind, records=rows), reply
        if intent.action == "write" and label is not None:
            if intent.problem:
                return result(
                    False, "BAD_REQUEST", "missing value", kind=intent.kind
                ), intent.problem
            try:
                rows = [self.book.write(intent.kind, r, self.now_at) for r in intent.records]
            except RecordError:
                reply = "그 값은 기록할 수 없어요. 숫자와 단위를 다시 확인해 주세요."
                return result(False, "BAD_REQUEST", "bad value", kind=intent.kind), reply
            answer = result(True, "OK", "saved", kind=intent.kind, records=rows)
            return answer, chat.saved(intent.kind, rows)
        if intent.action == "check":
            reply, trace = await self.check_food(intent.foods)
            return result(True, "OK", "advice", kind="meals", trace=trace), reply
        if intent.action == "recommend":
            reply, trace = await self.recommend(intent.kind)
            extra = {"kind": intent.kind} if intent.kind else {}
            return result(True, "OK", "advice", **extra, trace=trace), reply
        if intent.action == "elsewhere" and intent.kind:
            owner = next(a for a, kinds in chat.KINDS.items() if intent.kind in kinds)
            name = self.settings.config.agents[owner].display
            label = chat.KINDS[owner][intent.kind].label
            reply = (
                f"{label} 이야기는 {name}가 맡고 있어요. 그쪽에 물어봐 주세요."
                if intent.advice
                else f"{label} 기록은 {name}가 가지고 있어요. 그쪽에 물어봐 주세요."
            )
            return result(False, "FIELD_NOT_ALLOWED", "kept by another agent"), reply
        records_conf = self.conf.records
        labels = {
            "agent": self.conf.display,
            "kinds": "·".join(self.book.kinds[k].label for k in records_conf.kinds),
            "read_example": records_conf.read_examples[0],
            "write_example": records_conf.write_examples[0],
            "ask_example": self.conf.recommend.examples[0],
        }
        reply = await self.llm.compose("chat.help", labels, self.conf.display)
        return result(True, "OK", "help"), reply

    async def decide(
        self, caller: str, task: Task, data: dict[str, Any] | None
    ) -> tuple[dict[str, Any], TaskState | None]:
        """A message continuing a stored Task: only the Hub's user.decision on a proposal.
        Returns the result and the Task's final state (None: keep waiting for input)."""
        proposal = next((p for p in self.proposals.values() if p.task_id == task.id), None)
        if caller != HUB_CALLER or proposal is None:
            return result(False, "UNAUTHORIZED", "not a proposal of this caller"), None
        decision = data.get("decision") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or data.get("type") != "user.decision"
            or data.get("proposal_id") != proposal.proposal_id
            or decision not in ("accept", "decline")
        ):
            return result(False, "BAD_REQUEST", "expected user.decision for this proposal"), None
        labels: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        if proposal.status != "pending" or datetime.now(UTC) >= proposal.expires_at:
            proposal.status = step = "expired"
            code, key, state = "EXPIRED", "decision.expired", TaskState.TASK_STATE_CANCELED
        elif decision == "decline":
            proposal.status, step = "declined", "decline"
            code, key, state = "DECLINED", "decision.declined", TaskState.TASK_STATE_COMPLETED
        else:
            proposal.status, step = "accepted", "accept"
            request_id = f"{proposal.request_id}/{step}"
            actions = self.conf.steps[self.conf.proposals[proposal.name].step]
            results = await self.control(actions, request_id)
            code, key, state = (
                summary_code(results),
                f"{proposal.name}.result",
                TaskState.TASK_STATE_COMPLETED,
            )
            labels, extra = {"reason_code": code}, {"results": results}
            await self.on_accepted(proposal, request_id)
        message = await self.llm.compose(key, labels, self.conf.display)
        # As the plugin aggregates several requests: accepted only if every device request was.
        answer = result(code == "OK", code, message, **extra)
        self.events.emit(
            dir="in",
            **{"from": USER},
            type="user.decision",
            request_id=f"{proposal.request_id}/{step}",
            accepted=answer["accepted"],
            reason_code=code,
        )
        return answer, state

    # --- outbound ----------------------------------------------------------------------------

    async def peer_url(self, peer: str) -> str | None:
        if peer == "root":
            return self.settings.root_url
        return self.settings.peers.get(peer) or (await self.hub.peers()).get(peer)

    async def send(self, peer: str, data: dict[str, Any]) -> dict[str, Any]:
        return await self.a2a.send(peer, await self.peer_url(peer), self.hub.token, data)

    async def ask(self, peer: str, fields: list[str], request_id: str) -> dict[str, Any]:
        """context.query: the peer's current conclusions for `fields` that I may read."""
        answer = await self.send(
            peer,
            {
                "type": "context.query",
                "requester": self.id,
                "subject": self.settings.config.subject,
                "fields": fields,
                "request_id": request_id,
            },
        )
        values = answer.get("values") if isinstance(answer.get("values"), dict) else {}
        self.store.put(peer, values, answer.get("expires_at"))
        return values

    async def share(self, values: dict[str, Any], request_id: str) -> None:
        """context.update to each subscriber: the changed fields it was granted."""
        self.publisher.acl = await self.hub.acl()
        changes = self.publisher.changes(values)
        if not changes:
            return
        for peer, update in self.publisher.publish(changes).items():
            await self.send(peer, {**update, "requester": self.id, "request_id": request_id})

    async def subscribe_all(self, request_id: str | None = None) -> None:
        """context.subscribe to every agent whose fields this agent reads."""
        wanted: dict[str, list[str]] = {}
        for read in self.conf.reads:
            owner, _, field_name = read.partition(".")
            wanted.setdefault(owner, []).append(field_name)
        for owner, fields in sorted(wanted.items()):
            data = {
                "type": "context.subscribe",
                "requester": self.id,
                "subject": self.settings.config.subject,
                "fields": fields,
            }
            if request_id:
                data["request_id"] = request_id
            await self.send(owner, data)

    async def control(self, actions: str | tuple[Action, ...], request_id: str) -> list[dict]:
        """One device.control per device to root, all with the same request id."""
        if isinstance(actions, str):
            actions = self.conf.steps[actions]
        results = []
        for a in actions:
            action: dict[str, Any] = {
                "device": self.settings.config.entity(a.device),
                "command": a.command,
            }
            if a.value is not None:
                action["value"] = a.value
            answer = await self.send(
                "root",
                {
                    "type": "device.control",
                    "request_id": request_id,
                    "requester": self.id,
                    "target": "root",
                    "action": action,
                },
            )
            results.append(
                {
                    "device": action["device"],
                    "accepted": bool(answer.get("accepted")),
                    "reason_code": answer.get("reason_code"),
                }
            )
        return results

    async def notify(self, key: str, labels: dict[str, Any], request_id: str) -> bool:
        """A chat message for the person (Hub inbox), worded from conclusion labels."""
        text = await self.llm.compose(key, labels, self.conf.display)
        item = {
            "text": text,
            "run": self.run,
            "clock": clock_of(self.now),
            "request_id": request_id,
        }
        try:
            await self.hub.post_inbox(item)
        except HubError as e:
            log.warning("inbox: %s", e)
            return False
        self.events.emit(dir="out", to=USER, type="user.message", request_id=request_id)
        return True

    async def propose(self, name: str, key: str, labels: dict[str, Any], request_id: str) -> bool:
        """Spec §5: a Task waiting in INPUT_REQUIRED, then the proposal in the Hub inbox."""
        text_conf = self.conf.proposals[name]
        text = await self.llm.compose(key, labels, self.conf.display)
        expires = datetime.now(UTC) + timedelta(seconds=self.settings.config.proposal_ttl_sec)
        proposal = Proposal(
            name=name,
            proposal_id=uuid.uuid4().hex,
            task_id=str(uuid.uuid4()),
            context_id=str(uuid.uuid4()),
            run=self.run,
            request_id=request_id,
            expires_at=expires,
        )
        offer = {
            "type": "user.proposal",
            "proposal_id": proposal.proposal_id,
            "title": text_conf.title,
            "steps": list(text_conf.steps),
            "request_id": request_id,
            "run": self.run,
            "clock": clock_of(self.now),
            "expires_at": iso(expires),
        }
        status = TaskStatus(
            state=TaskState.TASK_STATE_INPUT_REQUIRED,
            message=Message(
                message_id=str(uuid.uuid4()),
                role=Role.ROLE_AGENT,
                task_id=proposal.task_id,
                context_id=proposal.context_id,
                parts=[new_text_part(text), data_part(offer)],
            ),
        )
        status.timestamp.FromDatetime(datetime.now(UTC))
        task = Task(id=proposal.task_id, context_id=proposal.context_id, status=status)
        await self.task_store.save(task, as_caller(HUB_CALLER))
        self.proposals[proposal.proposal_id] = proposal
        item = {
            "text": text,
            "run": self.run,
            "clock": clock_of(self.now),
            "request_id": request_id,
            "proposal": {
                "proposal_id": proposal.proposal_id,
                "title": text_conf.title,
                "steps": list(text_conf.steps),
                "task_id": proposal.task_id,
                "context_id": proposal.context_id,
                "expires_at": iso(expires),
            },
        }
        try:
            await self.hub.post_inbox(item)
        except HubError as e:
            log.warning("inbox: %s", e)
            proposal.status = "expired"
            return False
        self.events.emit(
            dir="out", to=USER, type="user.proposal", request_id=f"{request_id}/propose"
        )
        return True

    # --- the scenario runner (/sim/*) --------------------------------------------------------

    async def reset(self, run: str) -> dict[str, Any]:
        if self.lock.locked():
            raise Busy
        async with self.lock:
            self.run, self.now = run, self.start
            self.reset_state()
            self.book.reset()  # records written during the last run are forgotten
            request_id = f"{run}-reset/{self.id}"
            results = await self.control(self.conf.reset, request_id)
            await self.subscribe_all(request_id)
            code = summary_code(results)
            self.events.emit(
                dir="rule",
                request_id=request_id,
                rule="reset",
                accepted=code == "OK",
                reason_code=code,
            )
            await self.events.drain()
        return {"ok": code == "OK", "request_id": f"{run}-reset", "reason_code": code}

    async def scene(self, run: str, scene: str, clock: str | None) -> dict[str, Any]:
        conf = self.scenes[scene]
        t = sim_time(clock or conf.at, conf.day)
        self.run, self.now = run, t
        request_id = f"{run}-{clock_of(t).replace(':', '')}"
        if self.id not in conf.agents:
            return {"ok": True, "request_id": None, "led": False}
        if self.lock.locked():
            raise Busy
        async with self.lock:
            try:
                ok, code = await self.lead(scene, request_id)
            except Exception as e:  # report, do not crash the runner's call
                log.warning("scene %s failed: %s", scene, e.__class__.__name__)
                ok, code = False, "EXECUTION_FAILED"
            self.events.emit(
                dir="rule",
                request_id=request_id,
                rule=f"scene={scene}",
                accepted=ok,
                reason_code=code,
            )
            await self.events.drain()
        return {"ok": ok, "request_id": request_id, "reason_code": code, "led": True}


# --- the three agents --------------------------------------------------------------------------


class Diet(Partner):
    """Meal log -> meal_balance, minutes_since_meal. Asks root for living_announcement."""

    feed: DietFeed

    def fields_at(self, t: int) -> dict[str, Any]:
        return rules.diet_fields(self.feed, t)

    async def recommend(self, kind: str | None) -> tuple[str, list[dict[str, str]]]:
        """The next meal from the food table: today's meals so far, the health agent's
        glucose_trend (asked now over A2A), and the time of day."""
        trace: list[dict[str, str]] = []
        trend, how = await self.consult("health", "glucose_trend", trace)
        now = self.now_at
        today = self.book.read("meals", now.strftime("%Y-%m-%d"), 200, now)
        trace.append(self.step(self.id, "records", "오늘 식사 기록 확인"))
        trace.append(self.step(self.id, "rule", "음식표에서 규칙으로 메뉴 고름"))
        text = chat.menu(self.book.foods, today, now, trend)
        return f"{text}\n{chat.process([how], '오늘 식사 기록')}", trace

    async def check_food(self, names: list[str]) -> tuple[str, list[dict[str, str]]]:
        """Whether the food the person names suits now: the food table, today's meals and the
        health agent's glucose_trend (asked now over A2A)."""
        trace: list[dict[str, str]] = []
        trend, how = await self.consult("health", "glucose_trend", trace)
        now = self.now_at
        today = self.book.read("meals", now.strftime("%Y-%m-%d"), 200, now)
        trace.append(self.step(self.id, "records", "오늘 식사 기록 확인"))
        trace.append(self.step(self.id, "rule", "음식표와 오늘 식사로 먹어도 될지 판단"))
        text = chat.verdict(names, self.book.foods, today, now, trend)
        return f"{text}\n{chat.process([how], '오늘 식사 기록')}", trace

    async def lead(self, scene: str, request_id: str) -> tuple[bool, str]:
        if scene == "meal":
            return await self._meal(request_id)
        if scene == "morning":
            return await self._morning(request_id)
        return True, "OK"

    async def _meal(self, rid: str) -> tuple[bool, str]:
        values = self.fields_at(self.now)
        await self.share(values, f"{rid}/share")  # health answers with glucose_trend
        trend = self.store.get("health.glucose_trend")
        if trend is None:  # no update came back: ask the agent that knows
            trend = (await self.ask("health", ["glucose_trend"], f"{rid}/ask")).get("glucose_trend")
        code, announcement = "OK", "none"
        if values["meal_balance"] == "carb_heavy":
            code = summary_code(await self.control("meal_warning", f"{rid}/announce"))
            announcement = "played" if code == "OK" else "refused"
        labels = {
            "meal_balance": values["meal_balance"],
            "glucose_trend": trend,
            "announcement": announcement,
        }
        return await self.notify("meal.notice", labels, rid), code

    async def _morning(self, rid: str) -> tuple[bool, str]:
        breakfast = rules.meal_balance(self.feed.breakfast_plan)
        code = summary_code(await self.control("morning_tip", f"{rid}/announce"))
        # Refused (the bedroom is still in sleep mode): the chat message says it instead.
        labels = {"breakfast": breakfast, "announcement": "played" if code == "OK" else "refused"}
        return await self.notify("morning.diet", labels, rid), code


class Health(Partner):
    """Heart rate, sleep, stress, glucose -> glucose_trend, heart_rate_zone, body_state, stress."""

    BREATHING_MIN = 10

    feed: HealthFeed

    def session(self) -> str | None:
        return self.store.get("workout.session_state")

    def fields_at(self, t: int) -> dict[str, Any]:
        return rules.health_fields(self.feed, t, self.session())

    async def recommend(self, kind: str | None) -> tuple[str, list[dict[str, str]]]:
        """The latest readings up to the scenario clock with the trend labels: its own records
        only (it asks nobody)."""
        latest = {
            k: next(iter(self.book.read(k, None, 1, self.now_at)), None)
            for k in ("glucose", "heart_rate", "stress", "sleep")
        }
        trace = [
            self.step(self.id, "records", "최근 혈당·심박·스트레스·수면 기록 확인"),
            self.step(self.id, "rule", "규칙으로 추세와 몸 상태 판단"),
        ]
        text = chat.health_summary(kind, latest, self.fields_at(self.now))
        body, disclaimer = text.rsplit("\n", 1)
        return f"{body}\n{chat.process([], '건강 에이전트가 가진 기록')}\n{disclaimer}", trace

    async def on_update(self, source: str, data: dict[str, Any], request_id: str) -> None:
        if source == "diet" and "meal_balance" in data and request_id:
            # A meal changes what the body data means: share the new conclusions now.
            await self.share(self.fields_at(self.now), f"{flow_of(request_id)}/share")

    async def lead(self, scene: str, request_id: str) -> tuple[bool, str]:
        if scene == "pace":
            values = self.fields_at(self.now)
            await self.share(values, f"{request_id}/share")  # workout adjusts the pace
            labels = {"heart_rate_zone": values["heart_rate_zone"]}
            return await self.notify("pace.notice", labels, request_id), "OK"
        if scene == "relax":
            asked = await self.ask("workout", ["session_state"], f"{request_id}/ask")
            session = asked.get("session_state") or self.session()
            values = rules.health_fields(self.feed, self.now, session)
            await self.share(values, f"{request_id}/share")
            if not rules.needs_breathing_break(values["stress"], session):
                return True, "OK"
            labels = {
                "stress": values["stress"],
                "session_state": session,
                "guide_min": self.BREATHING_MIN,
            }
            return await self.propose("relax", "relax.proposal", labels, request_id), "OK"
        if scene == "bedtime":
            code = summary_code(await self.control("bedtime", f"{request_id}/bedtime"))
            temperature = next(
                a.value for a in self.conf.steps["bedtime"] if a.device == "bedroom_ac_temperature"
            )
            labels = {"reason_code": code, "ac_temperature": temperature}
            return await self.notify("bedtime.notice", labels, request_id), code
        return True, "OK"


class Workout(Partner):
    """InBody, history, today's plan -> plan_today, session_state. Sets up the living room."""

    WALK_MIN = 20

    feed: WorkoutFeed

    def reset_state(self) -> None:
        super().reset_state()
        self.plan = str(self.conf.initial.get("plan_today", "strength_40"))
        self.session = str(self.conf.initial.get("session_state", "idle"))
        self.session_since: int | None = None

    def session_now(self) -> str:
        return rules.session_state_at(self.session, self.session_since, self.now)

    def fields_at(self, t: int) -> dict[str, Any]:
        return {
            "plan_today": self.plan,
            "session_state": rules.session_state_at(self.session, self.session_since, t),
        }

    async def recommend(self, kind: str | None) -> tuple[str, list[dict[str, str]]]:
        """Today's plan, the session in progress, the health agent's body_state and the diet
        agent's minutes_since_meal (both asked now over A2A)."""
        trace: list[dict[str, str]] = []
        body, body_how = await self.consult("health", "body_state", trace)
        minutes, meal_how = await self.consult("diet", "minutes_since_meal", trace)
        trace.append(self.step(self.id, "records", "오늘 운동 계획 확인"))
        trace.append(self.step(self.id, "rule", "몸 상태를 계획보다 먼저 보는 규칙으로 고름"))
        feed = self.feed
        text = chat.workout_advice(
            self.plan,
            self.session_now(),
            body,
            feed.today,
            feed.next_slot,
            self.now,
            self.WALK_MIN,
            rules.STRETCH_MIN,
            minutes,
        )
        return f"{text}\n{chat.process([body_how, meal_how], '오늘 운동 계획')}", trace

    async def on_update(self, source: str, data: dict[str, Any], request_id: str) -> None:
        if (
            source == "health"
            and data.get("heart_rate_zone") == "above_target"
            and self.session_now() == "walking"
            and request_id
        ):
            await self.control("pace", f"{flow_of(request_id)}/pace")  # slower video, calmer music

    async def on_accepted(self, proposal: Proposal, request_id: str) -> None:
        if proposal.name == "walk":
            self.session, self.session_since = "walking", self.now
            await self.share(self.fields_at(self.now), f"{flow_of(request_id)}/share")

    async def lead(self, scene: str, request_id: str) -> tuple[bool, str]:
        if scene == "plan":
            return await self._plan(request_id)
        if scene == "stretch":
            if self.session_now() != "walking":  # the walk was declined: nothing to switch
                return True, "OK"
            code = summary_code(await self.control("stretch", f"{request_id}/stretch"))
            if self.session_since is not None:  # the walk is over: it goes into the person's log
                walk = {"time": when_of(self.session_since, self.day1).strftime(STAMP)}
                walk |= {"kind": "walk", "minutes": self.WALK_MIN, "note": "식후 걷기"}
                self.book.write("workouts", walk, self.now_at)
            self.session, self.session_since = "stretching", self.now
            await self.share(self.fields_at(self.now), f"{request_id}/share")
            return True, code
        if scene == "morning":
            asked = await self.ask("health", ["body_state"], f"{request_id}/ask")
            slot = self.feed.next_slot
            labels = {
                "body_state": asked.get("body_state"),
                "plan": slot.kind,
                "minutes": slot.minutes,
                "at": clock_of(slot.t),
            }
            return await self.notify("morning.workout", labels, request_id), "OK"
        return True, "OK"

    async def _plan(self, rid: str) -> tuple[bool, str]:
        body = (await self.ask("health", ["body_state", "heart_rate_zone"], f"{rid}/ask")).get(
            "body_state"
        )
        minutes = (await self.ask("diet", ["minutes_since_meal"], f"{rid}/ask")).get(
            "minutes_since_meal"
        )
        self.plan = rules.plan_for(body)
        await self.share(self.fields_at(self.now), f"{rid}/share")
        if self.plan == "strength_40":
            labels = {"plan_today": self.plan, "minutes": self.feed.today.minutes}
            return await self.notify("plan.keep", labels, rid), "OK"
        slot = self.feed.next_slot
        labels = {
            "body_state": body,
            "minutes_since_meal": minutes,
            "plan_today": self.plan,
            "walk_min": self.WALK_MIN,
            "stretch_min": rules.STRETCH_MIN,
            "strength_at": clock_of(slot.t),
            "strength_min": slot.minutes,
        }
        return await self.propose("walk", "plan.proposal", labels, rid), "OK"


AGENTS: dict[str, type[Partner]] = {"workout": Workout, "diet": Diet, "health": Health}


def make_partner(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> Partner:
    return AGENTS[settings.agent_id](settings, transport)
