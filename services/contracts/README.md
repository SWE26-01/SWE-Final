# Contracts

What dashboards and agents exchange with this repo's services. Generated from code by
`python scripts/export_schemas.py`; CI fails if they are out of date. Change them by PR with the
consuming team reviewing.

| File | Between | Source of truth |
| --- | --- | --- |
| `gateway/stream.schema.json` | Device Gateway → dashboards (WebSocket `/ws`): `snapshot`, `device.state_changed` | `gateway/stream.py` |
| `collector/agent.schema.json` | Event Collector → dashboards (`GET /agents`, WebSocket `snapshot.agents` and `{type: "agents"}`): each agent up or down and its latest activity | `collector/agents.py` |
| `collector/flow.schema.json` | Event Collector → dashboards (`GET /flows`, `GET /flows/{flow}`): one request followed across agents | `collector/flows.py` |
| `collector/event.schema.json` | agents → Event Collector (`POST /events`), Collector → dashboards (`GET /events`, WebSocket `/ws`) | `collector/events.py` |

`examples/` holds messages of the in-process Gateway and Collector, made on 2026-11-29 with the evening
scenario's devices and request ids (`<run>-<HHMM>[/<step>]`, docs/evening-scenario.md). What an agent
exchanges with a person is logged with `to`/`from` `"user"` (types `user.message`, `user.proposal`,
`user.decision`) and no text; scene starts and resets are `rule` events (`scene=meal`, `reset`).
`GET /flows?prefix=<run>-` lists one run's flows. A flow's `accepted`/`reason_code` combine the entry
agent's answers to its requester: OK if all were accepted, PARTIAL if some, else the first refusal.
An action's `value` is kept only as a boolean, a finite number or an option name (else dropped).

Agents call the Gateway in Home Assistant's REST API shape (`GET /api/states/<entity>`,
`POST /api/services/<domain>/<service>`); the Gateway keeps the virtual devices itself. Stored events come
back with `id`, `received_at` (when the Collector received it, by the Collector's clock; absent on
events stored before 2026-10-19) and, when they carry a `request_id`, `flow` (its part before the first `/`).
`id` is arrival order; `ts` is when the event happened. Agents post concurrently, so the two can
differ: `GET /events` and the WebSocket follow `id`, while `/flows` orders each request by `ts`.
`ts` comes from the agent's host clock; `received_at` is the Collector's. Agent-to-agent
messages are `../spec/home-a2a.md`. Device and agent ids: `config/devices.yaml`.
