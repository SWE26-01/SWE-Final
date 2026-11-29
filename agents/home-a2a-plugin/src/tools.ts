// The tools an agent's LLM may call: name, description, JSON Schema parameters (typebox) and what runs.
// The OpenClaw plugin entry (../index.ts) registers them with OpenClaw; the runner (../../runner)
// offers them to OpenRouter's tool calling. Which tools exist depends on the role; the profile's
// `tools` list (plugin config) narrows them further.
import { randomUUID } from "node:crypto";
import { Type, type TSchema } from "typebox";
import { Value } from "typebox/value";
import type { Agent, Config } from "./agent.ts";
import { asBoolean, type Action } from "./core.ts";

export type Tool = {
  name: string;
  description: string;
  parameters: TSchema; // plain JSON Schema (type: "object")
  run(params: any): Promise<unknown>;
};

const ActionParams = {
  device: Type.Optional(Type.String({ description: "Device id, e.g. input_boolean.living_tv. Omit for ENERGY_SAVING." })),
  command: Type.Union([Type.Literal("TURN_ON"), Type.Literal("TURN_OFF"), Type.Literal("SET"), Type.Literal("ENERGY_SAVING")]),
  value: Type.Optional(Type.Union([Type.String(), Type.Number()], { description: "For SET: an option name (input_select) or a number (input_number)" })),
};

/** a2a_control: one device of this agent, always named (whole-home energy saving has its own tool). */
const ControlParams = {
  device: Type.String({ description: "Device id from the device table, e.g. input_select.living_light_scene" }),
  command: Type.Union([Type.Literal("TURN_ON"), Type.Literal("TURN_OFF"), Type.Literal("SET")], {
    description: "TURN_ON / TURN_OFF for input_boolean devices, SET with a value for input_select and input_number devices",
  }),
  value: Type.Optional(Type.Union([Type.String(), Type.Number()], { description: "For SET: an option name (input_select) or a number (input_number)" })),
};

const CONTROL_EXAMPLES =
  'Examples: {"device": "input_boolean.living_light", "command": "TURN_ON"}, ' +
  '{"device": "input_select.living_light_scene", "command": "SET", "value": "indirect"}, ' +
  '{"device": "input_number.bedroom_ac_temperature", "command": "SET", "value": 26}';

/** Models sometimes write a number as text ("26"); an input_number device takes a real number. */
function numeric(a: Action): Action {
  const text = typeof a.value === "string" ? a.value.trim() : "";
  return a.device?.startsWith("input_number.") && /^-?\d+(\.\d+)?$/.test(text) ? { ...a, value: Number(text) } : a;
}

export function toolsFor(cfg: Config, agent: Agent): Tool[] {
  const tools: Tool[] = [];
  const add = (name: string, description: string, params: Record<string, TSchema>, run: (p: any) => Promise<unknown>) =>
    tools.push({ name, description, parameters: Type.Object(params), run });

  add("a2a_status", "Show this agent's devices, received context and subscriptions.", {}, () => agent.status());

  add(
    "a2a_request",
    "Ask another agent to control a device (device.control). The target agent decides; the reply says accepted or rejected with reason_code.",
    { target: Type.String({ description: `Agent id: ${Object.keys(cfg.peers ?? {}).join(", ")}` }), ...ActionParams, reason_code: Type.Optional(Type.String()) },
    ({ target, reason_code, ...action }) =>
      agent.call(target, { type: "device.control", request_id: randomUUID(), target, action: numeric(action), reason_code }),
  );

  if (cfg.role === "external")
    // Flat params (one per provided field): models tend to call {"meeting_app_active": true} directly; a nested {fields:{...}} shape cost a failed call + retry.
    add(
      "a2a_publish",
      "Publish the user's current state to subscribed agents. Pass only the fields that changed. Never include raw personal data (titles, locations).",
      Object.fromEntries((cfg.provides ?? []).map((f) => [f, Type.Optional(Type.Union([Type.String(), Type.Boolean(), Type.Number()]))])),
      // Models sometimes pass "True"/"false" as strings; rules compare with real booleans.
      (fields) => agent.publish(Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== undefined).map(([k, v]) => [k, asBoolean(v)]))),
    );

  if (cfg.role !== "external") {
    const owned = (cfg.owned ?? []).join(", ") || "none";
    add(
      "a2a_control",
      (cfg.role === "home"
        ? `Control one device of this home. Owned: ${owned}. A device the user handed to another agent in the Hub is delegated to it, and that agent decides.`
        : `Control one device. Owned: ${owned}. Non-owned devices are rejected.`) +
        ` Always name the device. One call per device. ${CONTROL_EXAMPLES}`,
      ControlParams,
      async (action) => {
        const r = await agent.control(numeric(action));
        // A malformed call: say how a right one looks, so the model fixes it instead of repeating it.
        return r.reason_code === "BAD_REQUEST" ? { ...r, hint: `Call a2a_control again with a device id (${owned}) and a command. ${CONTROL_EXAMPLES}` } : r;
      },
    );
    add(
      "a2a_query",
      "Ask another agent for its shared context fields (context.query). Only the fields you may read come back.",
      { target: Type.String(), fields: Type.Array(Type.String()) },
      ({ target, fields }) => agent.call(target, { type: "context.query", subject: cfg.subject ?? "user1", fields }),
    );
  }

  if (cfg.role === "home")
    add("a2a_home_energy_saving", "Ask every room agent to save energy and aggregate per-room results. Query external agents first if unsure.", {}, () =>
      agent.energySavingAll(),
    );

  return Array.isArray(cfg.tools) ? tools.filter((t) => cfg.tools!.includes(t.name)) : tools;
}

/** What is wrong with a model's arguments for `tool` (empty: they fit its parameters). */
export function checkArgs(tool: Tool, args: unknown): string[] {
  if (Value.Check(tool.parameters, args)) return [];
  return [...Value.Errors(tool.parameters, args)].slice(0, 5).map((e) => `${e.instancePath || "/"} ${e.message}`);
}
