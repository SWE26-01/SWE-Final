// The agents this runner hosts, and its control API (by default :18700). Two modes (RUNNER_MODE):
//   home   the house: every agents/internal/<id> profile on its own port (host.ts), plus the agents made in
//          Studio: profiles (rooms) on their ports, light agents (agent.json) path-based here
//   cloud  AWS: no home profiles; only Studio's light agents, path-based here. They own no device: they ask
//          the LG Home Agent with the request:<entity> grants the person approved, like the cloud partners.
// For the Agent Hub (HUB_LAUNCHER_URL) and the scripts, Bearer RUNTIME_TOKEN (scripts/launcher.mjs's
// contract, plus deploy and settings):
//   POST   /deploy {id, files?}        Studio approved it: write its files to agents/generated/<id>/ (a Studio
//                                      in the cloud shares no disk) and serve its card at once; it cannot act yet
//   DELETE /deploy/<id>                remove it: stop it, delete its files, token and settings
//   POST   /launch {id, token, settings?, connection_id?, files?}   connected: save its Hub token (mode 600)
//                                      and the person's settings, and start (or restart) it
//   DELETE /launch/<id>                disconnected: it stops acting and forgets token and settings (card stays)
//   PUT    /agents/<id>/settings {settings}   new setting values for a connected light agent
//   GET    /launch                     the Studio agents that run now
//   POST   /chat {id, port, session, message}   one chat turn of a person with any connected agent here
//   POST   /run/<id>                   run a routine, or a watcher's scheduled check, now
//   POST   /agents/<id>/stop | start   stop (its port closes, idle keep-alive sockets too) or start any agent
// Without the runtime token:
//   GET    /agents/<id>/.well-known/agent-card.json   a light agent's card (public, like every card)
//   POST   /agents/<id>/a2a/v1         A2A v1.0 SendMessage to a light agent, with TextParts. Bearer: a Hub-issued
//                                      token of a connected agent (checked with the Hub), or RUNTIME_TOKEN when
//                                      the Hub speaks for the agent's own person. An assistant answers with its
//                                      LLM, a routine says what it does.
//   GET    /health                     {ok, agents: [ids acting], deployed: [ids waiting for a connection]}
// recover() serves the deployed light agents again and restarts those whose saved token the Hub still accepts.
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { dirname, join } from "node:path";
import { readBody } from "../../home-a2a-plugin/src/http.ts";
import { hubClient } from "../../home-a2a-plugin/src/hub.ts";
import { textOf, textTask } from "./a2atext.ts";
import { type Chat, type ChatResult, checkImages } from "./chat.ts";
import { CUSTOM_ID, CustomAgents } from "./custom.ts";
import { type Hosted, type Logger, prefixed, startHost } from "./host.ts";
import { type Audience, type LightAgent, type Mode, type RoutineRun, deployLight } from "./light.ts";
import { HttpError, bearerOk, closeServer, listen, readJson, sendJson } from "./net.ts";
import { type Env, type Profile, ProfileError, loadLight, loadProfile, modelId } from "./profile.ts";
import { checkValues, loadSettings, saveSettings } from "./settings.ts";

export const ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const FILES = ["openclaw.json5", "agent.json", "AGENTS.md"];
const FILE_MAX = 256 * 1024; // characters of one file sent with /deploy or /launch
const SESSION = /^[A-Za-z0-9_:-]{1,80}$/;
const CONTEXT = /^[A-Za-z0-9_.:-]{1,128}$/;
const A2A_TEXT_MAX = 4000; // characters of a message to a light agent
const CLOUD_LIGHT_ONLY = "in the cloud a Studio agent is a light agent (agent.json): it owns no device";

