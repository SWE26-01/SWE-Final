// The LG Home Agent's profile served by host.ts on a real ephemeral port: A2A v1.0 with the plugin's
// rules, and the OpenAI-compatible chat behind the gateway token.
import assert from "node:assert/strict";
import { request } from "node:http";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { createChat } from "./chat.ts";
import { ANNOUNCE, SLEEP, TEMP, TV, a2a, fakeGateway, fakeService, freePort, homeAgents, quiet, tempDir } from "./fixtures.ts";
import { type Hosted, startHost } from "./host.ts";
import { loadProfile } from "./profile.ts";

const states: Record<string, string> = { [TV]: "off", [ANNOUNCE]: "none", [SLEEP]: "off", [TEMP]: "24" };
let gateway: Awaited<ReturnType<typeof fakeGateway>>;
let llm: Awaited<ReturnType<typeof fakeService>>;
let root: Hosted;
let port: number;
let base: string;

before(async () => {
  gateway = await fakeGateway(states);
  llm = await fakeService(() => ({ body: { choices: [{ message: { role: "assistant", content: "거실 TV는 꺼져 있어요." } }] } }));
  port = await freePort();
  const dir = tempDir();
  homeAgents(dir, port);
  const env = { AGENT_TOKEN_ROOT: "t-root", AGENT_TOKEN_PROBE: "t-probe", AGENT_TOKEN_TESTER: "t-tester", OPENCLAW_GATEWAY_TOKEN: "gw-secret", DEVICE_GATEWAY_URL: gateway.url };
  const profile = loadProfile(join(dir, "internal/root"), { agentsDir: dir, env });
  root = await startHost(profile, { chat: createChat({ apiKey: "k", llmUrl: llm.url }), logger: quiet });
  base = `http://127.0.0.1:${port}/plugins/a2a`;
});
after(async () => {
  await root.close();
  await gateway.close();
  await llm.close();
});

describe("A2A on the agent's port", () => {
  test("serves the standard Agent Card with the profile's name and devices", async () => {
    const card: any = await (await fetch(`${base}/.well-known/agent-card.json`)).json();
    assert.equal(card.name, "LG Home Agent");
    assert.equal(card.supportedInterfaces[0].url, `${base}/a2a/v1`);
    assert.ok(card.skills[0].tags.includes(`device:${TV}`));
    assert.equal((await fetch(`${base}/.well-known/agent.json`)).status, 200);
  });

  test("runs an allowed request through the Gateway with the agent's own token", async () => {
    const r = await a2a(base, "t-tester", { type: "device.control", request_id: "ev1-1950", action: { device: TV, command: "TURN_ON" } });
    assert.equal(r.state, "TASK_STATE_COMPLETED");
    assert.equal(r.data.reason_code, "OK");
    assert.equal(r.data.request_id, "ev1-1950");
    assert.equal(states[TV], "on");
    const set = await a2a(base, "t-tester", { type: "device.control", action: { device: TEMP, command: "SET", value: 26 } });
    assert.equal(set.data.reason_code, "OK");
    assert.deepEqual(gateway.calls.filter((c) => c.method === "POST").map((c) => [c.auth, c.path, c.body]), [
      ["Bearer t-root", "/api/services/input_boolean/turn_on", { entity_id: TV }],
      ["Bearer t-root", "/api/services/input_number/set_value", { entity_id: TEMP, value: 26 }],
    ]);
  });

  test("refuses a bad token, a probe without grants, a malformed value and a policy violation", async () => {
    const tv = { type: "device.control", action: { device: TV, command: "TURN_OFF" } };
    for (const token of ["bad-token", "t-probe"]) {
      const r = await a2a(base, token, tv);
      assert.equal(r.state, "TASK_STATE_REJECTED");
      assert.equal(r.data.reason_code, "UNAUTHORIZED");
    }
    assert.equal((await a2a(base, "t-tester", { type: "device.control", action: { device: TEMP, command: "SET", value: "26" } })).data.reason_code, "BAD_REQUEST");
    states[SLEEP] = "on";
    const tip = await a2a(base, "t-tester", { type: "device.control", action: { device: ANNOUNCE, command: "SET", value: "morning_tip" } });
    assert.equal(tip.data.reason_code, "SAFETY_POLICY");
    assert.equal(states[ANNOUNCE], "none");
    states[SLEEP] = "off";
    assert.equal((await a2a(base, "t-tester", {}, "GetTask")).error.code, -32004);
  });
});

describe("chat on the agent's port", () => {
  const ask = (auth: string | null, body: unknown) =>
    fetch(`http://127.0.0.1:${port}/v1/chat/completions`, {
      method: "POST",
      headers: { "content-type": "application/json", ...(auth ? { authorization: auth } : {}) },
      body: JSON.stringify(body),
    });
  const hello = { model: "openclaw", user: "conv:demo", messages: [{ role: "user", content: "거실 TV 켜져 있어?" }] };

  test("needs the gateway token", async () => {
    assert.equal((await ask(null, hello)).status, 401);
    assert.equal((await ask("Bearer wrong", hello)).status, 401);
    assert.equal((await ask("Bearer gw-secre", hello)).status, 401);
    assert.equal((await ask("gw-secret", hello)).status, 401);
  });

  test("answers in the OpenAI shape, with the agent's tools offered to the model", async () => {
    const res = await ask("Bearer gw-secret", hello);
    assert.equal(res.status, 200);
    const body: any = await res.json();
    assert.equal(body.object, "chat.completion");
    assert.equal(body.choices[0].message.content, "거실 TV는 꺼져 있어요.");
    const sent = llm.calls.at(-1)!.body;
    assert.deepEqual(sent.tools.map((t: any) => t.function.name), ["a2a_status", "a2a_control"]);
    assert.equal(sent.tools[1].function.parameters.type, "object");
    assert.match(sent.messages[0].content, /^# LG Home Agent/);
  });

  test("refuses streaming, empty or malformed requests, and other paths", async () => {
    assert.equal((await ask("Bearer gw-secret", { ...hello, stream: true })).status, 400);
    assert.equal((await ask("Bearer gw-secret", { messages: [] })).status, 400);
    assert.equal((await ask("Bearer gw-secret", { messages: [{ role: "assistant", content: "x" }] })).status, 400);
    assert.equal((await fetch(`http://127.0.0.1:${port}/v1/models`)).status, 404);
  });
});

describe("closing", () => {
  test("closes the port, idle keep-alive connections included", async () => {
    const p = await freePort();
    const dir = tempDir();
    homeAgents(dir, p);
    const env = { AGENT_TOKEN_ROOT: "t-root", AGENT_TOKEN_PROBE: "t-probe", OPENCLAW_GATEWAY_TOKEN: "gw" };
    const other = await startHost(loadProfile(join(dir, "internal/root"), { agentsDir: dir, env }), { chat: createChat({ apiKey: "", llmUrl: llm.url }), logger: quiet });
    // An idle keep-alive socket, as fetch() leaves behind.
    const agent = new (await import("node:http")).Agent({ keepAlive: true });
    await new Promise<void>((resolve) =>
      request({ port: p, path: "/plugins/a2a/.well-known/agent-card.json", agent }, (res) => res.resume().on("end", () => resolve())).end(),
    );
    const t0 = Date.now();
    await other.close();
    assert.ok(Date.now() - t0 < 1000, "idle sockets do not hold the close");
    await assert.rejects(fetch(`http://127.0.0.1:${p}/plugins/a2a/.well-known/agent-card.json`));
    agent.destroy();
  });
});
