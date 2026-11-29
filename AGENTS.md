Read `docs/HANDOFF.md` first for project context and decisions.

# Rules for AI coding tools (Claude Code, Copilot, Cursor …)

Monorepo: `agents/` (the home's agent: LG Home Agent's profile in `agents/internal/root`, the
`home-a2a` plugin and the runner `agents/runner`, TypeScript), `partners/` (the cloud agents workout,
diet and health, Python a2a-sdk; its own rules are in `partners/CLAUDE.md`), `spec/` (Home A2A
message spec), `services/` (Device Gateway with the virtual home + Event Collector + Agent Hub +
Studio, Python; its own rules are in `services/CLAUDE.md`), `web/` (the screens: a shadcn/ui monorepo with `apps/cloud` = Agent Cloud and `apps/home` = smart home app,
Next.js, deployed on Vercel), `infra/aws/` (the AWS deployment of the whole backend), `scripts/`
(setup, run, checks, demo accounts), `training/` (SLM experiments only; every agent uses Claude Haiku
via OpenRouter), `docker-compose.yml` (runs everything locally, for development).
Plan: `plan.md` (final plan of 2026-11-29); its scenario is pinned in `docs/evening-scenario.md`.
The slides (`docs/presentation/presentation.pdf`) are an earlier stage (`docs/presentation/README.md`).

- A2A **v1.0 only**. Do not write v0.3 code:
  - methods are `SendMessage`, `GetTask` … (not `message/send`, `tasks/get`)
  - enums are `TASK_STATE_COMPLETED`, `ROLE_USER` … (not `completed`, `user`)
  - a `Part` holds exactly one of `text` / `raw` / `url` / `data`; there is no `kind` field
- Home A2A payloads are one DataPart whose `data.type` is a message in `spec/home-a2a.md`.
  Change the spec first, then the plugin, never ad-hoc JSON shapes.
- Each device has exactly one owning agent. Today LG Home Agent (agent id `root`) owns all of them;
  there are no room agents (rooms are future work). Other agents ask the owner with `device.control`;
  `root` passes a request on with `on_behalf_of` only to a device's other owner the Hub names. A
  Hub-connected agent (cloud agents, Studio agents) may ask only for the devices the user approved
  as `request:<entity>`; Studio agents never own devices. Safety policies apply to every requester.
- Never send raw personal data (calendar titles, GPS coordinates, meals, glucose or heart-rate values)
  between agents or into logs. Agents publish only their `provides` / `field:` conclusions, filtered
  by the requester's ACL; a person's raw records go only to that person (`records.*` through the Hub).
- There is no Home Assistant. The Device Gateway keeps the virtual devices (`services/gateway/home.py`)
  and answers in Home Assistant's REST shape; agents reach devices only through it, with their own
  token (`gatewayUrl`).
- Agent IDs, device IDs (HA entity id format) and ownership must agree across
  `services/config/devices.yaml`, each agent's `owned` list in `agents/**/openclaw.json5` and the
  device tables in `agents/**/AGENTS.md`.
- Secrets live only in the root `.env` (created by `scripts/setup.sh`, git-ignored).
- Keep repo paths ASCII: OpenClaw rejects non-ASCII (NFD) paths (see `scripts/oc.sh`).
- `docker compose up -d --build` must keep starting everything locally. A new service goes into the
  root `docker-compose.yml`, with ports published on 127.0.0.1 only, and into `infra/aws/services.json`
  for AWS. The demo runs on AWS (ap-northeast-2, public only through CloudFront) and Vercel; nothing
  runs on a laptop.
- Since 2026-10-18 SWE26-01/A2A-agents and SWE26-01/SWE-frontend are no longer developed; everything
  is edited here.
- People log in with Hub accounts (`POST /auth/signup|login`). The browser holds only its own session,
  in an httpOnly cookie set by the screens (`web/packages/core/src/handlers.ts`); never a service, OpenClaw or
  agent token. The screens call the services only through their server-side proxy
  (`app/api/[service]/[...path]`, allowlist in `web/packages/core/src/proxy.ts`): the session goes to the Hub and Studio,
  the read-only dashboard token to the Collector and Gateway after the session is checked. Add a route
  there only for a call a screen needs, and never device commands, `tokens/verify` or agent registration.
- Screens are built from `web/packages/ui` (shadcn/ui, add components with `npx shadcn@latest add` in an
  app) and share data code and agent widgets through `web/packages/core`.
