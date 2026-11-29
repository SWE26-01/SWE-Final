// Home asks the Hub who owns a device now, even one in its own `owned` list (spec 4.3), and honours
// the user's `request:<entity>` grants for Hub-connected agents; other roles do not (spec 4.4).
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createAgent, type Config } from "./agent.ts";
import { readData, taskResult } from "./a2a.ts";

const TV = "input_boolean.living_tv";
const MUSIC = "input_select.living_music";
const ANNOUNCE = "input_select.living_announcement";
const LIGHT = "input_boolean.living_light";
const HUB = "http://hub";
const GATEWAY = "http://gateway";
const quiet = { info() {}, warn() {} };
const tokens = { root: "t-root", probe: "t-probe" };
const base = { tokens, gatewayUrl: GATEWAY, hubUrl: HUB, logFile: undefined };

let hub: { down: boolean; tokens: Record<string, string>; grants: Record<string, string[]>; peers: Record<string, string>; owners: Record<string, string | null> };
let home: Record<string, string>;
let gatewayCalls: string[];
let agents: Record<string, ReturnType<typeof createAgent>>;
let cardFetches: { inFlight: number; max: number };

beforeEach(() => {
  hub = {
    down: false,
    tokens: { "hub-diet": "diet", "hub-studio": "studio_a" },
    grants: { diet: [`request:${ANNOUNCE}`, `request:${TV}`] },
    peers: { studio_a: "http://studio_a" },
    owners: { [TV]: "studio_a", [MUSIC]: null, [ANNOUNCE]: "root", [LIGHT]: "root" },
  };
  home = { [TV]: "off", [MUSIC]: "silent", [ANNOUNCE]: "none", [LIGHT]: "off" };
  gatewayCalls = [];
  cardFetches = { inFlight: 0, max: 0 };
  agents = {
    root: createAgent({ ...base, agentId: "root", name: "LG Home Agent", role: "home", publicUrl: "http://root", peers: { root: "http://root" },
      owned: [TV, MUSIC, ANNOUNCE, LIGHT], requestAcl: {} } as Config, quiet),
    // A Studio agent the user connected as the TV's owner (its own Hub token).
    studio_a: createAgent({ ...base, agentId: "studio_a", token: "hub-studio", role: "room", publicUrl: "http://studio_a", peers: {},
      owned: [TV], requestAcl: { root: ["*"] } } as Config, quiet),
  };
  const byUrl: Record<string, string> = { "http://root": "root", "http://studio_a": "studio_a" };

  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const reply = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
    const auth = String((init?.headers as any)?.authorization ?? "").replace("Bearer ", "");
    if (url.startsWith(HUB)) {
      if (hub.down) throw new TypeError("fetch failed");
      const path = url.slice(HUB.length);
      if (path === "/tokens/verify") {
        const id = hub.tokens[JSON.parse(String(init!.body)).token];
        return reply({ active: !!id, agent_id: id ?? null, permissions: hub.grants[id] ?? [] });
      }
      if (path === "/runtime/peers") return reply(hub.peers);
      if (path === "/ownership") return reply(hub.owners);
      return reply({}, 404);
    }
    if (url.startsWith(GATEWAY)) {
      const m = url.match(/states\/(.+)$/);
      if (m) return reply({ state: home[m[1]] ?? "off" });
      gatewayCalls.push(`${auth} ${url.slice(GATEWAY.length)}`);
      const { entity_id, option } = JSON.parse(String(init!.body));
      home[entity_id] = url.endsWith("turn_on") ? "on" : url.endsWith("turn_off") ? "off" : option;
      return reply([]);
    }
    if (url.endsWith("agent-card.json") && /^http:\/\/(a|b)\//.test(url)) {
      cardFetches.max = Math.max(cardFetches.max, ++cardFetches.inFlight);
      await new Promise((r) => setTimeout(r, 20));
      cardFetches.inFlight--;
      return reply({ name: url[7], skills: [{ id: "device.control", tags: ["room", `device:input_boolean.${url[7]}_lamp`] }] });
    }
    const a = agents[byUrl[url.replace(/\/(a2a\/v1|\.well-known\/agent-card\.json)$/, "")]];
    if (!a) throw new TypeError("fetch failed");
    if (url.endsWith("agent-card.json")) return reply(a.card);
    const rpc = JSON.parse(String(init!.body));
    const r = await a.inbound(auth, readData(rpc.params)!);
    return reply(taskResult(rpc.id, undefined, r, r.accepted));
  });
});

