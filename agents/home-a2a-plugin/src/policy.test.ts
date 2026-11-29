// Value checks (core.checkAction, spec 3) and `deny.values` policies (spec 4.4), as the LG Home Agent uses them.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { checkAction, checkPolicy, loggable, type Policy } from "./core.ts";
import { createAgent, type Config } from "./agent.ts";

const SLEEP = "input_boolean.bedroom_sleep_mode";
const ANNOUNCE = "input_select.living_announcement";
const MUSIC = "input_select.living_music";
const TV = "input_boolean.living_tv";
const TEMP = "input_number.bedroom_ac_temperature";
const message = "침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요";
const sleepPolicies: Policy[] = [
  { when: { entity: SLEEP, state: "on" }, deny: { devices: [ANNOUNCE], values: ["meal_warning", "workout_start", "bedtime", "morning_tip"] }, reason_code: "SAFETY_POLICY", message },
  { when: { entity: SLEEP, state: "on" }, deny: { devices: [MUSIC], values: ["upbeat", "moderate", "calm"] }, reason_code: "SAFETY_POLICY", message },
];

describe("checkAction", () => {
  it("accepts the shapes of spec 3", () => {
    for (const a of [
      { device: TV, command: "TURN_ON" },
      { device: TV, command: "TURN_OFF", value: null },
      { device: MUSIC, command: "SET", value: "calm" },
      { device: "input_select.x", command: "SET", value: "a.b-c_9" },
      { device: TEMP, command: "SET", value: 26 },
      { device: TEMP, command: "SET", value: -0.5 },
      { command: "ENERGY_SAVING" },
      { command: "ENERGY_SAVING", device: null },
    ])
      expect(checkAction(a)).toBeNull();
  });

  it("refuses everything else with BAD_REQUEST", () => {
    for (const a of [
      null, "TURN_ON", [], {}, { command: "TOGGLE", device: TV },
      { command: "TURN_ON" }, { command: "TURN_ON", device: MUSIC }, { command: "TURN_ON", device: "light.living" },
      { command: "TURN_ON", device: "input_boolean.Living_TV" }, { command: "TURN_ON", device: "input_boolean." },
      { command: "SET", device: TV, value: "on" },
      { command: "SET", device: MUSIC }, { command: "SET", device: MUSIC, value: 3 }, { command: "SET", device: MUSIC, value: "Calm" },
      { command: "SET", device: MUSIC, value: "very calm" }, { command: "SET", device: MUSIC, value: "a".repeat(33) }, { command: "SET", device: MUSIC, value: "" },
      { command: "SET", device: TEMP, value: "26" }, { command: "SET", device: TEMP, value: true }, { command: "SET", device: TEMP, value: Number.NaN },
      { command: "SET", device: TEMP, value: Number.POSITIVE_INFINITY }, { command: "SET", device: TEMP, value: null },
      { command: "ENERGY_SAVING", device: TV }, { command: "ENERGY_SAVING", value: 1 },
    ])
      expect(checkAction(a)?.reason_code).toBe("BAD_REQUEST");
  });

  it("never repeats a wrong value in its message, and loggable drops it", () => {
    const secret = "dentist-at-3pm";
    expect(checkAction({ command: "SET", device: MUSIC, value: `${secret} x` })?.message).not.toContain(secret);
    expect(loggable({ command: "SET", device: MUSIC, value: `${secret} x` })).toEqual({ command: "SET", device: MUSIC });
    expect(loggable({ command: "SET", device: `input_select.${secret} x`, value: "calm" })).toEqual({ command: "SET" });
    expect(loggable({ command: "SET", device: MUSIC, value: "calm" })).toEqual({ command: "SET", device: MUSIC, value: "calm" });
    expect(loggable("junk")).toBeUndefined();
  });
});

