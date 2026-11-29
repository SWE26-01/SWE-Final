// One request_id follows a request through delegation, execution, energy saving and rules,
// so the Event Collector can show it as one flow.
import { describe, expect, it, vi } from "vitest";
import { createAgent, type Config } from "./agent.ts";
import { readData, taskResult } from "./a2a.ts";
import { Publisher } from "./core.ts";

const LIGHT = "input_boolean.room1_light";
const quiet = { info() {}, warn() {} };
const peers = { root: "http://orch", room1: "http://room1" };
const tokens = { root: "t-o", room1: "t-1", desktop: "t-d" };
const common = { peers, tokens, gatewayUrl: "http://gateway", collectorUrl: "http://collector", logFile: undefined };
const agents = {
  root: createAgent({ ...common, agentId: "root", role: "home", publicUrl: peers.root, owned: [], requestAcl: { desktop: ["*"] } } as Config, quiet),
  room1: createAgent({
    ...common, agentId: "room1", role: "room", publicUrl: peers.room1, owned: [LIGHT], requestAcl: { root: ["*"] },
    energySaving: [{ device: LIGHT, command: "TURN_OFF" }],
    rules: [{ field: "meeting_app_active", equals: true, actions: [{ device: LIGHT, command: "TURN_ON" }] }],
  } as Config, quiet),
};

const logged: Record<string, any>[] = [];
vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
  const reply = (b: unknown) => new Response(JSON.stringify(b), { status: 200 });
  if (url.startsWith("http://collector")) return logged.push(JSON.parse(String(init!.body))), reply({});
  if (url.startsWith("http://gateway")) return reply(url.includes("/states/") ? { state: "on" } : []);
  const id = url.startsWith(peers.room1) ? "room1" : "root";
  if (url.endsWith("agent-card.json")) return reply(agents[id].card);
  const rpc = JSON.parse(String(init!.body));
  const token = String((init!.headers as any).authorization).replace("Bearer ", "");
  const r = await agents[id].inbound(token, readData(rpc.params)!);
  return reply(taskResult(rpc.id, undefined, r, r.accepted));
});

const steps = (flow: string) =>
  logged.filter((e) => String(e.request_id).split("/")[0] === flow).map((e) => `${e.agent} ${e.dir} ${e.request_id}`);

describe("request ids", () => {
  it("a delegated request keeps its id down to the room's execution", async () => {
    await agents.root.inbound("t-d", { type: "device.control", request_id: "req-1", action: { device: LIGHT, command: "TURN_OFF" } });
    expect(steps("req-1")).toEqual([
      "root out req-1",
      "room1 exec req-1",
      "room1 in req-1",
      "root out-result req-1",
      "root in req-1",
    ]);
  });

  it("energy saving gives each room a child id", async () => {
    await agents.root.inbound("t-d", { type: "device.control", request_id: "req-2", action: { command: "ENERGY_SAVING" } });
    expect(steps("req-2")).toEqual(expect.arrayContaining(["room1 exec req-2/room1", "room1 in req-2/room1", "root in req-2"]));
  });

  it("a context request's optional request_id comes back in the answer and in the log", async () => {
    const health = createAgent({ ...common, agentId: "health", role: "external", publicUrl: "http://health", tokens: { ...tokens, workout: "t-w" },
      provides: ["body_state"], fieldAcl: { workout: ["body_state"] } } as Config, quiet);
    await health.publish({ body_state: "caution" });
    const r = await health.inbound("t-w", { type: "context.query", request_id: "ev1-1935", subject: "user1", fields: ["body_state"] });
    expect(r).toMatchObject({ request_id: "ev1-1935", values: { body_state: "caution" } });
    await vi.waitFor(() => expect(steps("ev1-1935")).toEqual(["health in ev1-1935"]));
    expect(await health.inbound("t-w", { type: "context.query", subject: "user1", fields: ["body_state"] })).not.toHaveProperty("request_id");
  });

  it("published updates carry the request_id that caused them", () => {
    const p = new Publisher("health", "user1", ["body_state"], { workout: ["body_state"] });
    p.subscribe("workout", ["body_state"]);
    expect(p.publish({ body_state: "rest" }, 60, Date.now(), "ev1-2000").workout.request_id).toBe("ev1-2000");
    expect(p.publish({ body_state: "ok" }, 60).workout).not.toHaveProperty("request_id");
  });

  it("a rule and the actions it triggers share one id", async () => {
    logged.length = 0;
    const update = { type: "context.update", source: "desktop", subject: "user1", sequence: 1, expires_at: new Date(Date.now() + 6e4).toISOString(), data: { meeting_app_active: true } };
    await agents.room1.inbound("t-d", update);
    await vi.waitFor(() => expect(logged.some((e) => e.dir === "rule")).toBe(true));
    const rule = logged.find((e) => e.dir === "rule")!;
    expect(rule.request_id).toBeTruthy();
    expect(steps(rule.request_id)).toEqual([`room1 exec ${rule.request_id}`, `room1 rule ${rule.request_id}`]);
  });
});
