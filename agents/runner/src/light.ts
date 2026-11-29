// Studio's light agents (services/studio/render.py render_light): no profile and no port of their own; the
// control API (control.ts) serves each at <public base>/agents/<id>/ (Agent Card, A2A).
//   assistant  chats; its AGENTS.md is the system prompt. Its only possible tools are those of its data sources,
//              only those its agent.json lists, and only while it talks with its own person (never another
//              agent): the Google ones of the scopes its Google login asks for (google_calendar_events for
//              calendar.readonly or calendar.events, google_calendar_create_event for calendar.events only,
//              gmail_messages and gmail_read for gmail.readonly), shopping_search and web_search through the
//              Hub (search.ts), web_page (web.ts). With `watch` it also checks by itself on that schedule: one
//              chat turn with notify_user and save_note on top (watch.ts), whose reply goes nowhere.
//   routine    at its time of day (Asia/Seoul) sends one device.control per approved device to the LG Home
//              Agent with its own Hub token, through the plugin's agent.call (same Collector lines as any agent).
// A deployed agent serves its card at once but acts only once connected (activate: its Hub token and the
// person's settings); disconnecting deactivates it and forgets both. Setting values are never logged.
import { randomUUID } from "node:crypto";
import { type Agent, createAgent } from "../../home-a2a-plugin/src/agent.ts";
import type { ChatAgent, ChatTool } from "./chat.ts";
import { GMAIL_MESSAGES, GMAIL_READ, checkMessagesArgs, checkReadArgs, gmailTools } from "./gmail.ts";
import {
  CALENDAR_CREATE_TOOL, CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE, CALENDAR_TOOL, GMAIL_SCOPE, type GoogleAccess,
  calendarCreateTool, calendarTool, checkCalendarArgs, checkCreateArgs, googleScopes,
} from "./google.ts";
import type { Logger } from "./host.ts";
import { seoulNow } from "./net.ts";
import type { LightSpec } from "./profile.ts";
import { type HubAccess, SHOPPING_TOOL, WEB_SEARCH_TOOL, checkShoppingArgs, checkWebArgs, shoppingTool, webSearchTool } from "./search.ts";
import { type Settings, settingTags, settingsPrompt } from "./settings.ts";
import {
  NOTE_TOOL, NOTIFY_TOOL, Notebook, checkNoteArgs, checkNotifyArgs, checkPrompt, due, notePrompt, noteTool, notifyTool,
} from "./watch.ts";
import { WEB_PAGE_TOOL, checkPageArgs, webPageTool } from "./web.ts";

/** Each tool's check of a model's arguments (chat.ts runs it before the tool). */
const CHECKS: Record<string, (args: unknown) => string[]> = {
  [CALENDAR_TOOL]: checkCalendarArgs,
  [CALENDAR_CREATE_TOOL]: checkCreateArgs,
  [GMAIL_MESSAGES]: checkMessagesArgs,
  [GMAIL_READ]: checkReadArgs,
  [SHOPPING_TOOL]: checkShoppingArgs,
  [WEB_SEARCH_TOOL]: checkWebArgs,
  [WEB_PAGE_TOOL]: checkPageArgs,
  [NOTIFY_TOOL]: checkNotifyArgs,
  [NOTE_TOOL]: checkNoteArgs,
};

/** An assistant's tools without a Google login, those its agent.json lists: the Naver searches (through the Hub)
 * and reading a public page. */
export function otherTools(spec: LightSpec, hub: HubAccess | null, pageTool: () => ChatTool = webPageTool): ChatTool[] {
  if (spec.kind !== "assistant" || !Array.isArray(spec.tools)) return [];
  const listed = spec.tools;
  return [
    ...(hub && listed.includes(SHOPPING_TOOL) ? [shoppingTool(hub)] : []),
    ...(hub && listed.includes(WEB_SEARCH_TOOL) ? [webSearchTool(hub)] : []),
    ...(listed.includes(WEB_PAGE_TOOL) ? [pageTool()] : []),
  ];
}

/** The Google tools of an assistant: those of the scopes its Google login asks for (making events only with
 * calendar.events), and when its agent.json lists tools (Studio always writes the list) only those too. */
