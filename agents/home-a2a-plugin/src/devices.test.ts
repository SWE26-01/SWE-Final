// src/devices.ts (Gateway services per command) and how the agent turns Gateway answers into reason codes.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createAgent, type Config } from "./agent.ts";
import { deviceClient, serviceFor } from "./devices.ts";

const TV = "input_boolean.living_tv";
const MUSIC = "input_select.living_music";
const TEMP = "input_number.bedroom_ac_temperature";
const quiet = { info() {}, warn() {} };

let calls: { url: string; body: any }[];
let answer: (url: string) => Response;
beforeEach(() => {
  calls = [];
  answer = (url) => new Response(JSON.stringify(url.includes("/states/") ? { state: "off" } : []), { status: 200 });
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    return answer(url);
  });
});

describe("Gateway services", () => {
  it("map each command to the service of the device's domain", () => {
    expect(serviceFor({ device: TV, command: "TURN_ON" })).toEqual({ domain: "input_boolean", service: "turn_on", data: {} });
    expect(serviceFor({ device: TV, command: "TURN_OFF" })).toEqual({ domain: "input_boolean", service: "turn_off", data: {} });
    expect(serviceFor({ device: MUSIC, command: "SET", value: "calm" })).toEqual({ domain: "input_select", service: "select_option", data: { option: "calm" } });
    expect(serviceFor({ device: TEMP, command: "SET", value: 26.5 })).toEqual({ domain: "input_number", service: "set_value", data: { value: 26.5 } });
    expect(serviceFor({ device: MUSIC, command: "TURN_ON" })).toBeNull();
    expect(serviceFor({ device: TV, command: "SET", value: "x" })).toBeNull();
    expect(serviceFor({ command: "ENERGY_SAVING" })).toBeNull();
  });

  it("are called with the entity and a number for input_number", async () => {
    const gw = deviceClient("http://gateway", "t", [MUSIC, TEMP]);
    await gw.apply({ device: MUSIC, command: "SET", value: "calm" });
    await gw.apply({ device: TEMP, command: "SET", value: 26 });
    expect(calls).toEqual([
      { url: "http://gateway/api/services/input_select/select_option", body: { entity_id: MUSIC, option: "calm" } },
      { url: "http://gateway/api/services/input_number/set_value", body: { entity_id: TEMP, value: 26 } },
    ]);
    await expect(gw.apply({ device: TV, command: "TURN_ON" })).rejects.toThrow(/non-owned/);
  });
});

describe("Gateway answers", () => {
  const root = () =>
    createAgent({ agentId: "root", role: "home", publicUrl: "http://root", peers: {}, tokens: { root: "t-root" }, gatewayUrl: "http://gateway", owned: [TV, TEMP], logFile: undefined } as Config, quiet);

  it("a value the Gateway refuses (400) is BAD_REQUEST; other failures are EXECUTION_FAILED", async () => {
    answer = () => new Response(JSON.stringify({ message: "out of range" }), { status: 400 });
    expect((await root().control({ device: TEMP, command: "SET", value: 40 })).reason_code).toBe("BAD_REQUEST");
    for (const status of [403, 500, 503]) {
      answer = () => new Response("{}", { status });
      expect((await root().control({ device: TV, command: "TURN_ON" })).reason_code).toBe("EXECUTION_FAILED");
    }
  });

  it("a malformed action never reaches the Gateway", async () => {
    const r = await root().control({ device: TEMP, command: "SET", value: "warm" as any });
    expect(r.reason_code).toBe("BAD_REQUEST");
    expect(calls).toEqual([]);
  });
});
