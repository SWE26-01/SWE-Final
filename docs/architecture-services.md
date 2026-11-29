# Architecture: services

The `services/` part of the architecture. The agents and the Home A2A messages are described in
`spec/home-a2a.md`, `plan.md` and `docs/evening-scenario.md`; this part covers the four services next
to them. Locally everything runs from the root `docker-compose.yml`; the demo runs them on AWS as ECS
services (`infra/aws/README.md`): `core` (Hub, Studio, Collector) and `home` (the runner with the LG
Home Agent, and the Device Gateway).

## 1. Role in the system

```
                       A2A + Home A2A (spec/home-a2a.md)
 workout, diet, health  ──── device.control ────▶  root (LG Home Agent)
 (partners/, cloud)                                  │ device commands        │ event log
 Studio agents (runtime)                             │ (own agent token)      │ (own agent token)
 open-source A2A agents                              ▼                        ▼
                                              Device Gateway           Event Collector
                                              (the virtual home)              │
                                                     └──state──▶ screens ◀────┘
                                                               (read-only token)

 Agent Studio ──register (STUDIO_TOKEN)──▶ Agent Hub ──deploy / launch (RUNTIME_TOKEN)──▶ runtime
   (plain language → agent)                (accounts, registry, connections, ownership,   (agents/runner,
                                            settings, inbox, scenario runner; PostgreSQL)  cloud mode)
```

| Plan item (plan.md 5.1) | Covered by |
| --- | --- |
| Virtual smart-home devices, one owner per device (LG Home Agent) | Device Gateway |
| Communication and control-result log, flows of one scenario run | Event Collector |
| Agent Studio: make agents in plain language | Agent Studio |
| Agent Hub: registry, search, connect (install), settings, proposals, scenario | Agent Hub (+ the `web/` screens: Agent Cloud and the smart home app) |

## 2. Device Gateway (`services/gateway/`)

**The virtual home.** There is no Home Assistant or real hardware. The Gateway keeps the state of
the 11 devices in `config/devices.yaml` in memory (`gateway/home.py`). A device starts `off`, in the
first of its `options` for an `input_select`, or at its `initial` value for an `input_number`;
restarting the Gateway (on AWS: the `home` service) resets the home.

**Interface.** The Gateway speaks the subset of the Home Assistant REST API the agents use, with
Home Assistant's state shape, so an agent needs only a base URL (`gatewayUrl`) and its own token:

| Endpoint | Caller | Behaviour |
| --- | --- | --- |
| `POST /api/services/<domain>/<service>` | agents | Changes the devices only if the service is a plain device command and the caller owns every target entity; answers the new states |
| `GET /api/states/<entity>` | any known token | State of a home device; anything else is not found |
| `GET /devices` | any known token | Every device with its space, owner and state (the only Gateway route behind CloudFront) |
| `WebSocket /ws?token=` | operators | `snapshot`, then `device.state_changed` (`contracts/gateway/stream.schema.json`) |

**Command check.** For each service call the Gateway:
1. authenticates the bearer token and requires an agent (operators cannot command devices);
2. allows only `input_boolean` `turn_on`/`turn_off`/`toggle`, `input_select.select_option` and
   `input_number.set_value`, with exactly the data keys those services take;
3. expands `entity_id` (a string, a comma-separated string or a list; `all` is just an unknown
   entity) and requires every entity to be a home device owned by the caller, in the service's domain.
   With `GATEWAY_HUB_URL` the owner is the agent the Hub has connected as its owner now
   (`GET /ownership`); if the Hub cannot be reached, the command is refused;
4. checks the value (an `input_select` option must be one of its options, an `input_number` must be
   in range), then changes the devices and announces each real change to the dashboards.

Anything refused changes nothing; the refusal is logged and answered with 403 or 400 in Home
Assistant's error shape (`{"message": ...}`). The LG Home Agent also refuses requests the person did
not approve and values the policies forbid, but that check lives in the same code that could be
wrong (or be misled by its LLM); the Gateway is a second check outside the agents.

## 3. Event Collector (`services/collector/`)

**Input.** Each agent sends its event-log lines (`in`, `out`, `out-result`, `out-error`, `exec`,
`rule`) with its own token to `POST /events`. The reporting agent must match the token. Only the
fields in `collector/events.py` are stored; unknown fields are dropped and free text is cut to 300
characters, so a new log field can never carry context values (calendar titles, meals, glucose
values) into the log. What an agent exchanges with a person is logged with `to`/`from` `"user"` and
the message type only, never the text.

**Output (operators only).**

| Endpoint | Content |
| --- | --- |
| `GET /events?after_id=&limit=` | The log in order, paged |
| `WebSocket /ws?token=` | The last 200 events, then each new event |
| `GET /flows?limit=&prefix=` | One summary per request: who asked, which agent answered, the action, the final `accepted`/`reason_code`, the agents involved. `prefix=<run>-` lists one scenario run |
| `GET /flows/{flow}` | All events of one request |

**Flows.** The agents keep one `request_id` through a request and its steps; the evening scenario
uses `<run>-<HHMM>[/<step>]` (e.g. `<run>-1930/announce`, and `<run>-1935/accept` for the steps after
the person accepted), so the part before the first `/` identifies a request across agents. The
Collector stores it as `flow` on every event, in PostgreSQL (SQLite in tests). Each stored event also
gets `received_at`, the Collector's own arrival time.

## 4. Agent Hub and Agent Studio

Described with their endpoints in `services/README.md` and `docs/FEATURES.md`. In short:

