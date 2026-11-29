// The evening scenario's device requests (docs/evening-scenario.md 4), as scripts/scenario.sh --evening sends
// them, against an LG Home Agent profile shaped like the contract (11 devices, `name`, `tools`, the sleep
// policy with deny.values) on a real port. The Hub (stub) knows the stand-ins' tokens and request: grants.
import assert from "node:assert/strict";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { createChat } from "./chat.ts";
import { type Runner, createRunner } from "./control.ts";
import { a2a, fakeGateway, fakeService, freePort, quiet, tempDir, writeTree } from "./fixtures.ts";

const B = (e: string) => `input_boolean.${e}`;
const S = (e: string) => `input_select.${e}`;
const TEMP = "input_number.bedroom_ac_temperature";
const DEVICES = [B("living_light"), S("living_light_scene"), B("living_tv"), S("living_tv_content"), S("living_tv_speed"), S("living_music"),
  S("living_announcement"), B("bedroom_light"), B("bedroom_ac"), TEMP, B("bedroom_sleep_mode")];
const GRANTS: Record<string, string[]> = {
  diet: [S("living_announcement")],
  health: [S("living_tv_content"), S("living_light_scene"), S("living_music"), B("bedroom_light"), B("bedroom_ac"), TEMP, B("bedroom_sleep_mode")],
  workout: [B("living_tv"), S("living_tv_content"), S("living_tv_speed"), B("living_light"), S("living_light_scene"), S("living_music")],
};
const tokenOf = (n: string) => `hub-token-demo-${n}-0001`;
const states: Record<string, string> = {
  [B("living_light")]: "off", [S("living_light_scene")]: "normal", [B("living_tv")]: "off", [S("living_tv_content")]: "none",
  [S("living_tv_speed")]: "normal", [S("living_music")]: "silent", [S("living_announcement")]: "none", [B("bedroom_light")]: "on",
  [B("bedroom_ac")]: "off", [TEMP]: "24.0", [B("bedroom_sleep_mode")]: "off",
};

let gateway: Awaited<ReturnType<typeof fakeGateway>>;
let hub: Awaited<ReturnType<typeof fakeService>>;
let runner: Runner;
let base: string;

before(async () => {
  gateway = await fakeGateway(states);
  hub = await fakeService(({ path, auth, body }) => {
    if (auth !== "Bearer t-root") return { status: 401 };
    if (path === "/tokens/verify") {
      const n = Object.keys(GRANTS).find((k) => tokenOf(k) === body.token);
      return { body: n ? { active: true, agent_id: `demo_${n}`, connection_id: `c-${n}`, permissions: GRANTS[n].map((d) => `request:${d}`) } : { active: false } };
    }
    if (path === "/ownership") return { body: Object.fromEntries(DEVICES.map((d) => [d, "root"])) };
    if (path === "/runtime/peers") return { body: {} };
    return { status: 404 };
  });
  const port = await freePort();
  const dir = tempDir();
  const sounding = (values: string[]) => JSON.stringify(values);
  writeTree(dir, {
    "gateway.json5": `{ bind: "loopback", auth: { token: "\${OPENCLAW_GATEWAY_TOKEN}" }, http: { endpoints: { chatCompletions: { enabled: true } } } }`,
    "shared.json5": `{ peers: { root: "http://127.0.0.1:${port}/plugins/a2a" }, tokens: { root: "\${AGENT_TOKEN_ROOT}", probe: "\${AGENT_TOKEN_PROBE}" },
      gatewayUrl: "\${DEVICE_GATEWAY_URL:-}", hubUrl: "\${AGENT_HUB_URL:-}", collectorUrl: "", logFile: "" }`,
    "internal/root/openclaw.json5": `{
      gateway: { $include: "../../gateway.json5", port: ${port} },
      plugins: { entries: { "home-a2a": { enabled: true, config: {
        $include: "../../shared.json5",
        agentId: "root", name: "LG Home Agent", role: "home", publicUrl: "http://127.0.0.1:${port}/plugins/a2a",
        owned: ${JSON.stringify(DEVICES)}, requestAcl: {}, tools: ["a2a_status", "a2a_control"],
        policies: [
          { when: { entity: "${B("bedroom_sleep_mode")}", state: "on" }, deny: { devices: ["${S("living_announcement")}"], values: ${sounding(["meal_warning", "workout_start", "bedtime", "morning_tip"])} },
            reason_code: "SAFETY_POLICY", message: "침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요" },
          { when: { entity: "${B("bedroom_sleep_mode")}", state: "on" }, deny: { devices: ["${S("living_music")}"], values: ${sounding(["upbeat", "moderate", "calm"])} },
            reason_code: "SAFETY_POLICY", message: "침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요" },
        ],
      } } } },
    }`,
    "internal/root/AGENTS.md": "# LG Home Agent",
  });
  runner = createRunner({
    agentsDir: dir, home: tempDir(), runtimeToken: "rt-0123456789abcdef", rootUrl: "", publicUrl: "http://agents:18700", logger: quiet, agentLogger: () => quiet,
    env: { AGENT_TOKEN_ROOT: "t-root", AGENT_TOKEN_PROBE: "t-probe", OPENCLAW_GATEWAY_TOKEN: "gw", DEVICE_GATEWAY_URL: gateway.url, AGENT_HUB_URL: hub.url },
    chat: createChat({ apiKey: "", llmUrl: "http://127.0.0.1:9" }),
  });
  await runner.start("root");
  base = `http://127.0.0.1:${port}/plugins/a2a`;
});
after(async () => {
  await runner.close();
  await gateway.close();
  await hub.close();
});

