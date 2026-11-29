// The agents this runner hosts, and its control API (by default :18700, Bearer RUNTIME_TOKEN). The
// API keeps the contract of scripts/launcher.mjs, which the Agent Hub calls (HUB_LAUNCHER_URL):
//   POST   /launch {id, token, files?}  save the Hub-issued token ($AGENT_HOME/state/<id>/agent-token, mode
//                                       600) and start or restart that Studio agent. `files` (AGENTS.md and
//                                       openclaw.json5 or agent.json) go to agents/generated/<id>/ first:
//                                       a Studio in the cloud shares no disk with the home.
//   DELETE /launch/<id>                 stop it and delete its token
//   GET    /launch                      the Studio agents running
//   POST   /chat {id, port, session, message}   one chat turn with any agent hosted here
//   POST   /run/<id>                    run a routine agent's routine now
//   POST   /agents/<id>/stop | start    stop (its port closes, idle keep-alive sockets too) or start any agent
// Without a token (public, like every Agent Card and health check):
//   GET    /agents/<id>/.well-known/agent-card.json   a light agent's card
//   GET    /health                      {ok, agents: [ids]}
// After a restart, recover() starts again the Studio agents whose saved token the Hub still accepts.
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, join } from "node:path";
import type { Chat, ChatAgent, ChatResult } from "./chat.ts";
import { type Hosted, type Logger, prefixed, startHost } from "./host.ts";
import { type LightAgent, type RoutineRun, startLight } from "./light.ts";
import { HttpError, bearerOk, closeServer, listen, readJson, sendJson } from "./net.ts";
import { type Env, type Profile, ProfileError, loadLight, loadProfile, modelId } from "./profile.ts";

export const ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const FILES = ["openclaw.json5", "agent.json", "AGENTS.md"];
const FILE_MAX = 256 * 1024; // characters of one file sent with /launch
const SESSION = /^[A-Za-z0-9_:-]{1,80}$/;

export type RunnerOptions = {
  agentsDir: string; // <repo>/agents
  home: string; // AGENT_HOME: Studio agents' tokens in state/<id>/agent-token
  env: Env; // what the profiles' ${VAR}s read
  runtimeToken: string; // RUNTIME_TOKEN: the Hub's Bearer for this API and the runner's for the Hub
  hubUrl?: string; // AGENT_HUB_URL, for recover()
  rootUrl: string; // the LG Home Agent's A2A base, where routines send their requests
  collectorUrl?: string;
  publicUrl: string; // this API's address as others reach it (light agents' cards)
  chat: Chat;
  controlPort?: number; // no agent may take this port
  logger?: Logger;
  agentLogger?: (id: string) => Logger;
  retryMs?: number; // recover(): wait between tries while the Hub is down
};

type Running = { kind: "profile"; studio: boolean; hosted: Hosted } | { kind: "light"; light: LightAgent };

