// Studio's light agents (services/studio/render.py render_light): no profile and no port of their own; the
// control API (control.ts) serves each at <public base>/agents/<id>/ (Agent Card, A2A).
//   assistant  chats; its AGENTS.md is the system prompt. Its one possible tool is the read-only
//              google_calendar_events (google.ts): only when its settings declare a Google login, and only
//              while it talks with its own person, never with another agent.
//   routine    at its time of day (Asia/Seoul) sends one device.control per approved device to the LG Home
//              Agent with its own Hub token, through the plugin's agent.call (same Collector lines as any agent).
// A deployed agent serves its card at once but acts only once connected (activate: its Hub token and the
// person's settings); disconnecting deactivates it and forgets both. Setting values are never logged.
import { randomUUID } from "node:crypto";
import { type Agent, createAgent } from "../../home-a2a-plugin/src/agent.ts";
import type { ChatAgent } from "./chat.ts";
import { CALENDAR_TOOL, calendarTool, checkCalendarArgs } from "./google.ts";
import type { Logger } from "./host.ts";
import { seoulNow } from "./net.ts";
import type { LightSpec } from "./profile.ts";
import { type Settings, googleDeclared, settingTags, settingsPrompt } from "./settings.ts";

export type Mode = "home" | "cloud";
export type Audience = "user" | "agent"; // its own person (through the Hub) or another agent
export type RoutineRun = { request_id: string; results: Record<string, unknown>[] };

export type LightOptions = {
  rootUrl: string; // the LG Home Agent's A2A base
  collectorUrl: string;
  publicUrl: string; // where the control API is reached from outside
  model: string;
  logger: Logger;
  mode?: Mode;
  hubUrl?: string;
  calendarUrl?: string;
  connectionOf?: (token: string) => Promise<string | undefined>; // the Hub connection of an agent token
  tickMs?: number;
  now?: () => Date;
};

export function lightCard(spec: LightSpec, publicUrl: string, mode: Mode = "home") {
  const url = `${publicUrl.replace(/\/+$/, "")}/agents/${spec.id}`;
  const asks = spec.routine ? spec.routine.requests.map((r) => `request:${r.device}`) : [];
  return {
    // In the cloud the Hub registers it from this card (POST /agents/discover), which makes the name its id.
    name: mode === "cloud" ? spec.id : spec.name,
    description: spec.description || spec.name,
    version: "0.1.0",
    supportedInterfaces: [{ url: `${url}/a2a/v1`, protocolBinding: "JSONRPC", protocolVersion: "1.0" }],
    capabilities: { streaming: false, pushNotifications: false },
    securitySchemes: { bearer: { httpAuthSecurityScheme: { scheme: "Bearer" } } },
    securityRequirements: [{ schemes: { bearer: { list: [] } } }],
    defaultInputModes: ["text/plain"],
    defaultOutputModes: ["text/plain"],
    skills: [{
      id: "chat", name: spec.name, description: spec.description || spec.name,
      tags: ["external", ...asks, ...settingTags(spec.settings)], inputModes: ["text/plain"], outputModes: ["text/plain"],
    }],
  };
}

/** What a routine does, in a sentence for whoever asks it. */
export function describeRoutine(spec: LightSpec): string {
  const what = (spec.routine?.requests ?? [])
    .map((r) => `${r.device} ${r.command === "TURN_ON" ? "켜기" : r.command === "TURN_OFF" ? "끄기" : String(r.value ?? "")}`.trim())
    .join(", ");
  return `${spec.name}: 매일 ${spec.routine?.at ?? "?"}(한국 시간)에 LG Home Agent에게 ${what || "기기 제어"}를 부탁하는 루틴이에요.`;
}

export function deployLight(spec: LightSpec, guide: string, o: LightOptions) {
  let token: string | null = null;
  let settings: Settings = {};
  let connection: string | undefined;
  let caller: Agent | null = null; // the plugin's agent, to call the LG Home Agent as this agent
  let timer: ReturnType<typeof setInterval> | null = null;
  let last: (RoutineRun & { at: string }) | null = null;
  let lastDay = "";

  const calendar =
    spec.kind === "assistant" && googleDeclared(spec.settings) && o.hubUrl
      ? calendarTool({
          hubUrl: o.hubUrl,
          calendarUrl: o.calendarUrl,
          token: () => token,
          connectionId: async () => connection ?? (token && o.connectionOf ? (connection = await o.connectionOf(token)) : undefined),
        })
      : null;

  async function run(): Promise<RoutineRun> {
    if (!caller) throw new Error("not connected");
    const request_id = randomUUID();
    const results: Record<string, unknown>[] = [];
    for (const action of spec.routine?.requests ?? []) {
      const r = await caller.call("root", { type: "device.control", request_id, target: "root", action });
      results.push({ action, ...r });
    }
    last = { at: new Date().toISOString(), request_id, results };
    o.logger.info(`routine ${request_id}: ${results.map((r) => r.reason_code).join(", ")}`);
    return { request_id, results };
  }

  function tick() {
    const now = seoulNow(o.now?.());
    if (!spec.routine || now.time !== spec.routine.at || lastDay === now.day) return;
    lastDay = now.day;
    run().catch((err) => o.logger.warn(`routine failed: ${(err as Error)?.message ?? err}`));
  }

  function deactivate() {
    if (timer) clearInterval(timer);
    timer = null;
    token = null;
    caller = null;
    connection = undefined;
    settings = {};
  }

  return {
    id: spec.id,
    spec,
    card: lightCard(spec, o.publicUrl, o.mode),
    get active() {
      return token !== null;
    },
    /** Connected in the Hub: its own token, the person's settings and (if known) the connection id. */
    activate(newToken: string, opts: { settings?: Settings; connectionId?: string } = {}) {
      token = newToken;
      settings = opts.settings ?? {};
      connection = opts.connectionId;
      caller = createAgent(
        { agentId: spec.id, role: "external", publicUrl: `${o.publicUrl}/agents/${spec.id}`, peers: { root: o.rootUrl }, tokens: {}, token: newToken, collectorUrl: o.collectorUrl },
        o.logger,
      );
      if (spec.routine && !timer) {
        timer = setInterval(tick, o.tickMs ?? 20_000);
        timer.unref();
      }
      o.logger.info(`connected (light ${spec.kind}${spec.routine ? `, daily ${spec.routine.at}` : ""})`);
    },
    deactivate,
    setSettings(values: Settings) {
      settings = values;
    },
    /** Its chat as one audience sees it: only its own person gets the calendar and the text settings. */
    chatAgent(audience: Audience): ChatAgent {
      return {
        id: spec.id,
        guide,
        model: o.model,
        tools: audience === "user" && calendar ? [calendar] : [],
        check: (tool, args) => (tool.name === CALENDAR_TOOL ? checkCalendarArgs(args) : []),
        extra: () =>
          [audience === "user" ? settingsPrompt(spec.settings, settings) : "", spec.routine && last ? `## Last run\n${JSON.stringify(last)}` : ""]
            .filter(Boolean)
            .join("\n\n"),
      };
    },
    describe: () => describeRoutine(spec),
    run,
    stop: deactivate,
  };
}

export type LightAgent = ReturnType<typeof deployLight>;