test("the evening timeline: every granted request runs, the morning tip and an ungranted TV are refused", async () => {
  const ask = async (who: string, request_id: string, action: Record<string, unknown>) =>
    (await a2a(base, tokenOf(who), { type: "device.control", request_id, requester: `demo_${who}`, action })).data;
  const set = (device: string, value: string | number) => ({ device, command: "SET", value });
  const steps: [string, string, Record<string, unknown>][] = [
    ["diet", "ev1-1930", set(S("living_announcement"), "meal_warning")],
    ["workout", "ev1-1950", { device: B("living_tv"), command: "TURN_ON" }],
    ["workout", "ev1-1950", set(S("living_tv_content"), "walking")],
    ["workout", "ev1-1950", { device: B("living_light"), command: "TURN_ON" }],
    ["workout", "ev1-1950", set(S("living_light_scene"), "bright")],
    ["workout", "ev1-1950", set(S("living_music"), "upbeat")],
    ["workout", "ev1-2000", set(S("living_tv_speed"), "slow")],
    ["workout", "ev1-2000", set(S("living_music"), "moderate")],
    ["workout", "ev1-2010", set(S("living_tv_content"), "stretching")],
    ["workout", "ev1-2010", set(S("living_light_scene"), "soft")],
    ["health", "ev1-2130", set(S("living_light_scene"), "indirect")],
    ["health", "ev1-2130", set(S("living_music"), "calm")],
    ["health", "ev1-2130", set(S("living_tv_content"), "breathing")],
    ["health", "ev1-2230", { device: B("bedroom_light"), command: "TURN_OFF" }],
    ["health", "ev1-2230", { device: B("bedroom_ac"), command: "TURN_ON" }],
    ["health", "ev1-2230", set(TEMP, 26)],
    ["health", "ev1-2230", { device: B("bedroom_sleep_mode"), command: "TURN_ON" }],
  ];
  for (const [who, rid, action] of steps) {
    const r = await ask(who, rid, action);
    assert.equal(r.reason_code, "OK", `${who} ${rid} ${JSON.stringify(action)}: ${r.message}`);
    assert.equal(r.request_id, rid);
  }
  const tip = await ask("diet", "ev1-0700", set(S("living_announcement"), "morning_tip"));
  assert.equal(tip.reason_code, "SAFETY_POLICY");
  assert.equal(tip.message, "침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요");
  assert.equal((await ask("diet", "ev1-0700/tv", { device: B("living_tv"), command: "TURN_ON" })).reason_code, "UNAUTHORIZED");
  assert.equal((await ask("health", "ev1-0701", set(S("living_music"), "silent"))).reason_code, "OK"); // silence is allowed while asleep
  assert.equal((await ask("health", "ev1-0702", set(TEMP, "26"))).reason_code, "BAD_REQUEST"); // a number must be a number
  assert.equal((await a2a(base, "t-probe", { type: "device.control", action: { device: B("living_light"), command: "TURN_OFF" } })).data.reason_code, "UNAUTHORIZED");

  assert.deepEqual(
    Object.fromEntries(DEVICES.map((d) => [d, states[d]])),
    {
      [B("living_light")]: "on", [S("living_light_scene")]: "indirect", [B("living_tv")]: "on", [S("living_tv_content")]: "breathing",
      [S("living_tv_speed")]: "slow", [S("living_music")]: "silent", [S("living_announcement")]: "meal_warning", [B("bedroom_light")]: "off",
      [B("bedroom_ac")]: "on", [TEMP]: "26", [B("bedroom_sleep_mode")]: "on",
    },
  );
  assert.ok(gateway.calls.filter((c) => c.method === "POST").every((c) => c.auth === "Bearer t-root")); // root moves every device itself
});
