# SWE-Final — Extension of Smart Home: Internal & External Connectivity via A2A

[한국어](README.md) | **English**

**G01 | A2A-Lite** · 고라희, 신윤수, 홍예원 · Hanyang University CSE406 Software Engineering · LG Electronics IC-PBL "Proactive Agentic Home"

One agent, the **LG Home Agent**, owns the home's devices, and AI agents outside the home share the judgment, each in its
own field: workout, diet and health. The agents exchange conclusions instead of raw records over the standard **A2A**
protocol and ask the LG Home Agent when they need a device. New agents are **described in plain words (Agent Studio) and
installed in your home (Agent Hub)**. Everything runs on a virtual home instead of real devices; the demo runs on AWS
(the whole backend) and Vercel (the two screens). The local Docker Compose setup is for development.

![Overview](docs/presentation/overview.png)

> The picture shows the plan from the presentation (2026-11-18), so it differs from the repo in many places: there are
> no per-room agents, no Desktop or Google Search agent, no per-agent SLM and no morning-coffee scenario. See
> [What is in the repo](#what-is-in-the-repo) for what exists.

## Why

- **One hub does all the work.** Platforms such as Alexa run AI inference, device control and API calls on a single hub
  device. A bigger home makes the hub more expensive and turns it into a bottleneck.
  → Agents for each field share the judgment, and the home's agent only runs the devices.
- **The home is cut off from the outside.** Smart-home agents see only in-home devices. They do not know what you just
  ate or what today's workout plan is.
  → The home connects to agents outside over A2A, and the agents you need are made in plain words and installed.

## Two Examples

### 1. An Evening Together: the Workout, Diet and Health Agents

```mermaid
flowchart LR
  diet["Diet agent"] -->|"carb-heavy meal (conclusion only)"| health["Health agent"]
  health -->|"body state: caution"| workout["Workout agent"]
  diet -->|"25 minutes since the meal"| workout
  workout -->|"proposal: 20-minute walk"| phone["Phone app chat (the person accepts)"]
  workout -->|"after accepting: living-room TV, light, music"| root["LG Home Agent"]
  root -->|"its own devices"| gw["Device Gateway (virtual home)"]
```

1. At 19:30 the diet agent tells the health and workout agents that the late dinner was carb-heavy (`carb_heavy`). It
   never sends what was eaten.
2. The workout agent asks the health agent for the body state and the diet agent for the time since the meal, and
   **proposes** a 20-minute walk and 10 minutes of stretching instead of leg strength training. The proposal arrives in
   the chat tab of the phone app.
3. When the person accepts, the workout agent asks the LG Home Agent for the living-room TV (walking video), light and
   music. The LG Home Agent checks in code that the person approved those devices in the Hub and that the value and the
   policies allow it, and then moves them.
4. The next morning at 07:00 the bedroom is in sleep mode, so the living-room announcement is refused by policy
   (`SAFETY_POLICY`), and the diet agent sends a chat message instead.

The full timeline (19:30 → 07:00 the next day) is in [docs/evening-scenario.md](docs/evening-scenario.md) (Korean). The
**Scenario** page of Agent Cloud steps through the scenes and shows the path of each request and the device states from
the real records.

### 2. A Routine Made in Studio

```mermaid
flowchart LR
  routine["Bedroom light routine (made in Studio, on AWS)"] -->|"22:30: turn the bedroom light off"| root["LG Home Agent"]
  root -->|"approved devices only"| gw["Device Gateway: bedroom light"]
```

1. In Agent Cloud's Studio (the Hub's "+"), write "밤 10시 반에 침실 조명 꺼 줘" ("turn the bedroom light off at 10:30 pm").
   Studio makes a routine agent; after a person reviews and approves it, it is registered in the Hub and deployed to the
   runtime on AWS with its own public address and Agent Card.
2. Press "add" (connect) in the Hub. The person approves its permission ("ask for the bedroom light"), and the agent
   starts working.
3. At 22:30 the routine asks the LG Home Agent. Agents made in Studio never own devices.

## Core Rules

- **Each device has exactly one owning agent.** Today the LG Home Agent owns all 11. Other agents ask it only for the
  devices a person approved.
- **Policies apply to every requester.** While the bedroom is in sleep mode, the living-room announcement and music
  cannot be changed.
- **Only conclusions travel.** Raw data such as meals, glucose or heart-rate values and calendar titles never leaves the
  agent. Only the person reads and adds their own records, through the Hub (`records.read`, `records.write`); another
  agent that asks for them gets `FIELD_NOT_ALLOWED`.
