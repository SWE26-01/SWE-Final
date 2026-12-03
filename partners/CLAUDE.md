# Rules for `partners/` (the workout, diet and health cloud agents)

The repo-wide rules are in `../CLAUDE.md`; the scenario contract is `../docs/evening-scenario.md` and the
message rules are `../spec/home-a2a.md`. Change those first, then `config.yaml`, then the code.

- A2A v1.0 only, through `a2a-sdk` 1.2.2 (pinned): `SendMessage`/`GetTask`, `TASK_STATE_*`/`ROLE_*`, a Part
  holds exactly one of text/raw/url/data. Every Home A2A payload is one DataPart whose `data.type` is a
  message of the spec. Cards keep standard fields only; what an agent shares or asks for is a
  `skills[].tags` entry (`external`, `field:`, `context:<agent>.<field>`, `request:<entity id>`).
- The person's raw records live only in `data/<agent>/` (CSV/JSON; copied to a working folder at
  startup and on `/sim/reset`, so the repo files never change). `records.py` reads and writes them,
  `rules.py` turns them into labels, `chat.py` answers the person's Korean chat from them. Only the
  person sees or adds raw records: `records.read`/`records.write` or a TextPart from the Hub with
  this agent's `hub_key`; any other caller gets `FIELD_NOT_ALLOWED`. LG Home Agent may send a
  TextPart itself with the Hub's pass for one chat turn (`turn.…`, checked with the Hub's `POST
  /turns/verify`, caller `tasks.HOME_TURN`): that answer is always for LG Home Agent (audience
  "home", below) and the pass carries nothing else (`UNAUTHORIZED`). The person's chat is answered
  by an LLM with tools (`assistant.py`, since 2026-11-29 at the user's request): their own records
  may go into that one LLM call answering that same person, nothing else. When LG Home Agent asks (A2A `metadata.audience` "home", `codec.audience_of`) the answer goes to it, so it holds conclusions and advice only: the prompt says so and `assistant.without_records` drops every sentence with a record's value (measures, kcal/g, record times and dates); without the LLM it is one fixed line, never the rules' records. Photos the person sends
  with their words (A2A file parts) go into that same LLM call only (`VISION_MODEL`), never stored,
  logged or passed on. Nothing may send them to
  another agent, the Hub inbox, the Collector, a scene's LLM sentence (`llm.py`), or log them. Shared fields are
  conclusion labels or small integers from `config.yaml`. `tests/test_privacy.py` and
  `tests/test_records.py` must keep passing.
- Partner-side device ids live only in `config.yaml`; agents ask the LG Home Agent (`root`) with one
  `device.control` per device, all of a step with the same `request_id` (`<run>-<HHMM>[/<step>]`).
- The evening scenario's decisions are deterministic rules (the same demo every time); the
  person's chat is the LLM's (`assistant.py`), with chat.py's rules only when it is off or fails. Text shown to people comes from `messages.py` templates, which
  take only labels; `llm.py` may reword them (Haiku via OpenRouter) and must keep the guard, the
  cache, the 4 s timeout and the fallback. Never log a chat text; never put a value in a log line, except in the A2A wire log (`wire.py`, read by `../scripts/a2a_log.sh`): it writes the A2A JSON-RPC this agent sends and gets, and LG Home Agent's own messages to it with the answers (`server.BearerAuth`, `wire.inbound`), with text parts, files and records masked and a DataPart reduced to the protocol's keys, so it may show the conclusion labels agents share and device commands, never a photo, a record or a header. A person's words and the answers to LG Home Agent are written only when the Hub's pass check says so (`wire_text`, the Hub's `A2A_WIRE_TEXT`).
- Authentication stays at the HTTP layer (`server.BearerAuth`), before the SDK, so GetTask and
  CancelTask are covered too. The caller's name is the SDK task owner; proposal Tasks are saved under
  `tasks.HUB_CALLER` so only the Hub (with this agent's `hub_key`) can see or continue them.
- Collector events carry only the fields of `services/collector/events.py`, never `message` or a value;
  what an agent exchanges with a person uses `to`/`from` `"user"`.
- Do not call an SDK `Client.close()`: it closes the shared httpx client (`client.A2AClient.forget`).
  `server.build_app` silences the SDK's DEBUG logs, which print whole Tasks.
- Tests never use the network: fake Hub, Collector and LG Home Agent on ephemeral 127.0.0.1 ports,
  a stubbed LLM transport. Run `ruff check . && ruff format --check . && pytest` here.
- Keep repo paths ASCII; put virtualenvs outside the repo.