/** Run `fn` with the clock moved past the Hub cache ttl. */
async function afterHubTtl<T>(fn: () => Promise<T>): Promise<T> {
  const spy = vi.spyOn(Date, "now").mockReturnValue(Date.now() + 5001);
  try {
    return await fn();
  } finally {
    spy.mockRestore();
  }
}

describe("Hub-first ownership at Home", () => {
  it("asks the Hub even for its own devices: another owner gets the request, no owner means NOT_OWNER", async () => {
    expect(await agents.root.control({ device: TV, command: "TURN_ON" })).toMatchObject({ accepted: true, delegated_to: "studio_a" });
    expect(gatewayCalls).toEqual(["hub-studio /api/services/input_boolean/turn_on"]); // the owner moved it, with its own token

    expect(await agents.root.control({ device: MUSIC, command: "SET", value: "calm" })).toMatchObject({ accepted: false, reason_code: "NOT_OWNER" });
    expect(home[MUSIC]).toBe("silent");

    expect(await agents.root.control({ device: ANNOUNCE, command: "SET", value: "meal_warning" })).toMatchObject({ accepted: true, reason_code: "OK" });
    expect(gatewayCalls.at(-1)).toBe("t-root /api/services/input_select/select_option");
  });

  it("falls back to its own list when the Hub is down or does not know the device", async () => {
    hub.down = true;
    expect(await afterHubTtl(() => agents.root.control({ device: MUSIC, command: "SET", value: "calm" }))).toMatchObject({ accepted: true });
    expect(home[MUSIC]).toBe("calm");
    hub.down = false;
    delete hub.owners[LIGHT];
    expect(await afterHubTtl(() => agents.root.control({ device: LIGHT, command: "TURN_ON" }))).toMatchObject({ accepted: true });
    expect(gatewayCalls.at(-1)).toBe("t-root /api/services/input_boolean/turn_on");
  });

  it("reads the room agents' cards in parallel when it must discover an owner", async () => {
    hub.down = true;
    const root = createAgent({ ...base, hubUrl: "", agentId: "root", role: "home", publicUrl: "http://root",
      peers: { a: "http://a", b: "http://b" }, owned: [] } as Config, quiet);
    expect(await root.control({ device: "input_boolean.zz_lamp", command: "TURN_ON" })).toMatchObject({ reason_code: "NOT_OWNER" });
    expect(cardFetches.max).toBe(2);
  });
});

describe("request: grants", () => {
  const ask = (to: string, action: Record<string, unknown>) =>
    agents[to].inbound("hub-diet", { type: "device.control", request_id: "ev1-1930", action });

  it("let a Hub-connected agent ask Home for exactly the approved devices", async () => {
    expect(await ask("root", { device: ANNOUNCE, command: "SET", value: "meal_warning" })).toMatchObject({ accepted: true, reason_code: "OK", request_id: "ev1-1930" });
    expect(await ask("root", { device: TV, command: "TURN_ON" })).toMatchObject({ accepted: true, delegated_to: "studio_a" });
    expect(await ask("root", { device: MUSIC, command: "SET", value: "upbeat" })).toMatchObject({ accepted: false, reason_code: "UNAUTHORIZED" });
    expect(home[MUSIC]).toBe("silent");
    // A probe with a platform token and no grants gets nothing either.
    expect((await agents.root.inbound("t-probe", { type: "device.control", action: { device: LIGHT, command: "TURN_ON" } })).reason_code).toBe("UNAUTHORIZED");
  });

  it("count only at Home: the device's owner does not take them", async () => {
    expect(await ask("studio_a", { device: TV, command: "TURN_ON" })).toMatchObject({ accepted: false, reason_code: "UNAUTHORIZED" });
    expect(home[TV]).toBe("off");
  });
});