export function createRunner(o: RunnerOptions) {
  const say = o.logger ?? prefixed("runner");
  const agentLogger = o.agentLogger ?? prefixed;
  const running = new Map<string, Running>();
  const queues = new Map<string, Promise<unknown>>();
  let closed = false;

  const internalDir = (id: string) => join(o.agentsDir, "internal", id);
  const generatedDir = (id: string) => join(o.agentsDir, "generated", id);
  const tokenFile = (id: string) => join(o.home, "state", id, "agent-token");
  const isPlatform = (id: string) => ID.test(id) && existsSync(join(internalDir(id), "openclaw.json5"));
  const isLight = (id: string) => existsSync(join(generatedDir(id), "agent.json"));
  const isGenerated = (id: string) => ID.test(id) && (existsSync(join(generatedDir(id), "openclaw.json5")) || isLight(id));
  // What a profile's ${VAR}s see: like scripts/oc.sh, plus the agent's own Hub token for Studio agents.
  const envFor = (selfToken: string): Env => ({ ...o.env, AGENTS_ROOT: dirname(o.agentsDir), AGENT_HOME: o.home, AGENT_SELF_TOKEN: selfToken });

  /** One start/stop at a time per agent, in order. */
  function serial<T>(id: string, fn: () => Promise<T>): Promise<T> {
    const next = (queues.get(id) ?? Promise.resolve()).then(fn, fn);
    queues.set(id, next.catch(() => undefined));
    return next;
  }

  async function host(p: Profile): Promise<Hosted> {
    for (const [other, r] of running)
      if (r.kind === "profile" && other !== p.id && r.hosted.profile.port === p.port) throw new ProfileError(`${p.id}: port ${p.port} is taken by ${other}`);
    if (p.port === o.controlPort) throw new ProfileError(`${p.id}: port ${p.port} is the control API's`);
    return startHost(p, { chat: o.chat, logger: agentLogger(p.id) });
  }

  async function startNow(id: string) {
    if (running.has(id)) await stopNow(id);
    if (isPlatform(id)) {
      const profile = loadProfile(internalDir(id), { agentsDir: o.agentsDir, env: envFor("") });
      running.set(id, { kind: "profile", studio: false, hosted: await host(profile) });
      return;
    }
    if (!isGenerated(id)) throw new HttpError(404, `no agent ${id} in agents/internal or agents/generated`);
    if (!existsSync(tokenFile(id))) throw new HttpError(409, `${id} has no token: connect it in the Agent Hub`);
    const token = readFileSync(tokenFile(id), "utf8").trim();
    if (isLight(id)) {
      const { spec, guide } = loadLight(generatedDir(id));
      const light = startLight(spec, guide, token, {
        rootUrl: o.rootUrl, collectorUrl: o.collectorUrl ?? "", publicUrl: o.publicUrl, model: modelId(undefined, o.env), logger: agentLogger(id),
      });
      running.set(id, { kind: "light", light });
      return;
    }
    const profile = loadProfile(generatedDir(id), { agentsDir: o.agentsDir, env: envFor(token), studio: true });
    running.set(id, { kind: "profile", studio: true, hosted: await host(profile) });
  }

  async function stopNow(id: string): Promise<boolean> {
    const r = running.get(id);
    if (!r) return false;
    running.delete(id);
    if (r.kind === "light") r.light.stop();
    else await r.hosted.close();
    agentLogger(id).info("stopped");
    return true;
  }

  const start = (id: string) => serial(id, () => startNow(id));
  const stop = (id: string) => serial(id, () => stopNow(id));

  function writeFiles(id: string, files: unknown) {
    if (!files || typeof files !== "object" || Array.isArray(files)) throw new HttpError(400, "files must map file names to text");
    const given = files as Record<string, unknown>;
    for (const [name, text] of Object.entries(given))
      if (!FILES.includes(name) || typeof text !== "string" || text.length > FILE_MAX) throw new HttpError(400, `files may only be ${FILES.join(", ")} (text)`);
    if (!("AGENTS.md" in given) || ("openclaw.json5" in given) === ("agent.json" in given))
      throw new HttpError(400, "files need AGENTS.md and one of openclaw.json5, agent.json");
    const dir = generatedDir(id);
    mkdirSync(dir, { recursive: true });
    for (const name of FILES) if (!(name in given)) rmSync(join(dir, name), { force: true }); // light <-> profile
    for (const [name, text] of Object.entries(given)) writeFileSync(join(dir, name), text as string);
  }

  async function launch(body: any) {
    const { id, token, files } = body ?? {};
    if (typeof id !== "string" || !ID.test(id)) throw new HttpError(400, "bad id");
    if (isPlatform(id)) throw new HttpError(409, `${id} is a platform agent`);
    if (typeof token !== "string" || token.length < 16 || token.length > 200) throw new HttpError(400, "bad token");
    if (files !== undefined) writeFiles(id, files);
    if (!isGenerated(id)) throw new HttpError(404, `no Studio agent ${JSON.stringify(id)} in agents/generated`);
    const file = tokenFile(id);
    mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
    writeFileSync(file, token, { mode: 0o600 });
    chmodSync(file, 0o600);
    await start(id); // restarts it if it runs (a new connection, a new token)
    return { id, running: true };
  }

  /** Disconnected in the Hub: stop it, forget its token and its chats. Platform agents are not touched. */
  async function unlaunch(id: string) {
    rmSync(tokenFile(id), { force: true });
    o.chat.sessions.clear(id);
    const r = running.get(id);
    const studio = r?.kind === "light" || (r?.kind === "profile" && r.studio);
    return { id, stopped: studio ? await stop(id) : false };
  }

  async function chat(body: any): Promise<ChatResult> {
    const { id, session, message } = body ?? {};
    if (typeof message !== "string" || !message.trim() || message.length > 2000) throw new HttpError(400, "bad message");
    const r = typeof id === "string" ? running.get(id) : undefined;
    if (!r) throw new HttpError(404, "that agent is not running here");
    if (r.kind === "profile" && !r.hosted.profile.chat) throw new HttpError(404, "chat is off for that agent");
    const agent: ChatAgent = r.kind === "light" ? r.light.chatAgent : r.hosted.chatAgent;
    const user = typeof session === "string" && SESSION.test(session) ? session : "hub";
    // The same session as the agent's own chat endpoint with user "conv:<session>" (what OpenClaw used).
    return o.chat.turn(agent, { session: `conv:${user}`, messages: [{ role: "user", content: message }] });
  }

  async function run(id: string): Promise<RoutineRun> {
    const r = running.get(id);
    if (r?.kind !== "light" || !r.light.spec.routine) throw new HttpError(404, "no routine");
    return r.light.run();
  }

  /** After a restart: start the Studio agents whose saved token the Hub still accepts, forget the others. */
  async function recover() {
    if (!o.hubUrl || !o.runtimeToken) return;
    const dir = join(o.home, "state");
    const ids = existsSync(dir) ? readdirSync(dir).filter((id) => isGenerated(id) && !isPlatform(id) && existsSync(tokenFile(id))) : [];
    for (const id of ids) {
      while (!closed) {
        try {
          const res = await fetch(`${o.hubUrl.replace(/\/+$/, "")}/tokens/verify`, {
            method: "POST",
            headers: { authorization: `Bearer ${o.runtimeToken}`, "content-type": "application/json" },
            body: JSON.stringify({ token: readFileSync(tokenFile(id), "utf8").trim() }),
            signal: AbortSignal.timeout(3000),
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const v: any = await res.json();
          if (v?.active && v.agent_id === id) await start(id).catch((err) => say.warn(`${id}: ${(err as Error).message}`));
          else await unlaunch(id).then(() => say.info(`${id}: no longer connected in the Hub; token removed`));
          break;
        } catch (err) {
          say.warn(`waiting for the Hub to check ${id}: ${(err as Error).message}`);
          await new Promise((r) => setTimeout(r, o.retryMs ?? 5000));
        }
      }
    }
  }

  const studioIds = () => [...running].filter(([, r]) => r.kind === "light" || r.studio).map(([id]) => id).sort();

  const server = createServer(async (req, res) => {
    const path = (req.url ?? "").split("?")[0];
    try {
      const card = path.match(/^\/agents\/([^/]+)\/\.well-known\/agent(?:-card)?\.json$/);
      if (req.method === "GET" && card) {
        const r = running.get(card[1]);
        return void (r?.kind === "light" ? sendJson(res, 200, r.light.card) : sendJson(res, 404, { error: "not running" }));
      }
      if (req.method === "GET" && path === "/health") return void sendJson(res, 200, { ok: true, agents: [...running.keys()].sort() });
      if (!bearerOk(req.headers.authorization, o.runtimeToken)) return void sendJson(res, 401, { error: "unauthorized" });

      if (req.method === "GET" && path === "/launch") return void sendJson(res, 200, { running: studioIds() });
      if (req.method === "POST" && path === "/launch") return void sendJson(res, 200, await launch(await readJson(req, 1 << 20)));
      const launched = path.match(/^\/launch\/([^/]+)$/);
      if (req.method === "DELETE" && launched && ID.test(launched[1])) return void sendJson(res, 200, await unlaunch(launched[1]));
      if (req.method === "POST" && path === "/chat") {
        const [status, out] = await chat(await readJson(req, 16384));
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
      say.warn(`${req.method} ${path} failed: ${(err as Error)?.message ?? err}`);
      sendJson(res, 500, { error: "internal error" });
    }
  });

  return {
    server,
    listen: (port: number, hostname: string) => listen(server, port, hostname),
    start,
    stop,
    launch,
    unlaunch,
    run,
    recover,
    running: () => [...running.keys()].sort(),
    hosted: (id: string) => {
      const r = running.get(id);
      return r?.kind === "profile" ? r.hosted : undefined;
    },
    async close() {
      closed = true;
      await Promise.all([...running.keys()].map((id) => stop(id)));
      await closeServer(server, 1000);
    },
  };
}

export type Runner = ReturnType<typeof createRunner>;