describe("deny.values", () => {
  const on = { [SLEEP]: "on" };
  it("denies only a SET to one of the listed values while the condition holds", () => {
    expect(checkPolicy({ device: ANNOUNCE, command: "SET", value: "morning_tip" }, sleepPolicies, on)?.reason_code).toBe("SAFETY_POLICY");
    expect(checkPolicy({ device: MUSIC, command: "SET", value: "calm" }, sleepPolicies, on)?.message).toBe(message);
    expect(checkPolicy({ device: MUSIC, command: "SET", value: "silent" }, sleepPolicies, on)).toBeNull();
    expect(checkPolicy({ device: ANNOUNCE, command: "SET", value: "none" }, sleepPolicies, on)).toBeNull();
    expect(checkPolicy({ device: TV, command: "TURN_ON" }, sleepPolicies, on)).toBeNull();
    expect(checkPolicy({ device: ANNOUNCE, command: "SET", value: "morning_tip" }, sleepPolicies, { [SLEEP]: "off" })).toBeNull();
    const temp: Policy = { when: { entity: SLEEP, state: "on" }, deny: { devices: [TEMP], values: [18] }, message: "cold" };
    expect(checkPolicy({ device: TEMP, command: "SET", value: 18 }, [temp], on)?.reason_code).toBe("SAFETY_POLICY");
    expect(checkPolicy({ device: TEMP, command: "SET", value: 26 }, [temp], on)).toBeNull();
  });
});

describe("LG Home Agent with the sleep policy", () => {
  let home: Record<string, string>;
  let reads: string[];
  let logged: Record<string, any>[];
  const lines: string[] = [];
  const root = () =>
    createAgent({
      agentId: "root", name: "LG Home Agent", role: "home", publicUrl: "http://root", peers: {},
      tokens: { root: "t-root", diet: "t-diet" }, requestAcl: { diet: [ANNOUNCE, MUSIC] },
      gatewayUrl: "http://gateway", collectorUrl: "http://collector", owned: [ANNOUNCE, MUSIC, TV, SLEEP],
      policies: sleepPolicies, logFile: undefined,
    } as Config, { info: (m: string) => void lines.push(m), warn: (m: string) => void lines.push(m) });

  beforeEach(() => {
    home = { [SLEEP]: "on", [ANNOUNCE]: "none", [MUSIC]: "silent", [TV]: "off" };
    reads = [];
    logged = [];
    lines.length = 0;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      const reply = (b: unknown) => new Response(JSON.stringify(b), { status: 200 });
      if (url.startsWith("http://collector")) return logged.push(JSON.parse(String(init!.body))), reply({});
      const m = url.match(/\/api\/states\/(.+)$/);
      if (m) return reads.push(m[1]), reply({ state: home[m[1]] });
      const { entity_id, option } = JSON.parse(String(init!.body));
      home[entity_id] = url.endsWith("turn_on") ? "on" : url.endsWith("turn_off") ? "off" : option;
      return reply([]);
    });
  });

  it("refuses the morning tip while the bedroom sleeps, allows silence, and reads the sleep mode through the Gateway", async () => {
    const tip = await root().inbound("t-diet", { type: "device.control", request_id: "ev1-0700", action: { device: ANNOUNCE, command: "SET", value: "morning_tip" } });
    expect(tip).toMatchObject({ accepted: false, reason_code: "SAFETY_POLICY", request_id: "ev1-0700" });
    expect(home[ANNOUNCE]).toBe("none");
    expect(reads).toEqual([SLEEP]);

    expect((await root().inbound("t-diet", { type: "device.control", action: { device: MUSIC, command: "SET", value: "silent" } })).accepted).toBe(true);
    reads = [];
    expect((await root().control({ device: TV, command: "TURN_ON" })).accepted).toBe(true);
    expect(reads).toEqual([]); // no policy is about the TV: no state to read

    home[SLEEP] = "off";
    expect((await root().inbound("t-diet", { type: "device.control", action: { device: ANNOUNCE, command: "SET", value: "morning_tip" } })).accepted).toBe(true);
  });

  it("logs no value that failed the checks, before or after the ACL", async () => {
    const secret = "blood-sugar-212";
    const bad = await root().inbound("t-diet", { type: "device.control", action: { device: MUSIC, command: "SET", value: `${secret} mg` } });
    expect(bad.reason_code).toBe("BAD_REQUEST");
    const denied = await root().inbound("t-diet", { type: "device.control", action: { device: `input_select.${secret}`, command: "SET", value: secret } });
    expect(denied.reason_code).toBe("UNAUTHORIZED");
    await vi.waitFor(() => expect(logged).toHaveLength(2));
    expect(JSON.stringify(logged)).not.toContain(secret);
    expect(lines.join("\n")).not.toContain(secret);
    expect(JSON.stringify([bad, denied])).not.toContain(secret);
  });
});