- **The person decides on recommendations.** Proposals are accepted or declined in the phone app's chat tab.
- **The LLM only handles words.** Permissions, ownership and policies are decided by code, and the Device Gateway
  re-checks the owner. The cloud agents decide by fixed rules; Claude Haiku only writes the sentences people read. In
  Studio, too, device ids, permissions and tools come from code (the LLM only fills the blanks of a fixed form), and a
  person must approve the agent before it is registered.

## Terms

| Term | Meaning | Where in the repo |
|---|---|---|
| A2A | Google's open protocol for agents to talk to each other. This repo uses v1.0 only | — |
| Agent Card | An agent's business card (JSON): name, address and what it can do. Shared fields and requested devices are told by `skills[].tags` | `/.well-known/agent-card.json` of each agent |
| LG Home Agent | The home's agent (id `root`). It owns the 11 devices, talks with people and takes the other agents' requests | `agents/internal/root` |
| Cloud agents | Workout (`workout`), diet (`diet`) and health (`health`). Built with Python `a2a-sdk`; each keeps a fictional person's records | `partners/` |
| Existing A2A agents | Published open-source A2A v1.0 agents (inference-gateway), run unmodified and listed in the catalog | `docker-compose.yml`, AWS `ecosystem` |
| runner | Runs the home's agents in one light Node process; its cloud mode runs the agents made in Studio on AWS | `agents/runner` |
| Home A2A messages | The smart-home data carried in an A2A message (`device.control`, `context.query`, `user.proposal` …) | [spec/home-a2a.md](spec/home-a2a.md) |
| Proposal · inbox | A recommendation that waits for the person's decision (`TASK_STATE_INPUT_REQUIRED`), and the Hub's inbox that shows them | `services/agenthub/inbox.py` |
| Agent Studio | The service that makes agents from plain words. "Agentic Studio" in the presentation | `services/studio` |
| Agent Hub | Accounts, agent registry, search, sharing, connections (installs), device owners, the inbox and the scenario runner. "Agentic Hub" in the presentation | `services/agenthub` |
| Agent Cloud | The web screen for the Hub and Studio (the Hub's "+" opens Studio) | `web/apps/cloud` |
| Smart home app | The phone screen: the chat with the agents (accept proposals), spaces and devices, external connections. It does not switch devices itself | `web/apps/home` |
| Device Gateway | The virtual home. It keeps the device states and accepts a command only from the device's owner | `services/gateway` |
| Event Collector | Gathers the requests agents send each other and shows the path each request took | `services/collector` |
| OpenClaw | An open-source agent runtime. Optional now (`AGENT_RUNTIME=openclaw`); the runner is the default | `scripts/oc.sh` |

## What Is in the Repo

### Agents

| Agent | Name on screen | What it does | Where (port) |
|---|---|---|---|
| `root` | LG Home Agent | Owns the 11 devices of the living room and bedroom; the sleep-mode policy | AWS `home` service, runner (19040) |
| `workout` | 운동 에이전트 (workout agent) | InBody, workout log and today's plan → `plan_today`, `session_state`; proposes the workout change | AWS `partners` service (9101) |
| `diet` | 식단 에이전트 (diet agent) | Meal log → `meal_balance`, `minutes_since_meal` | AWS `partners` service (9102) |
| `health` | 건강 에이전트 (health agent) | Heart rate, sleep, stress, glucose → `glucose_trend`, `heart_rate_zone`, `body_state`, `stress`; proposes a breathing guide | AWS `partners` service (9103) |
| google-calendar (mock), n8n, documentation, mock (+ browser) | Existing A2A agents | Open-source images as they are; installed from the catalog and chatted with | AWS `ecosystem` service (locally 8081–8085) |

Studio makes two kinds of agents. Approved, they are deployed to the runtime on AWS (`runtime`); added in the Hub, they
start working.
- **Routine agents** own no devices and ask the LG Home Agent to control a device at a set time, e.g. turning the bedroom
  light off at 10:30 pm.
- **Assistant agents** own no devices and only chat, e.g. a workout coach. An assistant that reads your schedule gets a
  Google account connection and a read-only calendar tool.

### Plan vs. Today

| Plan (presentation) | Today |
|---|---|
| An agent per room, one owner per device | One owner per device: done. The home has one agent, the LG Home Agent; room agents and home virtualization are future work |
| Connection to agents outside the home | Done: the workout, diet and health cloud agents (another framework: Python `a2a-sdk`) and existing open-source A2A agents. There is no Desktop or Google Search agent |
| Create, modify and delete agents in Studio | Create: done (routines and assistants, deployed to AWS on approval). Delete: in the Hub. Modify: not available |
| Share, search and install in the Hub | Done: accounts, catalog, stars, install counts, install settings (text, secrets, Google login). There is one home, shared by every account |
| Morning coffee scenario | Replaced by the evening scenario (2026-11-29) |
| Per-agent SLMs | Dropped: every LLM is Claude Haiku (OpenRouter). The EXAONE training experiment is kept as a [record](docs/dpo-experiment.md) |
| Cloud deployment (AWS) | Done: the whole backend, the home included, runs on AWS ECS and RDS and is public only through CloudFront; the screens run on Vercel ([infra/aws/README.md](infra/aws/README.md), Korean) |
| Real devices | None: 11 virtual devices in the Device Gateway ([devices.yaml](services/config/devices.yaml)) |

The full list of what each screen and API does is in [docs/FEATURES.md](docs/FEATURES.md) (Korean).

## Run

### The Demo (AWS + Vercel)

Nothing runs on a laptop.

| Name | Address |
|---|---|
| Agent Cloud (Hub, Studio, Scenario) | https://swe-agent-cloud.vercel.app |
| Smart home app (phone) | https://swe-phone-app.vercel.app/home |
| Backend (CloudFront) | https://d1b0evfqbd03o4.cloudfront.net (only `/hub`, `/studio`, `/collector`, `/gateway`, `/agents/*`; everything else is 404) |

Visitors use the demo accounts `lg01`–`lg10` (made by `scripts/demo_seed.sh`; the password is `DEMO_PASSWORD` in `.env`).
The deployment and demo order and troubleshooting are in [docs/RUN.md](docs/RUN.md), AWS in
[infra/aws/README.md](infra/aws/README.md) and Vercel in [web/README.md](web/README.md) (Korean).

### Locally (Development)

You need Docker Desktop and an [OpenRouter](https://openrouter.ai) API key. The other tools are listed in
[docs/RUN.md](docs/RUN.md#1-필요한-것) (Korean).

```bash
scripts/setup.sh       # once: creates .env and fills the tokens; then add OPENROUTER_API_KEY to .env
scripts/run_all.sh     # docker compose up -d --build, waits until everything is up and prints the addresses
scripts/demo_seed.sh   # demo accounts, connects the workout, diet and health agents, shares the existing A2A agents
```

| Name | Address |
|---|---|
| Agent Cloud (Hub, Studio, Scenario) | http://127.0.0.1:3000 |
| Smart home app | http://127.0.0.1:3001/home |
| Agent Hub API · Studio API | http://127.0.0.1:8400/docs · http://127.0.0.1:8500/docs |
| Device Gateway · Event Collector | http://127.0.0.1:8100 · http://127.0.0.1:8200 (needs `DASHBOARD_TOKEN`) |
| Workout, diet and health agents | http://127.0.0.1:9101 · 9102 · 9103 |

```bash
scripts/say.sh root "거실 조명을 간접 조명으로 바꿔 줘"   # talk to the LG Home Agent ("make the living-room light indirect"; billed by OpenRouter)
scripts/logs.sh                                         # watch the messages between agents
scripts/scenario.sh --evening                           # rule checks without an LLM (needs scripts/setup.sh --local)
scripts/test_hub_studio.sh                              # Hub and Studio checks over HTTP
docker compose down                                     # stop
```

## Repository Structure

```
SWE-Final/
├── agents/                 the home's agent (TypeScript)
│   ├── home-a2a-plugin/    A2A server, permission, ownership and policy rules (core.ts, agent.ts, devices.ts)
│   ├── runner/             runs the agents in one Node process (home and cloud modes)
│   ├── internal/root/      the LG Home Agent's profile and instructions
│   └── generated/          agents made in Studio (not in git)
├── partners/               the workout, diet and health cloud agents (Python a2a-sdk); records in data/<agent>/
├── services/               Python services (FastAPI)
│   ├── gateway/            Device Gateway: the virtual home, owner checks
│   ├── collector/          Event Collector: request records and flows
│   ├── agenthub/           Agent Hub: accounts, registry, search, sharing, connections, device owners, inbox, scenario (PostgreSQL)
│   ├── studio/             Agent Studio: words → agent (LangChain + OpenRouter), safety checks
│   └── config/             devices.yaml (virtual devices), agents.yaml (callers), skills.yaml, scenarios/evening.yaml
├── web/                    the screens (Next.js + shadcn/ui): apps/cloud = Agent Cloud, apps/home = smart home app
├── infra/aws/              AWS deployment scripts (ECS, RDS, CloudFront)
├── spec/home-a2a.md        the messages agents exchange
├── scripts/                setup, run, check and demo scripts
├── training/               EXAONE training experiment (record)
├── docs/                   documents and the presentation
├── docker-compose.yml      runs everything locally (development)
└── plan.md                 the plan (Korean)
```

## Further Reading

| Document | Content |
|---|---|
| [plan.md](plan.md) | The plan (final, 2026-11-29): problems, solution, scenario, scope (Korean) |
| [docs/evening-scenario.md](docs/evening-scenario.md) | The evening scenario's contract: agents, devices, timeline, HTTP APIs, settings (Korean) |
| [docs/presentation/](docs/presentation/README.md) | The slides (PDF, in English), notes per slide and how the repo differs from them (notes in Korean) |
| [docs/FEATURES.md](docs/FEATURES.md) | What each screen and API does today (Korean) |
| [docs/RUN.md](docs/RUN.md) | Deployment, demo order, local run, troubleshooting (Korean) |
| [docs/HANDOFF.md](docs/HANDOFF.md) | Team handoff: decisions and why (Korean) |
| [spec/home-a2a.md](spec/home-a2a.md) | The agent message spec (Korean) |
| [partners/README.md](partners/README.md) | The workout, diet and health agents (Korean) |
| [infra/aws/README.md](infra/aws/README.md), [web/README.md](web/README.md) | AWS deployment, the screens and the Vercel deployment (Korean) |
| [services/README.md](services/README.md) (Korean), [docs/architecture-services.md](docs/architecture-services.md) | Service APIs and architecture |
| [docs/integration.md](docs/integration.md) | Agents with the Gateway and Collector (Korean) |
| [docs/verification-report.md](docs/verification-report.md), [docs/performance.md](docs/performance.md), [docs/dpo-experiment.md](docs/dpo-experiment.md) | Past records: verification results (2026-10-18, from the Home Assistant days), response times, EXAONE training experiment (Korean) |

## Tech Stack

| Area | Technology |
|---|---|
| Agent communication | A2A v1.0 (JSON-RPC), Home A2A messages |
| Agents | Home: TypeScript plugin + the runner (Node 24), OpenClaw optional. Cloud: Python `a2a-sdk` 1.2.2 |
| LLM | Claude Haiku (OpenRouter); change it with `AGENT_MODEL` for the agents, `STUDIO_MODEL` for Studio and `PARTNER_LLM_MODEL` for the cloud agents |
| Services | Python, FastAPI, Pydantic v2, LangChain (Studio) |
| Storage | PostgreSQL (Hub, Studio and Collector; RDS on AWS), SQLite in tests |
| Screens | Next.js 16, shadcn/ui, Tailwind 4 (Turborepo), Vercel |
| Deployment and CI | AWS ECS Fargate, RDS, CloudFront (`infra/aws/`), Vercel, local Docker Compose, GitHub Actions |
| Testing | pytest, vitest, `node --test`, `scripts/scenario.sh`, `scripts/test_hub_studio.sh`, `infra/aws/smoke.sh` |

## Known Limitations

- There is one home. There are many accounts, but they all share the same virtual home, and a proposal belongs to whoever
  accepts or declines it first. Sign-up is demo-grade (no terms, no e-mail check).
- Virtual device states live only in memory. When the AWS `home` service (locally `gateway`) restarts, the devices go back
  to their initial state. When a cloud agent restarts it loses its Hub token (`ready: false`) and must be connected again
  (`scripts/demo_seed.sh` does that).
- The LG Home Agent's token is fixed in `.env` (`AGENT_TOKEN_ROOT`); the Hub issues the other agents' tokens. Mutually
  untrusted agents would need per-pair tokens or mTLS.
- CloudFront waits 60 seconds for the origin by default, so a longer chat ends in a 504. The CloudFront → ALB leg is
  HTTP (there is no own domain or certificate). See [infra/aws/README.md](infra/aws/README.md).

## History

This repo merges SWE26-01's A2A-agents (root) and a2a-agentic-home (`services/`) with their commit history (2026-10-18).
On 2026-11-20 we removed Home Assistant and the old simulator and made everything run from one Docker Compose file.
On 2026-11-29 we narrowed it to the final plan's evening scenario (one LG Home Agent, three cloud agents), moved the whole
backend to AWS and the screens to Vercel.