export type RunnerOptions = {
  mode?: Mode;
  agentsDir: string; // <repo>/agents
  home: string; // AGENT_HOME: Studio agents' tokens and settings in state/<id>/
  env: Env; // what the profiles' ${VAR}s read
  runtimeToken: string; // RUNTIME_TOKEN: the Hub's Bearer for this API and the runner's for the Hub
  hubUrl?: string; // AGENT_HUB_URL: token checks, recover(), the Google tokens of a connection
  rootUrl: string; // the LG Home Agent's A2A base, where routines send their requests
  collectorUrl?: string;
  publicUrl: string; // this API's address as others reach it (light agents' cards)
  calendarUrl?: string; // Google Calendar API (tests point it elsewhere)
  gmailUrl?: string; // Gmail API (tests point it elsewhere)
  chat: Chat;
  // SCHEDULED_CHECKS=on: watchers run their scheduled checks (an LLM call each). Off (the default): none runs.
  scheduledChecks?: boolean;
  controlPort?: number; // no agent may take this port
  logger?: Logger;
  agentLogger?: (id: string) => Logger;
  retryMs?: number; // recover(): wait between tries while the Hub is down
  custom?: CustomAgents; // the home's custom agents (tests give their own); default: AGENT_HOME/state/custom-agents.json
};

type Entry = { kind: "profile"; studio: boolean; hosted: Hosted } | { kind: "light"; light: LightAgent };

