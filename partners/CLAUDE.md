# Rules for `partners/` (the workout, diet and health cloud agents)

The repo-wide rules are in `../CLAUDE.md`; the scenario contract is `../docs/evening-scenario.md` and the
message rules are `../spec/home-a2a.md`. Change those first, then `config.yaml`, then the code.

- A2A v1.0 only, through `a2a-sdk` 1.2.2 (pinned): `SendMessage`/`GetTask`, `TASK_STATE_*`/`ROLE_*`, a Part
  holds exactly one of text/raw/url/data. Every Home A2A payload is one DataPart whose `data.type` is a
  message of the spec. Cards keep standard fields only; what an agent shares or asks for is a
  `skills[].tags` entry (`external`, `field:`, `context:<agent>.<field>`, `request:<entity id>`).
- Raw records live only in `feeds/evening.yaml`, and only `rules.py` looks at their values. Nothing
  else may read them, send them (A2A, Hub inbox, Collector, LLM prompt) or log them. Shared fields are
  conclusion labels or small integers from `config.yaml`. `tests/test_privacy.py` must keep passing.
- Partner-side device ids live only in `config.yaml`; agents ask the LG Home Agent (`root`) with one
  `device.control` per device, all of a step with the same `request_id` (`<run>-<HHMM>[/<step>]`).
- Decisions are deterministic rules. Text shown to people comes from `messages.py` templates, which
  take only labels; `llm.py` may reword them (Haiku via OpenRouter) and must keep the guard, the
  cache, the 4 s timeout and the fallback. Never log a chat text; never put a value in a log line.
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