- **Studio** turns a request into a fixed slot form filled by an LLM (LangChain + OpenRouter, Claude
  Haiku) and compiles it into a **routine agent** (asks the LG Home Agent for `request:<entity>`
  devices at a set time) or an **assistant agent** (chat only). It never makes an agent that owns
  devices. The files (`agent.json`, `AGENTS.md`) must pass the capability lock (`harness.check_agent`),
  and the agent is registered in the Hub at `RUNTIME_PUBLIC_BASE_URL/agents/<id>` after the person
  approves (`studio/runtime.py`: the runner runtime).
- **The Hub** keeps the registry, accounts and connections in PostgreSQL, reads Agent Cards, connects
  agents with per-agent tokens (only the sha256 is stored) and refuses a connection that would give a
  device a second owner. It deploys Studio agents to the runtime (`POST /deploy`) and starts them on
  connect (`POST /launch`), hands the cloud agents on `HUB_PARTNER_HOSTS` their token itself
  (`POST <base>/hub/connection`), keeps per-install settings sealed with a key from `HUB_SECRET` and
  Google refresh tokens, relays people's chats (`POST /agents/{id}/chat`), keeps the inbox of agents'
  messages and proposals (`user.decision` back with `Bearer <hub_key>`) and runs the evening scenario
  (`agenthub/scenario.py`: only the agents' `/sim/*`, never a device).

## 5. Security and privacy

- **Identities.** Every caller has its own bearer token: the LG Home Agent's `AGENT_TOKEN_ROOT`, the
  dashboard's `DASHBOARD_TOKEN`, the home admin's `HOME_USER_TOKEN`, Studio's `STUDIO_TOKEN`, the
  runtime's `RUNTIME_TOKEN`, the scenario runner's `SCENARIO_TOKEN`; people use Hub login sessions,
  and every other agent uses a Hub-issued token. The Hub speaks for a person to a cloud agent with
  `hub_key = HMAC-SHA256(HUB_SECRET, connection_id)`. Tokens live only in the root `.env` (on AWS in SSM
  Parameter Store, `/swe/env/*`); `config/agents.yaml` names the variables.
- **Least privilege.** Only agents command devices, and only their own. Operators read; the home user
  creates and connects agents but commands no device. On AWS each ECS service gets only the secrets
  it needs (`infra/aws/services.json`).
- **Edge.** Only CloudFront is public. Requests through it carry `x-swe-edge: 1`, and each service then
  serves only the routes in `common/edge.py` (no `/docs`, `/audit`, agent registration or device
  command from outside); the service's own Bearer checks still apply.
- **Data exposure.** The Collector stores a fixed set of fields and no context values. A person's raw
  records stay in the cloud agent that owns them (`partners/`).
- **Known limit.** Locally all agents and services run from one `.env`, so a compromised process could
  read the other tokens. Per-agent secrets or mTLS would be needed for mutually untrusted agents.

## 6. Configuration and deployment

- `services/config/agents.yaml`: callers and the environment variable holding each token. The only
  platform agent is `root` (LG Home Agent); the others are connected in the Hub.
- `services/config/devices.yaml`: device → space (`living_room`, `bedroom`), owning agent (`root`),
  kind, display name and options. It must match LG Home Agent's `owned` list; `verify_integration.py`
  checks it against the running Agent Card.
- `services/config/scenarios/evening.yaml`: the timeline the Hub's scenario runner plays.
- `docker-compose.yml` (repo root) runs the agents (runner), the four services, PostgreSQL, the cloud
  agents, the open-source A2A agents and the screens. Inside Docker the agents reach the services as
  `gateway`/`collector`/`hub`, and the services reach the LG Home Agent's card as `agents`
  (`AGENTS_HOST`, `HUB_AGENTS_HOST`).
- AWS (`infra/aws/`): the same images as ECS Fargate services, found through Cloud Map `swe.internal`
  (e.g. `HUB_AGENTS_HOST=home.swe.internal`, `HUB_LAUNCHER_URL=http://runtime.swe.internal:18700`),
  RDS PostgreSQL 16 for the databases.

| Failure | Behaviour |
| --- | --- |
| Gateway down | The LG Home Agent's device commands fail (`EXECUTION_FAILED`) until it is back; the home restarts in its initial state |
| Collector down | Agents keep working; their events for that time are lost (the agents' local log files remain); the scenario page shows no flows |
| Hub down | Hub-issued tokens cannot be verified: the Gateway refuses commands, the cloud agents answer 503, the screens cannot log in |
| PostgreSQL down | The Hub and Studio fail their requests |

## 7. Verification

- Unit tests: `services/` (`pytest`, no LLM or Docker needed), the agent plugin and the runner
  (`pnpm test`), `partners/` (`pytest`).
- `services/scripts/verify_integration.py` on the running system:
  1. the Agent Card's `device:` tags equal `config/devices.yaml` (the LG Home Agent owns all of them);
  2. every command on a device the caller does not own, anything that is not a plain device command,
     and commands with the dashboard token or an unknown token are refused;
  3. events from every platform agent reached the Collector.
- `scripts/scenario.sh [--evening]`: the LG Home Agent through the standard `a2a-sdk` client, and the
  evening scenario's device requests and the sleep-mode refusal.
- `scripts/test_hub_studio.sh`: HTTP checks of Studio and the Hub (routines, assistants, settings,
  Google login, connect and disconnect).
- `infra/aws/smoke.sh`: the deployed system from outside, through CloudFront only.
- Earlier result on 2026-11-20 (the six-agent home, everything from `docker compose up`):
  `scripts/scenario.sh --kill-home`, `verify_integration.py` and `test_hub_studio.sh` (with the real
  LLM) all passed.
