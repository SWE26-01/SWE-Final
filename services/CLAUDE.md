# Rules for `services/` (Device Gateway, Event Collector, Agent Hub, Studio)

The repo-wide rules are in `../CLAUDE.md`. These apply when changing `services/`.

- Agent IDs: the home has one platform agent, `root` (LG Home Agent, `config/agents.yaml`), the owner
  of every device; all other agents are Hub-connected (the cloud agents `workout`, `diet`, `health`
  of `../partners`, the agents made in Studio and the open-source A2A agents) and get Hub-issued
  tokens. Device IDs (Home Assistant entity id format) follow `../docs/evening-scenario.md` 2. A
  device change touches `config/devices.yaml`, LG Home Agent's `owned` list
  (`../agents/internal/root/openclaw.json5`) and its `AGENTS.md` table together, and the cloud
  agents' `../partners/config.yaml` when they ask for it.
- Read config only through `homeconfig.load_config()`. Tokens are never written in `config/`; each
  entry names an environment variable (the root `.env`).
- The Gateway keeps the virtual home itself (`gateway/home.py`): every device of `config/devices.yaml`,
  in memory, starting in its initial state. There is no Home Assistant. It changes a device only when
  every target entity is owned by the calling agent and the service is in `SERVICES`
  (`gateway/main.py`); everything else is refused before anything changes. Never add a bypass.
- With `GATEWAY_HUB_URL` the Agent Hub is in charge (`common/hublink.py`): Hub-issued tokens are
  verified there and the owner of a device is the agent connected as its owner now (Hub
  `GET /ownership`). If the Hub cannot be reached, commands are refused; never fall back to
  `devices.yaml` owners. The Collector (`COLLECTOR_HUB_URL`) accepts and watches the same agents.
  Both ask the Hub with the `runtime` service token, which must never register agents.
- The Event Collector stores only the fields of `collector/events.py`; unknown fields are dropped.
  Never add a free-form data field: context values (calendar titles, GPS) must not reach the log.
- After changing `collector/events.py`, `collector/flows.py` or `gateway/stream.py`, run
  `python scripts/export_schemas.py` and commit `contracts/`.
- Every service runs from the root `docker-compose.yml` locally (image built from `Dockerfile` here)
  and as ECS services on AWS (`../infra/aws/services.json`: core = Hub + Studio + Collector, home =
  runner + Gateway).
- Service modules that declare FastAPI routes with `common.auth` types must not use
  `from __future__ import annotations` (FastAPI reads those annotations at runtime).
