// src/tools.ts (role gating, the profile's `tools` allowlist, argument checks) and the OpenClaw adapter (index.ts).
import { describe, expect, it, vi } from "vitest";
import plugin from "../index.ts";
import { createAgent, type Config } from "./agent.ts";
import { BASE } from "./http.ts";
import { checkArgs, toolsFor } from "./tools.ts";

const quiet = { info() {}, warn() {} };
const base = { publicUrl: "http://a/plugins/a2a", peers: { root: "http://root" }, tokens: {}, logFile: undefined };
const cfgOf = (extra: Partial<Config>) => ({ ...base, agentId: "a", role: "room", ...extra }) as Config;
const names = (cfg: Config) => toolsFor(cfg, createAgent(cfg, quiet)).map((t) => t.name);

describe("tools", () => {
  it("depend on the role", () => {
    expect(names(cfgOf({ role: "external", provides: ["presence"] }))).toEqual(["a2a_status", "a2a_request", "a2a_publish"]);
    expect(names(cfgOf({ role: "room" }))).toEqual(["a2a_status", "a2a_request", "a2a_control", "a2a_query"]);
    expect(names(cfgOf({ role: "home" }))).toEqual(["a2a_status", "a2a_request", "a2a_control", "a2a_query", "a2a_home_energy_saving"]);
  });

  it("are narrowed by the profile's `tools` list", () => {
    expect(names(cfgOf({ role: "home", tools: ["a2a_control", "a2a_status", "no_such_tool"] }))).toEqual(["a2a_status", "a2a_control"]);
    expect(names(cfgOf({ role: "room", tools: [] }))).toEqual([]);
    expect(names(cfgOf({ role: "external", tools: ["a2a_control"] }))).toEqual([]); // the list cannot add a tool the role lacks
  });

  it("describe their parameters as plain JSON Schema and check a model's arguments", () => {
    const [control] = toolsFor(cfgOf({ role: "home", tools: ["a2a_control"] }), createAgent(cfgOf({ role: "home" }), quiet));
    expect(JSON.parse(JSON.stringify(control.parameters))).toEqual(control.parameters);
    expect(control.parameters).toMatchObject({ type: "object", required: ["device", "command"] });
    expect(checkArgs(control, { device: "input_boolean.living_tv", command: "TURN_ON" })).toEqual([]);
    expect(checkArgs(control, { command: "TURN_ON", value: 1 }).length).toBeGreaterThan(0); // no device: refused before running
    expect(checkArgs(control, { command: "ENERGY_SAVING" }).length).toBeGreaterThan(0); // its own tool
    expect(checkArgs(control, { device: "input_boolean.living_tv", command: "TOGGLE" }).length).toBeGreaterThan(0);
    expect(checkArgs(control, "not an object").length).toBeGreaterThan(0);
  });

  it("say how a right call looks when the model's call was malformed", async () => {
    const cfg = cfgOf({ role: "home" });
    const agent = createAgent(cfg, quiet);
    vi.spyOn(agent, "control").mockResolvedValue({ accepted: false, reason_code: "BAD_REQUEST", message: "SET needs an option name" });
    const control = toolsFor(cfg, agent).find((t) => t.name === "a2a_control")!;
    const r: any = await control.run({ device: "input_select.living_light_scene", command: "SET" });
    expect(r.hint).toContain("input_select.living_light_scene");
    expect(r.hint).toContain('"command": "SET"');
  });

  it("turn a number the model wrote as text into a number for input_number devices", async () => {
    const cfg = cfgOf({ role: "home" });
    const agent = createAgent(cfg, quiet);
    const spy = vi.spyOn(agent, "control").mockResolvedValue({ accepted: true, reason_code: "OK", message: "" });
    const control = toolsFor(cfg, agent).find((t) => t.name === "a2a_control")!;
    await control.run({ device: "input_number.bedroom_ac_temperature", command: "SET", value: "26" });
    await control.run({ device: "input_select.living_music", command: "SET", value: "26" });
    expect(spy.mock.calls.map((c) => c[0].value)).toEqual([26, "26"]);
  });
});

describe("OpenClaw adapter (index.ts)", () => {
  const fakeApi = (pluginConfig: unknown) => {
    const api = {
      pluginConfig,
      logger: { ...quiet, warn: vi.fn() },
      routes: [] as any[],
      services: [] as any[],
      tools: [] as any[],
      registerHttpRoute: (r: unknown) => api.routes.push(r),
      registerService: (s: unknown) => api.services.push(s),
      registerTool: (t: unknown) => api.tools.push(t),
    };
    return api;
  };

  it("registers the A2A route, the subscription service and the allowed tools", async () => {
    const api = fakeApi(cfgOf({ agentId: "root", name: "LG Home Agent", role: "home", tools: ["a2a_status", "a2a_control"] }));
    plugin.register(api);
    expect(api.routes).toMatchObject([{ path: BASE, auth: "plugin", match: "prefix" }]);
    expect(typeof api.routes[0].handler).toBe("function");
    expect(api.services.map((s) => s.id)).toEqual(["home-a2a-subscriptions"]);
    expect(api.tools.map((t) => t.name)).toEqual(["a2a_status", "a2a_control"]);
    const out = await api.tools[0].execute("call-1", {});
    expect(out.content[0].type).toBe("text");
    expect(out.details).toMatchObject({ agentId: "root", role: "home" });
  });

  it("stays off without an agentId", () => {
    const api = fakeApi({});
    plugin.register(api);
    expect(api.logger.warn).toHaveBeenCalled();
    expect(api.routes).toEqual([]);
  });
});