export function googleTools(spec: LightSpec, o: GoogleAccess & { calendarUrl?: string; gmailUrl?: string }): ChatTool[] {
  if (spec.kind !== "assistant") return [];
  const scopes = googleScopes(spec.settings);
  const events = scopes.includes(CALENDAR_EVENTS_SCOPE);
  const tools = [
    ...(events || scopes.includes(CALENDAR_SCOPE) ? [calendarTool(o)] : []),
    ...(events ? [calendarCreateTool(o)] : []),
    ...(scopes.includes(GMAIL_SCOPE) ? gmailTools(o) : []),
  ];
  return Array.isArray(spec.tools) ? tools.filter((t) => spec.tools!.includes(t.name)) : tools;
}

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
  gmailUrl?: string;
  connectionOf?: (token: string) => Promise<string | undefined>; // the Hub connection of an agent token
  // A scheduled check (watch): one chat turn of the agent with this prompt; its HTTP-like status.
  runCheck?: (agent: ChatAgent, prompt: string) => Promise<number>;
  pageTool?: () => ChatTool; // tests: web_page without the network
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
  const book = new Notebook(); // a watcher's note between its checks
  let lastCheck = { at: 0, day: "" };
  let checking = false;

  const hub: HubAccess | null = o.hubUrl ? { hubUrl: o.hubUrl, token: () => token } : null;
  const tools = [
    ...(o.hubUrl
      ? googleTools(spec, {
          hubUrl: o.hubUrl,
          calendarUrl: o.calendarUrl,
          gmailUrl: o.gmailUrl,
          token: () => token,
          connectionId: async () => connection ?? (token && o.connectionOf ? (connection = await o.connectionOf(token)) : undefined),
        })
      : []),
    ...otherTools(spec, hub, o.pageTool),
  ];
  const listed = (name: string) => Array.isArray(spec.tools) && spec.tools.includes(name);
  const watchTools: ChatTool[] =
    spec.kind === "assistant" && spec.watch && hub
      ? [
          ...(listed(NOTIFY_TOOL) ? [notifyTool(hub)] : []),
          ...(listed(NOTE_TOOL) ? [noteTool(book, () => o.now?.() ?? new Date())] : []),
        ]
      : [];

  /** One scheduled check now (watch): a chat turn whose reply goes nowhere. */
  async function check(): Promise<{ status: number }> {
    if (!token) throw new Error("not connected");
    if (!o.runCheck) throw new Error("no chat here");
    if (checking) return { status: 409 };
    checking = true;
    const now = o.now?.() ?? new Date();
    lastCheck = { at: now.getTime(), day: seoulNow(now).day };
    try {
      const status = await o.runCheck(checkAgent(), checkPrompt(now));
      o.logger.info(`check: ${status}`);
      return { status };
    } finally {
      checking = false;
    }
  }

  function checkAgent(): ChatAgent {
    return { ...chatAgent("user"), tools: [...tools, ...watchTools] };
  }

  function chatAgent(audience: Audience): ChatAgent {
    return {
      id: spec.id,
      guide,
      model: o.model,
      tools: audience === "user" ? tools : [],
      check: (tool, args) => CHECKS[tool.name]?.(args) ?? [],
      extra: () =>
        [
          audience === "user" ? settingsPrompt(spec.settings, settings) : "",
          audience === "user" ? notePrompt(book) : "",
          spec.routine && last ? `## Last run\n${JSON.stringify(last)}` : "",
        ]
          .filter(Boolean)
          .join("\n\n"),
    };
  }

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
    const at = o.now?.() ?? new Date();
    if (spec.watch && token && !checking && due(spec.watch, at, lastCheck)) {
      check().catch((err) => o.logger.warn(`check failed: ${(err as Error)?.message ?? err}`));
    }
    const now = seoulNow(at);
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
    book.note = "";
    book.saved = "";
    lastCheck = { at: 0, day: "" };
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
      if ((spec.routine || (spec.watch && o.runCheck)) && !timer) {
        timer = setInterval(tick, o.tickMs ?? 20_000);
        timer.unref();
      }
      const when = spec.routine ? `, daily ${spec.routine.at}` : spec.watch ? `, checks ${spec.watch.at ? `daily ${spec.watch.at}` : `every ${spec.watch.every_minutes} min`}` : "";
      o.logger.info(`connected (light ${spec.kind}${when})`);
    },
    deactivate,
    setSettings(values: Settings) {
      settings = values;
    },
    /** Its chat as one audience sees it: only its own person gets its tools, the text settings and its note. */
    chatAgent,
    describe: () => describeRoutine(spec),
    run,
    check,
    stop: deactivate,
  };
}

export type LightAgent = ReturnType<typeof deployLight>;