- Agent Hub (`agenthub/`): every device has one owner among active connections; `POST /connections`
  refuses a device another connected agent holds, except that a Studio agent takes just the devices
  it asks for from LG Home Agent (audit `handover`; they go back when it leaves). At startup
  `agenthub/reconcile.py` brings platform agents and their connections in line with config.
  Store only the sha256 of a Hub-issued token and show the token once. Platform agents
  (config/agents.yaml) can be disconnected, never removed.
  Studio agents run in the runtime at `HUB_LAUNCHER_URL` (`../agents/runner`, on AWS the cloud
  runtime; `agenthub/runtime_client.py`): the Hub deploys an agent when Studio registers it with
  its files (`POST /deploy`), hands the token, the person's settings and the connection id on
  connect (`POST /launch`), stops it on disconnect and removes it with the agent. A runtime
  failure never undoes the Hub's decision; it is reported (`deploy`, `launch`). Per-install
  settings (`agenthub/settings.py`) are sealed with a key from `HUB_SECRET` and reported only as
  `settings_status` (`saved`); a Google login (`agenthub/oauth.py`) keeps its refresh token in the
  Hub and agents borrow access tokens with their own Hub token. People talk to connected agents
  only through `POST /agents/{id}/chat` (`agenthub/chat.py`: root via `HUB_HOME_RUNNER_URL`,
  Studio agents via their runtime, external agents over A2A v1.0); chat text is never stored or
  logged by the Hub. A chat may carry up to 3 photos (`images`, data: URLs the screens shrank):
  they go only to the agent that answers (the runner's `/chat` body, or A2A file parts with
  `raw` and `mediaType`), never stored or logged; the router learns only how many there are. `POST /agents/root/chat` goes to LG Home Agent first (main.py `door_chat`, a turn in
  `agenthub/turns.py`): LG Home Agent reads the A2A cards of the agents this person may use
  (`GET /turns/{id}/cards`) and asks the one that fits (LG Home Agent's token only); the Hub
  connects that agent for the person with its `context:` grants only, never `request:`/`device:`.
  A cloud agent (partner) gets the A2A SendMessage from LG Home Agent itself: `POST
  /turns/{id}/pass` gives LG Home Agent the agent's A2A address and a pass for that agent and turn
  (`turns.grant`: only its sha256 in memory, never logged, never a Hub-issued token, so
  `/tokens/verify` and the Gateway refuse it); the agent checks it with `POST /turns/verify`
  (its own Hub token; a pass names LG Home Agent only to the agent it was given for, while the
  turn is open), answers LG Home Agent with A2A `metadata.audience` "home" (conclusions, no
  record value), and LG Home Agent reports what came of it (`POST /turns/{id}/answered`: answered,
  the agent's steps, the device changes; never the answer). LG Home Agent combines the answers
  into its one answer. When LG Home Agent asks `for_person` (the person wants to see their own
  records), and for every other agent, the Hub carries the ask as the person (`POST
  /turns/{id}/ask`, words and photos): the answer goes to the person as it is (`consulted`) and LG
  Home Agent gets only whether it answered. Either way it gets the device changes the agent asked
  for (`home`). Every step of
  a turn is logged as one `A2A turn=...` line (`turns.log_step`: ids, kind, label, an answer's
  label without its value; never a message) for `../scripts/a2a_log.sh`; only that logger has a
  handler (`main._a2a_lines`). The same logger writes the A2A wire log (`agenthub/wire.py`): the JSON that went over the wire in a phone chat (the person's message to LG Home Agent's runner, the door's cards and asks, the A2A JSON-RPC to each agent and its Task), with people's words, answers, photos and records masked and a DataPart reduced to the protocol's keys; it may show shared conclusion labels and device commands, never a header. Only for the accounts in `A2A_WIRE_TEXT` (login ids, or `*` for every account: the demo shows the conversation) the words and answers are written as they were (`wire.reveals`); photos and records stay masked for everyone. The screen asks `GET /turns/{id}` who is talking. `POST /agents/root/route` (`agenthub/router.py`) only says which agent fits and
  changes nothing (logs: ids and counts only, never the text). The reply's `trace` copies an
  agent's own steps only through `chat.agent_steps` (known ids, short one-line labels).
  Custom agents (a desktop agent, a person's own A2A agent) attach to the home, not the Hub:
  `/home/custom-agents` only passes the person's request on to the home's runner, which reads
  the card at the address itself and keeps it (`../agents/runner/src/custom.ts`); the Hub stores
  nothing of them and never reads their card.
- Studio (`studio/`): the LLM only fills the slot form (`studio/slots.py`, enums from the catalogs).
  It never writes device ids, permissions, settings, tools or paths: `studio/compile.py` does.
  Studio never makes an agent that owns devices (LG Home Agent owns them all; such a request is
  `unsupported`). Requests with a time of day and an on/off device become a `routine_agent`: it
  owns nothing and gets only `request:<entity>` permissions; at its time it asks LG Home Agent.
  Everything else becomes an `assistant_agent`: no device, no permission, and the LLM's one-line
  `instructions` (at most 10, each through `harness.check_text`) go into its AGENTS.md. The LLM
  decides its data sources, only as ids from the fixed list (`templates.SOURCES`: `calendar.read`,
  `calendar.write`, `gmail.read`, `web.search`, `web.read`; any other id is
  dropped by `slots.py`), its own schedule (`every` minutes, at least 10, or a daily `at`; code
  writes agent.json `watch` and adds `notify_user` and `save_note`, only with
  `SCHEDULED_CHECKS=on`: each check is an LLM call, so by default Studio drops the schedule and
  says so, and the runner runs no check), whether to ask first
  (`clarify` with its `question` and `options`, e.g. which mail service) and what the request
  needs that cannot be connected (`unsupported` with `outside` names and a `reason`; a draft that
  names one is never built). An answer is decided again by the LLM with the question it answers.
  Its question, options, reason and names are capped and go through `harness.check_text`. Code
  maps the sources and owns everything privileged: one Google login setting whose `scopes` are
  exactly theirs (making events: `calendar.events` only), their tools (`google_calendar_events`,
  `google_calendar_create_event`, `gmail_messages`, `gmail_read`), the draft's `needs`, the summary
  and the guide's rules (an event is made only after the person says yes; no tool changes or
  deletes one): never an assistant that pretends to reach data it cannot. Web search and reading
  a page (`web_search`, `web_page`) are OpenRouter's server tools, run by OpenRouter inside the
  agent's LLM call (nothing to set up, paid per use), and a watcher's scheduled check messages
  its person through the Hub inbox. Without a key
  (`STUDIO_LLM=rules`) a few keywords stand in for the LLM. The LLM may add text settings from a
  fixed list only. Studio writes `agent.json` and AGENTS.md, and the capability lock
  (`harness.check_agent`) must pass before an agent is registered: settings only from the
  catalog, tools exactly those of the scopes its Google login asks for, of the other sources it
  names (`sources`) and, with a `watch`, the two scheduled tools. Gmail's read-only scope is
  restricted at Google: the OAuth consent screen must list it, and while the app is unverified
  only its test users can sign in.
  Approving registers it at
  `RUNTIME_PUBLIC_BASE_URL/agents/<id>` with its files (the Hub deploys them); the runtime may
  fetch them again with `GET /drafts/{id}/files`. There is no Skill Marketplace. A new runtime is
  one class in `runtime.RUNTIMES`; AgentSpec and the Hub stay as they are. New dangerous patterns
  go in `harness._RULES` with a test in `tests/test_studio_harness.py`.
- People are Hub accounts (`agenthub/accounts.py`): scrypt password hashes, and login sessions stored
  as sha256 only, like agent tokens. A session is a `user` caller everywhere: the Hub checks it itself,
  Studio asks the Hub (`GET /auth/me`, cached briefly). An account sees the platform agents, its own,
  the shared ones and whatever is connected; only an agent's maker shares or removes it, and each
  Studio draft belongs to the account that wrote it. Config callers (`HOME_USER_TOKEN`, scripts and
  tests) see and manage everything. Studio's service token (`STUDIO_TOKEN`) only registers agents in
  the Hub (with `created_by`). None of them commands a device.
- The Hub, Studio and the Collector use PostgreSQL in Docker (databases `hub`, `studio`, `collector`;
  made at startup if missing) and SQLite elsewhere (`common/db.py`). `create_all` never changes a
  table: a new column must be nullable or have a server default, and `add_missing_columns` adds it
  to older databases at startup.
- Evening scenario (`../docs/evening-scenario.md`): Hub-issued tokens are agent callers
  (`agenthub/callers.py`); agents on `HUB_PARTNER_HOSTS` get their token from the Hub
  (`agenthub/partners.py`, never shown on a screen); the inbox (`agenthub/inbox.py`) never logs a
  text; the scenario runner (`agenthub/scenario.py`, `config/scenarios/`) only calls the agents'
  `/sim/*` and never commands a device. Requests from the cloud edge (`X-Swe-Edge`) reach only the
  routes in `common/edge.py`: add a route there only when a screen or an agent needs it. A Studio
  agent's inbox message is for the person who connected it (`account`); others never see it.