export function createRunner(o: RunnerOptions) {
  const mode: Mode = o.mode ?? "home";
  const say = o.logger ?? prefixed("runner");
  const agentLogger = o.agentLogger ?? prefixed;
  const hub = o.hubUrl && o.runtimeToken ? hubClient(o.hubUrl.replace(/\/+$/, ""), o.runtimeToken) : null;
  const agents = new Map<string, Entry>();
  const queues = new Map<string, Promise<unknown>>();
  let closed = false;
  // Agents attached to the home by address (custom.ts): only the home's runner keeps them.
  const custom = mode === "home" ? (o.custom ?? new CustomAgents(join(o.home, "state", "custom-agents.json"))) : null;

  const internalDir = (id: string) => join(o.agentsDir, "internal", id);
  const generatedDir = (id: string) => join(o.agentsDir, "generated", id);
  const stateDir = (id: string) => join(o.home, "state", id);
  const tokenFile = (id: string) => join(stateDir(id), "agent-token");
  const settingsFile = (id: string) => join(stateDir(id), "settings.json");
  const isPlatform = (id: string) => mode === "home" && ID.test(id) && existsSync(join(internalDir(id), "openclaw.json5"));
  const isLight = (id: string) => existsSync(join(generatedDir(id), "agent.json"));
  const isGenerated = (id: string) => ID.test(id) && (existsSync(join(generatedDir(id), "openclaw.json5")) || isLight(id));
  // What a profile's ${VAR}s see: like scripts/oc.sh, plus the agent's own Hub token for Studio agents.
  const envFor = (selfToken: string): Env => ({ ...o.env, AGENTS_ROOT: dirname(o.agentsDir), AGENT_HOME: o.home, AGENT_SELF_TOKEN: selfToken });

  /** One change at a time per agent, in order. */
  function serial<T>(id: string, fn: () => Promise<T>): Promise<T> {
    const next = (queues.get(id) ?? Promise.resolve()).then(fn, fn);
    queues.set(id, next.catch(() => undefined));
    return next;
  }

  async function host(p: Profile): Promise<Hosted> {
    for (const [other, e] of agents)
      if (e.kind === "profile" && other !== p.id && e.hosted.profile.port === p.port) throw new ProfileError(`${p.id}: port ${p.port} is taken by ${other}`);
    if (p.port === o.controlPort) throw new ProfileError(`${p.id}: port ${p.port} is the control API's`);
    return startHost(p, { chat: o.chat, logger: agentLogger(p.id), custom: p.id === "root" ? (custom ?? undefined) : undefined });
  }

  /** Drop whatever runs under `id` (its card too). */
  async function drop(id: string) {
    const e = agents.get(id);
    agents.delete(id);
    if (e?.kind === "profile") await e.hosted.close();
    if (e?.kind === "light") e.light.stop();
  }

  /** (Re)read a light agent from disk and serve its card; a connected one stays connected. */
  async function deployNow(id: string): Promise<LightAgent> {
    const { spec, guide } = loadLight(generatedDir(id));
    const before = agents.get(id);
    const wasActive = before?.kind === "light" && before.light.active;
    await drop(id);
    const light = deployLight(spec, guide, {
      mode, rootUrl: o.rootUrl, collectorUrl: o.collectorUrl ?? "", publicUrl: o.publicUrl, model: modelId(undefined, o.env),
      logger: agentLogger(id), hubUrl: o.hubUrl, calendarUrl: o.calendarUrl, gmailUrl: o.gmailUrl, connectionOf: async (t) => hub?.connection(t),
      // A watcher's scheduled check: one turn without a session (each check starts fresh, with its note).
      runCheck: o.scheduledChecks ? async (agent, prompt) => (await o.chat.turn(agent, { messages: [{ role: "user", content: prompt }] }))[0] : undefined,
    });
    agents.set(id, { kind: "light", light });
    if (wasActive && existsSync(tokenFile(id))) light.activate(readToken(id), { settings: loadSettings(settingsFile(id)) });
    return light;
  }

  const readToken = (id: string) => readFileSync(tokenFile(id), "utf8").trim();

  async function startNow(id: string, connectionId?: string) {
    if (isPlatform(id)) {
      await drop(id);
      const profile = loadProfile(internalDir(id), { agentsDir: o.agentsDir, env: envFor("") });
      agents.set(id, { kind: "profile", studio: false, hosted: await host(profile) });
      return;
    }
    if (!isGenerated(id)) throw new HttpError(404, `no agent ${id} in agents/${mode === "home" ? "internal or agents/" : ""}generated`);
    if (!existsSync(tokenFile(id))) throw new HttpError(409, `${id} has no token: connect it in the Agent Hub`);
    if (isLight(id)) {
      const light = await deployNow(id);
      light.activate(readToken(id), { settings: loadSettings(settingsFile(id)), connectionId });
      return;
    }
    if (mode === "cloud") throw new ProfileError(`${id}: ${CLOUD_LIGHT_ONLY}`);
    const profile = loadProfile(generatedDir(id), { agentsDir: o.agentsDir, env: envFor(readToken(id)), studio: true });
    await drop(id);
    agents.set(id, { kind: "profile", studio: true, hosted: await host(profile) });
  }

  /** It stops acting: a profile's port closes; a light agent keeps serving its card. */
  async function stopNow(id: string): Promise<boolean> {
    const e = agents.get(id);
    if (!e) return false;
    if (e.kind === "light") {
      const was = e.light.active;
      e.light.deactivate();
      return was;
    }
    await drop(id);
    agentLogger(id).info("stopped");
    return true;
  }

  const start = (id: string, connectionId?: string) => serial(id, () => startNow(id, connectionId));
  const stop = (id: string) => serial(id, () => stopNow(id));

  function writeFiles(id: string, files: unknown) {
    if (!files || typeof files !== "object" || Array.isArray(files)) throw new HttpError(400, "files must map file names to text");
    const given = files as Record<string, unknown>;
    for (const [name, text] of Object.entries(given))
      if (!FILES.includes(name) || typeof text !== "string" || text.length > FILE_MAX) throw new HttpError(400, `files may only be ${FILES.join(", ")} (text)`);
    if (!("AGENTS.md" in given) || ("openclaw.json5" in given) === ("agent.json" in given))
      throw new HttpError(400, "files need AGENTS.md and one of openclaw.json5, agent.json");
    if (mode === "cloud" && "openclaw.json5" in given) throw new HttpError(422, CLOUD_LIGHT_ONLY);
    const dir = generatedDir(id);
    mkdirSync(dir, { recursive: true });
    for (const name of FILES) if (!(name in given)) rmSync(join(dir, name), { force: true }); // light <-> profile
    for (const [name, text] of Object.entries(given)) writeFileSync(join(dir, name), text as string);
  }

  function checkId(id: unknown): asserts id is string {
    if (typeof id !== "string" || !ID.test(id)) throw new HttpError(400, "bad id");
    if (isPlatform(id)) throw new HttpError(409, `${id} is a platform agent`);
  }

  async function deploy(body: any) {
    const { id, files } = body ?? {};
    checkId(id);
    return serial(id, async () => {
      if (files !== undefined) writeFiles(id, files);
      if (!isGenerated(id)) throw new HttpError(404, `no Studio agent ${JSON.stringify(id)} in agents/generated`);
      if (!isLight(id)) {
        if (mode === "cloud") throw new HttpError(422, CLOUD_LIGHT_ONLY);
        return { id, deployed: true }; // a room profile: it starts on its port when connected (/launch)
      }
      await deployNow(id);
      return { id, deployed: true, card: `${o.publicUrl}/agents/${id}/.well-known/agent-card.json` };
    });
  }

  async function undeploy(id: string) {
    checkId(id);
    return serial(id, async () => {
      const known = agents.has(id) || existsSync(generatedDir(id));
      await drop(id);
      rmSync(generatedDir(id), { recursive: true, force: true });
      rmSync(stateDir(id), { recursive: true, force: true });
      o.chat.sessions.clear(id);
      agentLogger(id).info("removed");
      return { id, removed: known };
    });
  }

  async function launch(body: any) {
    const { id, token, files, settings, connection_id } = body ?? {};
    checkId(id);
    if (typeof token !== "string" || token.length < 16 || token.length > 200) throw new HttpError(400, "bad token");
    if (connection_id !== undefined && (typeof connection_id !== "string" || !CONTEXT.test(connection_id))) throw new HttpError(400, "bad connection_id");
    if (files !== undefined) writeFiles(id, files);
    if (!isGenerated(id)) throw new HttpError(404, `no Studio agent ${JSON.stringify(id)} in agents/generated`);
    let values: Record<string, string> | undefined;
    if (isLight(id)) {
      try {
        values = settings === undefined ? undefined : checkValues(loadLight(generatedDir(id)).spec.settings ?? [], settings);
      } catch (err) {
        if (err instanceof ProfileError) throw err;
        throw new HttpError(400, (err as Error).message);
      }
    } else if (settings !== undefined && Object.keys(settings ?? {}).length) throw new HttpError(400, "settings are for light agents");
    mkdirSync(stateDir(id), { recursive: true, mode: 0o700 });
    writeFileSync(tokenFile(id), token, { mode: 0o600 });
    chmodSync(tokenFile(id), 0o600);
    if (values) saveSettings(settingsFile(id), values);
    await start(id, connection_id); // restarts it if it runs (a new connection, a new token)
    return { id, running: true };
  }

  /** Disconnected in the Hub: it stops acting and forgets its token, settings and chats. */
  async function unlaunch(id: string) {
    if (!ID.test(id) || isPlatform(id)) return { id, stopped: false }; // never a platform agent
    rmSync(tokenFile(id), { force: true });
    rmSync(settingsFile(id), { force: true });
    o.chat.sessions.clear(id);
    const e = agents.get(id);
    return { id, stopped: e?.kind === "light" || (e?.kind === "profile" && e.studio) ? await stop(id) : false };
  }

  async function updateSettings(id: string, body: any) {
    const e = agents.get(id);
    if (e?.kind !== "light") throw new HttpError(404, "no light agent with that id here");
    if (!e.light.active) throw new HttpError(409, "connect it first");
    let values: Record<string, string>;
    try {
      values = checkValues(e.light.spec.settings ?? [], body?.settings);
    } catch (err) {
      throw new HttpError(400, (err as Error).message);
    }
    saveSettings(settingsFile(id), values);
    e.light.setSettings(values);
    return { id, settings: Object.keys(values).sort() }; // names only, never values
  }

  async function chat(body: any): Promise<ChatResult> {
    const { id, session, message, images, turn } = body ?? {};
    if (typeof message !== "string" || !message.trim() || message.length > 2000) throw new HttpError(400, "bad message");
    const badImages = checkImages(images);
    if (badImages) throw new HttpError(400, badImages);
    const e = typeof id === "string" ? agents.get(id) : undefined;
    if (!e) throw new HttpError(404, "that agent is not here");
    if (e.kind === "profile" && !e.hosted.profile.chat) throw new HttpError(404, "chat is off for that agent");
    if (e.kind === "light" && !e.light.active) throw new HttpError(409, "connect it first");
    const agent = e.kind === "light" ? e.light.chatAgent("user") : e.hosted.chatAgent;
    const user = typeof session === "string" && SESSION.test(session) ? session : "hub";
    // The same session as the agent's own chat endpoint with user "conv:<session>" (what OpenClaw used).
    // The Hub's turn of this message (LG Home Agent's list_agent_cards and ask_agent use it).
    const asTurn = typeof turn === "string" && /^[a-z0-9-]{8,64}$/.test(turn) ? turn : undefined;
    return o.chat.turn(agent, { session: `conv:${user}`, messages: [{ role: "user", content: message }], images, turn: asTurn });
  }

  async function run(id: string): Promise<RoutineRun | { status: number }> {
    const e = agents.get(id);
    if (e?.kind !== "light" || !(e.light.spec.routine || e.light.spec.watch)) throw new HttpError(404, "no routine or schedule");
    if (!e.light.active) throw new HttpError(409, "connect it first");
    if (!e.light.spec.routine && !o.scheduledChecks) throw new HttpError(409, "scheduled checks are off (SCHEDULED_CHECKS)");
    return e.light.spec.routine ? e.light.run() : e.light.check();
  }

  /** Who sends an A2A message: the Hub for the agent's own person (RUNTIME_TOKEN) or a connected agent. */
  async function caller(header: string | undefined): Promise<{ audience: Audience; requester: string } | null> {
    if (bearerOk(header, o.runtimeToken)) return { audience: "user", requester: "hub" };
    const token = header?.replace(/^Bearer\s+/i, "");
    const id = token && hub ? await hub.verify(token).catch(() => undefined) : undefined;
    return id ? { audience: "agent", requester: id } : null;
  }

  /** POST /agents/<id>/a2a/v1: a text conversation with a light agent. */
  async function lightA2A(id: string, req: IncomingMessage, res: ServerResponse) {
    const e = agents.get(id);
    if (e?.kind !== "light") return sendJson(res, 404, { error: "not found" });
    const text = await readBody(req);
    if (text === null) return sendJson(res, 413, { jsonrpc: "2.0", id: null, error: { code: -32600, message: "request too large" } }, { connection: "close" });
    let rpc: any;
    try {
      rpc = JSON.parse(text);
    } catch {
      return sendJson(res, 200, { jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } });
    }
    const fail = (code: number, message: string) => sendJson(res, 200, { jsonrpc: "2.0", id: rpc?.id ?? null, error: { code, message } });
    if (!rpc || typeof rpc !== "object" || Array.isArray(rpc)) return fail(-32600, "invalid request");
    if (rpc.method !== "SendMessage") return fail(rpc.method === "GetTask" ? -32004 : -32601, "only SendMessage is served");
    const message = rpc.params?.message;
    const asked = textOf(message);
    if (!asked) return fail(-32602, "a request needs a TextPart");
    const contextId = typeof message?.contextId === "string" && CONTEXT.test(message.contextId) ? message.contextId : undefined;
    const answer = (state: Parameters<typeof textTask>[2], reply: string, data?: Record<string, unknown>) => sendJson(res, 200, textTask(rpc.id, contextId, state, reply, data));

    const who = await caller(req.headers.authorization);
    if (!who) return answer("TASK_STATE_REJECTED", "이 에이전트와 대화할 권한이 없어요.", { accepted: false, reason_code: "UNAUTHORIZED", message: "unknown bearer token" });
    const light = e.light;
    if (!light.active) return answer("TASK_STATE_REJECTED", "아직 Agent Hub에서 연결되지 않은 에이전트예요.");
    if (light.spec.kind === "routine") return answer("TASK_STATE_COMPLETED", light.describe());
    if (asked.length > A2A_TEXT_MAX) return answer("TASK_STATE_REJECTED", "메시지가 너무 길어요.", { accepted: false, reason_code: "BAD_REQUEST", message: "message too long" });
    // A conversation (contextId) keeps its session; agents and the agent's own person never share one.
    const session = contextId ? (who.audience === "user" ? `a2a-user:${contextId}` : `a2a:${who.requester}:${contextId}`) : undefined;
    const [, out] = await o.chat.turn(light.chatAgent(who.audience), { session, messages: [{ role: "user", content: asked }] });
    if ("reply" in out) return answer("TASK_STATE_COMPLETED", out.reply);
    return answer("TASK_STATE_FAILED", "지금은 답할 수 없어요. 잠시 후 다시 말씀해 주세요.");
  }

  /** At startup: serve every deployed light agent again, then restart those whose token the Hub still accepts. */
  async function recover() {
    const generated = join(o.agentsDir, "generated");
    const folders = existsSync(generated) ? readdirSync(generated).filter((id) => isGenerated(id) && !isPlatform(id)) : [];
    for (const id of folders.filter(isLight))
      await serial(id, () => deployNow(id)).catch((err) => say.warn(`${id} not deployed: ${(err as Error).message}`));
    if (!hub || !o.hubUrl) return;
    for (const id of folders.filter((f) => existsSync(tokenFile(f)))) {
      while (!closed) {
        try {
          const res = await fetch(`${o.hubUrl.replace(/\/+$/, "")}/tokens/verify`, {
            method: "POST",
            headers: { authorization: `Bearer ${o.runtimeToken}`, "content-type": "application/json" },
            body: JSON.stringify({ token: readToken(id) }),
            signal: AbortSignal.timeout(3000),
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const v: any = await res.json();
          if (v?.active && v.agent_id === id)
            await start(id, typeof v.connection_id === "string" ? v.connection_id : undefined).catch((err) => say.warn(`${id}: ${(err as Error).message}`));
          else await unlaunch(id).then(() => say.info(`${id}: no longer connected in the Hub; token removed`));
          break;
        } catch (err) {
          say.warn(`waiting for the Hub to check ${id}: ${(err as Error).message}`);
          await new Promise((r) => setTimeout(r, o.retryMs ?? 5000));
        }
      }
    }
  }

  const acting = () => [...agents].filter(([, e]) => e.kind === "profile" || e.light.active).map(([id]) => id).sort();
  const waiting = () => [...agents].filter(([, e]) => e.kind === "light" && !e.light.active).map(([id]) => id).sort();
  const studioActing = () => [...agents].filter(([, e]) => (e.kind === "light" ? e.light.active : e.studio)).map(([id]) => id).sort();

  /** The person's custom agents, through the Hub (GET/POST /home/custom-agents): the home reads the card itself. */
  async function customAgents(req: IncomingMessage, res: ServerResponse, path: string) {
    if (!custom) return sendJson(res, 404, { error: "custom agents attach to the home's runner" });
    if (req.method === "GET" && path === "/custom-agents") return sendJson(res, 200, { agents: custom.list() });
    if (req.method === "POST" && path === "/custom-agents") {
      const body = await readJson(req, 16 * 1024);
      if (typeof body?.url !== "string" || !body.url.trim() || body.url.length > 500) throw new HttpError(400, "url must be an address of at most 500 characters");
      const agent = await custom.attach(body.url);
      say.info(`custom agent ${agent.id} attached`); // its id only, never the address or the card
      return sendJson(res, 201, agent);
    }
    const one = path.match(/^\/custom-agents\/([^/]+)$/);
    if (req.method === "DELETE" && one && CUSTOM_ID.test(one[1])) {
      if (!custom.detach(one[1])) return sendJson(res, 404, { error: "no such custom agent" });
      say.info(`custom agent ${one[1]} detached`);
      return sendJson(res, 200, { id: one[1], detached: true });
    }
    sendJson(res, 404, { error: "not found" });
  }

  const server = createServer(async (req, res) => {
    const path = (req.url ?? "").split("?")[0];
    try {
      const card = path.match(/^\/agents\/([^/]+)\/\.well-known\/agent(?:-card)?\.json$/);
      if (req.method === "GET" && card) {
        const e = agents.get(card[1]);
        return void (e?.kind === "light" ? sendJson(res, 200, e.light.card) : sendJson(res, 404, { error: "not found" }));
      }
      const a2a = path.match(/^\/agents\/([^/]+)\/a2a\/v1$/);
      if (req.method === "POST" && a2a) return void (await lightA2A(a2a[1], req, res));
      if (req.method === "GET" && path === "/health") return void sendJson(res, 200, { ok: true, agents: acting(), deployed: waiting() });
      if (!bearerOk(req.headers.authorization, o.runtimeToken)) return void sendJson(res, 401, { error: "unauthorized" });

      if (path === "/custom-agents" || path.startsWith("/custom-agents/")) return void (await customAgents(req, res, path));
      if (req.method === "GET" && path === "/launch") return void sendJson(res, 200, { running: studioActing() });
      if (req.method === "POST" && path === "/launch") return void sendJson(res, 200, await launch(await readJson(req, 1 << 20)));
      if (req.method === "POST" && path === "/deploy") return void sendJson(res, 200, await deploy(await readJson(req, 1 << 20)));
      const launched = path.match(/^\/launch\/([^/]+)$/);
      if (req.method === "DELETE" && launched) return void sendJson(res, 200, await unlaunch(launched[1]));
      const deployed = path.match(/^\/deploy\/([^/]+)$/);
      if (req.method === "DELETE" && deployed) return void sendJson(res, 200, await undeploy(deployed[1]));
      const settings = path.match(/^\/agents\/([^/]+)\/settings$/);
      if (req.method === "PUT" && settings) return void sendJson(res, 200, await updateSettings(settings[1], await readJson(req, 64 * 1024)));
      if (req.method === "POST" && path === "/chat") {
        const [status, out] = await chat(await readJson(req, 13 << 20)); // up to 3 photos
        return void sendJson(res, status, out);
      }
      const routine = path.match(/^\/run\/([^/]+)$/);
      if (req.method === "POST" && routine) return void sendJson(res, 200, await run(routine[1]));
      const ctl = path.match(/^\/agents\/([^/]+)\/(stop|start)$/);
      if (req.method === "POST" && ctl && ID.test(ctl[1])) {
        if (ctl[2] === "stop") return void sendJson(res, 200, { id: ctl[1], stopped: await stop(ctl[1]), running: false });
        await start(ctl[1]);
        return void sendJson(res, 200, { id: ctl[1], running: true });
      }
      sendJson(res, 404, { error: "not found" });
    } catch (err) {
      if (res.headersSent) return void res.destroy();
      if (err instanceof HttpError) return void sendJson(res, err.status, { error: err.message });
      if (err instanceof ProfileError) return void sendJson(res, 422, { error: err.message });
      say.warn(`${req.method} ${path} failed: ${(err as Error)?.name ?? "error"}`);
      sendJson(res, 500, { error: "internal error" });
    }
  });

  return {
    mode,
    server,
    listen: (port: number, hostname: string) => listen(server, port, hostname),
    start,
    stop,
    deploy,
    undeploy,
    launch,
    unlaunch,
    run,
    recover,
    /** The agents acting now (profiles, connected light agents). */
    running: acting,
    /** Light agents deployed but not connected. */
    deployed: waiting,
    hosted: (id: string) => {
      const e = agents.get(id);
      return e?.kind === "profile" ? e.hosted : undefined;
    },
    async close() {
      closed = true;
      await Promise.all([...agents.keys()].map((id) => serial(id, () => drop(id))));
      await closeServer(server, 1000);
    },
  };
}

export type Runner = ReturnType<typeof createRunner>;
