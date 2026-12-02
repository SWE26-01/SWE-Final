// The control API (control.ts) as the Agent Hub uses it: auth, Studio agents added and removed while
// running (with the files the Hub sends), light routines, stop/start, chat and recovery after a restart.
import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import { Agent, request } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { createChat } from "./chat.ts";
import { createRunner, type Runner } from "./control.ts";
import { LAMP, TV, a2a, fakeGateway, fakeService, freePort, homeAgents, quiet, studioProfile, tempDir, writeTree } from "./fixtures.ts";

const RT = "runtime-token-0123456789";
const TOKEN1 = "hub-token-study-0000000001";
const TOKEN2 = "hub-token-study-0000000002";
const WAKE = "hub-token-wake-00000000001";
const states: Record<string, string> = { [TV]: "off", [LAMP]: "off" };

let gateway: Awaited<ReturnType<typeof fakeGateway>>;
let collector: Awaited<ReturnType<typeof fakeService>>;
let hub: Awaited<ReturnType<typeof fakeService>>;
let homeAgent: Awaited<ReturnType<typeof fakeService>>; // stands in for the LG Home Agent that routines call
let llm: Awaited<ReturnType<typeof fakeService>>;
let runner: Runner;
let dir: string;
let home: string;
let rootPort: number;
let control: string;
const hubTokens: Record<string, string> = {};
let hubDownFor = 0;

const env = () => ({ AGENT_TOKEN_ROOT: "t-root", AGENT_TOKEN_PROBE: "t-probe", OPENCLAW_GATEWAY_TOKEN: "gw", DEVICE_GATEWAY_URL: gateway.url, EVENT_COLLECTOR_URL: collector.url });
const runnerFor = (agentsDir: string, homeDir: string) =>
  createRunner({
    agentsDir, home: homeDir, env: env(), runtimeToken: RT, hubUrl: hub.url, rootUrl: homeAgent.url, collectorUrl: collector.url,
    publicUrl: "http://agents:18700", chat: createChat({ apiKey: "k", llmUrl: llm.url }), logger: quiet, agentLogger: () => quiet, retryMs: 20,
  });

before(async () => {
  gateway = await fakeGateway(states);
  collector = await fakeService();
  hub = await fakeService(({ path, auth, body }) => {
    if (path !== "/tokens/verify" || auth !== `Bearer ${RT}`) return { status: 401 };
    if (hubDownFor > 0) return hubDownFor--, { status: 503 };
    const id = hubTokens[body.token];
    return { body: id ? { active: true, agent_id: id, permissions: [] } : { active: false } };
  });
  homeAgent = await fakeService(({ body }) => ({
    body: { jsonrpc: "2.0", id: body.id, result: { task: { status: { state: "TASK_STATE_COMPLETED" }, artifacts: [{ parts: [{ data: { accepted: true, reason_code: "OK", message: "done" } }] }] } } },
  }));
  llm = await fakeService(() => ({ body: { choices: [{ message: { role: "assistant", content: "네" } }] } }));
  rootPort = await freePort();
  dir = tempDir();
  home = tempDir();
  homeAgents(dir, rootPort);
  runner = runnerFor(dir, home);
  await runner.start("root");
  await runner.listen(0, "127.0.0.1");
  control = `http://127.0.0.1:${(runner.server.address() as AddressInfo).port}`;
});
after(async () => {
  await runner.close();
  for (const s of [gateway, collector, hub, homeAgent, llm]) await s.close();
});

