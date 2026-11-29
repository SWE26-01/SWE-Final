// Test helpers (not a test file): temp agents folders shaped like the repo's, free ports, fake services.
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

export const quiet = { info() {}, warn() {} };

export const TV = "input_boolean.living_tv";
export const ANNOUNCE = "input_select.living_announcement";
export const SLEEP = "input_boolean.bedroom_sleep_mode";
export const TEMP = "input_number.bedroom_ac_temperature";
export const LAMP = "input_boolean.study_lamp";

export const tempDir = (prefix = "runner-") => mkdtempSync(join(tmpdir(), prefix));

export function writeTree(root: string, files: Record<string, string>) {
  for (const [path, text] of Object.entries(files)) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), text);
  }
}

/** A port nobody listens on, within [min, max] when given. */
export async function freePort(min?: number, max?: number): Promise<number> {
  for (let i = 0; i < 100; i++) {
    const want = min === undefined || max === undefined ? 0 : min + Math.floor(Math.random() * (max - min + 1));
    const server = createServer();
    try {
      await new Promise<void>((resolve, reject) => {
        server.once("error", reject);
        server.listen(want, "127.0.0.1", () => resolve());
      });
      const { port } = server.address() as AddressInfo;
      await new Promise((r) => server.close(r));
      return port;
    } catch {
      /* taken: try another */
    }
  }
  throw new Error("no free port");
}

export type Call = { method: string; path: string; auth: string; body: any };
type Answer = { status?: number; body?: unknown; delayMs?: number };

/** An HTTP service that records every request and answers with `handle` (200 {} by default). */
export async function fakeService(handle: (call: Call) => Answer | Promise<Answer> = () => ({})) {
  const calls: Call[] = [];
  const server = createServer(async (req, res) => {
    let text = "";
    for await (const chunk of req) text += chunk;
    const call = { method: req.method ?? "", path: req.url ?? "", auth: String(req.headers.authorization ?? ""), body: text ? JSON.parse(text) : undefined };
    calls.push(call);
    const out = await handle(call);
    if (out.delayMs) await new Promise((r) => setTimeout(r, out.delayMs));
    res.writeHead(out.status ?? 200, { "content-type": "application/json" });
    res.end(JSON.stringify(out.body ?? {}));
  });
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", () => r()));
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  return {
    url,
    calls,
    close: () =>
      new Promise<void>((r) => {
        server.closeAllConnections();
        server.close(() => r());
      }),
  };
}

/** The Device Gateway: states in memory, commands recorded with the caller's token. */
export async function fakeGateway(states: Record<string, string>) {
  return fakeService(({ method, path, body }) => {
    const read = path.match(/^\/api\/states\/(.+)$/);
    if (method === "GET" && read) return states[read[1]] === undefined ? { status: 404 } : { body: { entity_id: read[1], state: states[read[1]] } };
    const service = path.match(/^\/api\/services\/(\w+)\/(\w+)$/);
    if (method !== "POST" || !service) return { status: 404 };
    const value = { turn_on: "on", turn_off: "off", select_option: body?.option, set_value: String(body?.value) }[service[2]];
    states[body.entity_id] = value;
    return { body: [] };
  });
}

/** agents/ with gateway.json5, shared.json5 and the LG Home Agent (root) like the repo's, on `rootPort`. */
export function homeAgents(dir: string, rootPort: number) {
  writeTree(dir, {
    "gateway.json5": `// shared gateway settings
{ mode: "local", bind: "\${OPENCLAW_BIND:-loopback}", auth: { mode: "token", token: "\${OPENCLAW_GATEWAY_TOKEN}" },
  http: { endpoints: { chatCompletions: { enabled: true } } } }`,
    "shared.json5": `{
  peers: { root: "http://127.0.0.1:${rootPort}/plugins/a2a" },
  tokens: { root: "\${AGENT_TOKEN_ROOT}", probe: "\${AGENT_TOKEN_PROBE}", tester: "\${AGENT_TOKEN_TESTER:-}" },
  gatewayUrl: "\${DEVICE_GATEWAY_URL:-}",
  hubUrl: "\${AGENT_HUB_URL:-}",
  collectorUrl: "\${EVENT_COLLECTOR_URL:-}",
  logFile: "",
}`,
    "internal/root/openclaw.json5": `// LG Home Agent (test copy)
{
  gateway: { $include: "../../gateway.json5", port: ${rootPort} },
  agents: { defaults: { model: { primary: "\${AGENT_MODEL:-openrouter/anthropic/claude-haiku-5.5}" } } },
  plugins: { entries: { "home-a2a": { enabled: true, config: {
    $include: "../../shared.json5",
    agentId: "root", name: "LG Home Agent", role: "home",
    publicUrl: "http://127.0.0.1:${rootPort}/plugins/a2a",
    owned: ["${TV}", "${ANNOUNCE}", "${SLEEP}", "${TEMP}"],
    requestAcl: { tester: ["${TV}", "${ANNOUNCE}", "${TEMP}"] },
    tools: ["a2a_status", "a2a_control"],
    policies: [{ when: { entity: "${SLEEP}", state: "on" }, deny: { devices: ["${ANNOUNCE}"], values: ["morning_tip"] },
                 reason_code: "SAFETY_POLICY", message: "수면 모드라 안내 방송은 바꿀 수 없어요" }],
  } } } },
}`,
    "internal/root/AGENTS.md": "# LG Home Agent\n\nYou run this home's devices.\n",
  });
}

/** A Studio-rendered profile (services/studio/render.py) for agents/generated/<id>/. */
export const studioProfile = (id: string, port: number, owned: string[]) => `// OpenClaw profile '${id}', made by Studio
${JSON.stringify(
  {
    gateway: { $include: "../../gateway.json5", port },
    agents: { defaults: { workspace: `\${AGENT_HOME}/state/${id}/workspace`, model: { primary: "${AGENT_MODEL:-openrouter/anthropic/claude-haiku-5.5}" } } },
    tools: { profile: "minimal", alsoAllow: ["home-a2a"], toolSearch: false },
    plugins: {
      load: { paths: ["${AGENT_HOME}/app/agents/home-a2a-plugin"] },
      entries: {
        "home-a2a": {
          enabled: true,
          config: {
            $include: "../../shared.json5", agentId: id, token: "${AGENT_SELF_TOKEN:-}",
            publicUrl: `http://127.0.0.1:${port}/plugins/a2a`, role: "room", owned, requestAcl: { root: ["*"] },
          },
        },
      },
    },
  },
  null,
  2,
)}
`;

/** One A2A SendMessage with a DataPart; returns the task's state and result data (or the JSON-RPC error). */
export async function a2a(base: string, token: string, data: Record<string, unknown>, method = "SendMessage") {
  const res = await fetch(`${base}/a2a/v1`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${token}`, "A2A-Version": "1.0" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: { message: { messageId: "m1", role: "ROLE_USER", parts: [{ data }] } } }),
  });
  const body: any = await res.json();
  return { error: body.error, state: body.result?.task?.status?.state, data: body.result?.task?.artifacts?.[0]?.parts?.[0]?.data };
}