async function ctl(method: string, path: string, body?: unknown, token: string | null = RT) {
  const res = await fetch(control + path, {
    method,
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: res.status, body: (await res.json()) as any };
}
const cardAt = (port: number) => fetch(`http://127.0.0.1:${port}/plugins/a2a/.well-known/agent-card.json`);

describe("control API", () => {
  test("health is public and lists the agents", async () => {
    assert.deepEqual((await ctl("GET", "/health", undefined, null)).body, { ok: true, agents: ["root"], deployed: [] });
  });

  test("every other call needs the runtime token", async () => {
    const calls: [string, string, unknown?][] = [
      ["GET", "/launch"], ["POST", "/launch", { id: "x", token: TOKEN1 }], ["DELETE", "/launch/x"], ["POST", "/chat", { id: "root", message: "hi" }],
      ["POST", "/run/x"], ["POST", "/agents/root/stop"], ["POST", "/agents/root/start"], ["POST", "/deploy", { id: "x" }], ["DELETE", "/deploy/x"],
      ["PUT", "/agents/x/settings", { settings: {} }],
    ];
    for (const [method, path, body] of calls)
      for (const token of [null, "wrong", `${RT}x`]) assert.equal((await ctl(method, path, body, token)).status, 401, `${method} ${path} ${token}`);
    assert.equal((await cardAt(rootPort)).status, 200);
  });

  test("adds a Studio agent from the files the Hub sends, restarts it with a new token, removes it", async () => {
    const port = await freePort(19400, 24999);
    const files = { "openclaw.json5": studioProfile("study", port, [LAMP]), "AGENTS.md": "# 공부방 조명" };
    assert.deepEqual((await ctl("POST", "/launch", { id: "study", token: TOKEN1, files })).body, { id: "study", running: true });
    assert.equal(readFileSync(join(dir, "generated/study/AGENTS.md"), "utf8"), "# 공부방 조명");
    const tokenFile = join(home, "state/study/agent-token");
    assert.equal(readFileSync(tokenFile, "utf8"), TOKEN1);
    assert.equal(statSync(tokenFile).mode & 0o777, 0o600);
    assert.equal(((await (await cardAt(port)).json()) as any).name, "study");
    assert.deepEqual((await ctl("GET", "/launch")).body, { running: ["study"] });
    assert.deepEqual((await ctl("GET", "/health")).body.agents, ["root", "study"]);

    // It moves its device with the token the Hub gave it.
    const ask = () => a2a(`http://127.0.0.1:${port}/plugins/a2a`, "t-root", { type: "device.control", action: { device: LAMP, command: "TURN_ON" } });
    assert.equal((await ask()).data.reason_code, "OK");
    assert.equal(gateway.calls.at(-1)?.auth, `Bearer ${TOKEN1}`);

    // Reconnected: a new token, no files this time; it restarts with the new token.
    assert.equal((await ctl("POST", "/launch", { id: "study", token: TOKEN2 })).status, 200);
    assert.equal((await ask()).data.reason_code, "OK");
    assert.equal(gateway.calls.at(-1)?.auth, `Bearer ${TOKEN2}`);

    assert.deepEqual((await ctl("DELETE", "/launch/study")).body, { id: "study", stopped: true });
    await assert.rejects(cardAt(port));
    assert.equal(existsSync(tokenFile), false);
    assert.deepEqual((await ctl("GET", "/launch")).body, { running: [] });
    assert.deepEqual((await ctl("DELETE", "/launch/root")).body, { id: "root", stopped: false }); // never a platform agent
    assert.equal((await cardAt(rootPort)).status, 200);
  });

  test("refuses what it cannot run", async () => {
    const port = await freePort(19400, 24999);
    const good = { "openclaw.json5": studioProfile("lamp2", port, [LAMP]), "AGENTS.md": "#" };
    const status = async (body: unknown) => (await ctl("POST", "/launch", body)).status;
    assert.equal(await status({ id: "ghost", token: TOKEN1 }), 404);
    assert.equal(await status({ id: "lamp2", token: "short" }), 400);
    assert.equal(await status({ id: "Bad ID", token: TOKEN1 }), 400);
    assert.equal(await status({ id: "root", token: TOKEN1 }), 409);
    assert.equal(await status({ id: "lamp2", token: TOKEN1, files: { ...good, "run.sh": "rm -rf /" } }), 400);
    assert.equal(await status({ id: "lamp2", token: TOKEN1, files: { "openclaw.json5": good["openclaw.json5"] } }), 400);
    assert.equal(await status({ id: "lamp2", token: TOKEN1, files: { ...good, "agent.json": "{}" } }), 400);
    assert.equal(await status({ id: "lamp2", token: TOKEN1, files: { ...good, "openclaw.json5": studioProfile("lamp2", 18800, [LAMP]) } }), 422);
    // Two agents may not share a port.
    assert.equal(await status({ id: "lamp2", token: TOKEN1, files: good }), 200);
    const twin = await ctl("POST", "/launch", { id: "lamp3", token: TOKEN1, files: { ...good, "openclaw.json5": studioProfile("lamp3", port, [LAMP]) } });
    assert.equal(twin.status, 422);
    assert.match(twin.body.error, /taken by lamp2/);
    await ctl("DELETE", "/launch/lamp2");
  });

  test("runs a light routine agent: public card, one device.control per device to root with its own token", async () => {
    const spec = {
      id: "wake", kind: "routine", name: "기상 루틴", description: "아침에 거실을 켜요", draft: "d1",
      routine: { at: "07:30", via: "root", requests: [{ device: TV, command: "TURN_ON" }, { device: "input_boolean.living_light", command: "TURN_ON" }] },
    };
    assert.equal((await ctl("POST", "/launch", { id: "wake", token: WAKE, files: { "agent.json": JSON.stringify(spec), "AGENTS.md": "# 기상 루틴" } })).status, 200);
    const card = await ctl("GET", "/agents/wake/.well-known/agent-card.json", undefined, null);
    assert.equal(card.body.name, "기상 루틴");
    assert.equal(card.body.supportedInterfaces[0].url, "http://agents:18700/agents/wake/a2a/v1");
    assert.deepEqual(card.body.skills[0].tags, ["external", `request:${TV}`, "request:input_boolean.living_light"]);

    collector.calls.length = 0;
    const run = await ctl("POST", "/run/wake");
    assert.equal(run.status, 200);
    assert.equal(run.body.results.length, 2);
    assert.ok(run.body.results.every((r: any) => r.accepted && r.reason_code === "OK"));
    const sent = homeAgent.calls.map((c) => [c.auth, c.path, c.body.method, c.body.params.message.parts[0].data]);
    assert.deepEqual(sent.map((s) => s.slice(0, 3)), [[`Bearer ${WAKE}`, "/a2a/v1", "SendMessage"], [`Bearer ${WAKE}`, "/a2a/v1", "SendMessage"]]);
    assert.deepEqual(sent[0][3], { requester: "wake", type: "device.control", request_id: run.body.request_id, target: "root", action: { device: TV, command: "TURN_ON" } });
    await new Promise((r) => setTimeout(r, 50)); // Collector posts are fire-and-forget
    const lines = collector.calls.filter((c) => c.body?.agent === "wake");
    assert.deepEqual(lines.map((c) => c.body.dir), ["out", "out-result", "out", "out-result"]);
    assert.ok(lines.every((c) => c.auth === `Bearer ${WAKE}` && c.body.request_id === run.body.request_id));

    assert.equal((await ctl("POST", "/run/root")).status, 404);
    const chat = await ctl("POST", "/chat", { id: "wake", port: 18700, session: "hub-u1", message: "언제 실행돼?" });
    assert.deepEqual(chat.body, { reply: "네" });
    assert.match(llm.calls.at(-1)!.body.messages[0].content, /## Last run/);
    assert.equal(llm.calls.at(-1)!.body.tools, undefined); // a light agent has no tools

    // Disconnected: it stops acting, its card stays until it is removed.
    assert.deepEqual((await ctl("DELETE", "/launch/wake")).body, { id: "wake", stopped: true });
    assert.equal((await ctl("GET", "/agents/wake/.well-known/agent-card.json", undefined, null)).status, 200);
    assert.equal((await ctl("POST", "/run/wake")).status, 409);
    assert.deepEqual((await ctl("GET", "/health")).body.deployed, ["wake"]);
    assert.deepEqual((await ctl("DELETE", "/deploy/wake")).body, { id: "wake", removed: true });
    assert.equal((await ctl("GET", "/agents/wake/.well-known/agent-card.json", undefined, null)).status, 404);
    assert.equal(existsSync(join(dir, "generated/wake")), false);
  });

  test("chats in-process with any hosted agent", async () => {
    const r = await ctl("POST", "/chat", { id: "root", port: rootPort, session: "hub-u1", message: "거실 TV 상태 알려 줘" });
    assert.deepEqual(r, { status: 200, body: { reply: "네" } });
    assert.deepEqual(llm.calls.at(-1)!.body.tools.map((t: any) => t.function.name), ["a2a_status", "a2a_control"]);
    assert.equal((await ctl("POST", "/chat", { id: "nobody", message: "hi" })).status, 404);
    assert.equal((await ctl("POST", "/chat", { id: "root", message: " " })).status, 400);
    assert.equal((await ctl("POST", "/chat", { id: "root", message: "가".repeat(2001) })).status, 400);
  });

  test("stops and starts any agent; stopping closes idle keep-alive sockets too", async () => {
    const agent = new Agent({ keepAlive: true });
    await new Promise<void>((resolve) =>
      request({ port: rootPort, path: "/plugins/a2a/.well-known/agent-card.json", agent }, (res) => res.resume().on("end", () => resolve())).end(),
    );
    const t0 = Date.now();
    assert.deepEqual((await ctl("POST", "/agents/root/stop")).body, { id: "root", stopped: true, running: false });
    assert.ok(Date.now() - t0 < 1000);
    await assert.rejects(cardAt(rootPort));
    assert.deepEqual((await ctl("GET", "/health")).body.agents, []);
    assert.deepEqual((await ctl("POST", "/agents/root/start")).body, { id: "root", running: true });
    assert.equal((await cardAt(rootPort)).status, 200);
    assert.equal((await ctl("POST", "/agents/nobody/start")).status, 404);
    agent.destroy();
  });
});

describe("recover", () => {
  test("starts the Studio agents whose token the Hub still accepts and forgets the others", async () => {
    const agentsDir = tempDir();
    const homeDir = tempDir();
    homeAgents(agentsDir, await freePort());
    const port = await freePort(19400, 24999);
    writeTree(agentsDir, {
      "generated/alive/openclaw.json5": studioProfile("alive", port, [LAMP]),
      "generated/alive/AGENTS.md": "#",
      "generated/gone/agent.json": JSON.stringify({ id: "gone", kind: "assistant", name: "gone", description: "" }),
      "generated/gone/AGENTS.md": "#",
    });
    writeTree(homeDir, { "state/alive/agent-token": "alive-token-0123456789", "state/gone/agent-token": "gone-token-0123456789" });
    hubTokens["alive-token-0123456789"] = "alive";
    hubDownFor = 2; // the Hub answers only on the third try
    const r = runnerFor(agentsDir, homeDir);
    try {
      await r.recover();
      assert.deepEqual(r.running(), ["alive"]);
      assert.deepEqual(r.deployed(), ["gone"]); // its card stays; it no longer acts
      assert.equal((await cardAt(port)).status, 200);
      assert.equal(existsSync(join(homeDir, "state/gone/agent-token")), false);
      assert.equal(existsSync(join(homeDir, "state/alive/agent-token")), true);
    } finally {
      await r.close();
    }
  });
});

describe("custom agents attached to the home", () => {
  test("the home reads the card at the address the person gives (the Hub only passes the request on)", async () => {
    const desk = await fakeService(({ method, path }) =>
      method === "GET" && path === "/.well-known/agent-card.json"
        ? { body: { name: "Desktop", supportedInterfaces: [{ url: "http://127.0.0.1:9/a2a/v1", protocolBinding: "JSONRPC", protocolVersion: "1.0" }], skills: [] } }
        : { status: 404 },
    );
    try {
      assert.equal((await ctl("GET", "/custom-agents", undefined, null)).status, 401);
      const made = await ctl("POST", "/custom-agents", { url: desk.url });
      assert.equal(made.status, 201, JSON.stringify(made.body));
      assert.equal(made.body.id, "custom-desktop");
      assert.deepEqual((await ctl("GET", "/custom-agents")).body.agents.map((a: any) => a.id), ["custom-desktop"]);
      assert.ok(existsSync(join(home, "state", "custom-agents.json")));
      const refused = await ctl("POST", "/custom-agents", { url: "http://169.254.169.254/latest" });
      assert.equal(refused.status, 422);
      assert.equal((await ctl("POST", "/custom-agents", { url: 42 })).status, 400);
      assert.equal((await ctl("DELETE", "/custom-agents/custom-desktop")).status, 200);
      assert.equal((await ctl("DELETE", "/custom-agents/custom-desktop")).status, 404);
    } finally {
      await desk.close();
    }
  });
});
