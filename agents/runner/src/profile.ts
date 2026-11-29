// Reads an agent profile in OpenClaw's openclaw.json5 format, only for the parts the runner uses:
//   gateway.port, gateway.bind (loopback | lan), gateway.auth.token,
//   gateway.http.endpoints.chatCompletions.enabled, agents.defaults.model.primary,
//   plugins.entries.home-a2a.config, and AGENTS.md next to the profile.
// Like OpenClaw: JSON5; `$include` (a path or a list of paths, relative to the including file and
// inside agents/) merged under its sibling keys, which win; `${VAR}` / `${VAR:-default}` from the
// agent's environment (unset: ""). Studio's light agents (agent.json + AGENTS.md) are read by loadLight.
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { basename, dirname, isAbsolute, join, relative, resolve } from "node:path";
import JSON5 from "json5";
import type { Config } from "../../home-a2a-plugin/src/agent.ts";
import { type Action, checkAction } from "../../home-a2a-plugin/src/core.ts";
import { type SettingDecl, checkDecls } from "./settings.ts";
import { type Watch, checkWatch } from "./watch.ts";

export type Env = Record<string, string | undefined>;

export class ProfileError extends Error {}

export type Profile = {
  id: string;
  dir: string;
  studio: boolean; // made in Studio (agents/generated), not a platform agent (agents/internal)
  port: number;
  host: string;
  token: string; // gateway.auth.token: the Bearer for POST /v1/chat/completions
  chat: boolean; // gateway.http.endpoints.chatCompletions.enabled
  model: string; // OpenRouter model id
  plugin: Config; // plugins.entries.home-a2a.config
  guide: string; // AGENTS.md: the chat's system prompt
};

export type LightSpec = {
  id: string;
  kind: "assistant" | "routine";
  name: string;
  description: string;
  draft?: string;
  routine?: { at: string; via: string; requests: Action[] };
  settings?: SettingDecl[]; // per-install settings the person fills in when connecting it (settings.ts)
  tools?: string[]; // the tools Studio gave it (light.ts offers no other, and only with their source)
  sources?: string[]; // its data sources without a Google login: shopping.search, web.search, web.read
  watch?: Watch; // an assistant that checks by itself: every N minutes or at a daily time (watch.ts)
};

export const STUDIO_PORTS = { min: 19400, max: 24999 }; // services/studio/harness.py PORT_RANGE
export const DEFAULT_MODEL = "anthropic/claude-haiku-5.5";
const MAX_INCLUDE_DEPTH = 8;
const BIND: Record<string, string> = { loopback: "127.0.0.1", lan: "0.0.0.0" };
const VAR = /\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}/g;
const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype"]);

const isObject = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);
const obj = (v: unknown): Record<string, unknown> => (isObject(v) ? v : {});

/** `${VAR}` and `${VAR:-default}` (the default also when VAR is empty, as in the shell); unset is "". */
export const substitute = (text: string, env: Env) => text.replace(VAR, (_, name: string, fallback?: string) => env[name] || (fallback ?? ""));

/** OpenRouter's id for a profile's model ("openrouter/anthropic/x" -> "anthropic/x"), else AGENT_MODEL, else Haiku. */
export const modelId = (primary: string | undefined, env: Env) => (primary || env.AGENT_MODEL || DEFAULT_MODEL).replace(/^openrouter\//, "");

/** Objects merge key by key; anything else from `over` replaces what `base` had. */
export function merge(base: unknown, over: unknown): unknown {
  if (!isObject(base) || !isObject(over)) return over;
  const out: Record<string, unknown> = { ...base };
  for (const [k, v] of Object.entries(over)) out[k] = k in out ? merge(out[k], v) : v;
  return out;
}

function inside(file: string, root: string) {
  const r = relative(root, file);
  return r !== "" && !r.startsWith("..") && !isAbsolute(r);
}

/** A JSON5 file with its `$include`s resolved and variables substituted. Every file must be inside `root`. */
export function loadJson5(file: string, env: Env, root: string): Record<string, unknown> {
  return load(file, env, realpathSync(root), []);
}

function load(file: string, env: Env, root: string, chain: string[]): Record<string, unknown> {
  const shown = (f: string) => relative(root, f) || f;
  let real: string;
  try {
    real = realpathSync(file);
  } catch {
    throw new ProfileError(`${shown(file)}: not found`);
  }
  if (!inside(real, root)) throw new ProfileError(`${shown(file)}: outside ${root}`);
  if (chain.includes(real)) throw new ProfileError(`$include cycle: ${[...chain, real].map(shown).join(" -> ")}`);
  if (chain.length > MAX_INCLUDE_DEPTH) throw new ProfileError(`${shown(real)}: $include nested deeper than ${MAX_INCLUDE_DEPTH}`);
  let parsed: unknown;
  try {
    parsed = JSON5.parse(readFileSync(real, "utf8"));
  } catch (err) {
    throw new ProfileError(`${shown(real)}: ${(err as Error).message}`);
  }
  const value = expand(parsed, real, env, root, [...chain, real]);
  if (!isObject(value)) throw new ProfileError(`${shown(real)}: must hold an object`);
  return value;
}

function expand(node: unknown, file: string, env: Env, root: string, chain: string[]): unknown {
  if (typeof node === "string") return substitute(node, env);
  if (Array.isArray(node)) return node.map((n) => expand(n, file, env, root, chain));
  if (!isObject(node)) return node;
  let merged: unknown = {};
  if ("$include" in node) {
    const include = expand(node.$include, file, env, root, chain);
    const paths = typeof include === "string" ? [include] : Array.isArray(include) && include.every((p) => typeof p === "string") ? include : [];
    if (!paths.length) throw new ProfileError(`${relative(root, file)}: $include must be a path or a list of paths`);
    for (const p of paths) merged = merge(merged, load(resolve(dirname(file), p), env, root, chain));
  }
  const siblings: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(node)) if (k !== "$include" && !UNSAFE_KEYS.has(k)) siblings[k] = expand(v, file, env, root, chain);
  return merge(merged, siblings);
}

function portOf(url: unknown): number {
  try {
    return Number(new URL(String(url)).port);
  } catch {
    return Number.NaN;
  }
}

/** `<dir>/openclaw.json5` and `<dir>/AGENTS.md`; the folder name is the agent id. */
export function loadProfile(dir: string, o: { agentsDir: string; env: Env; studio?: boolean }): Profile {
  const id = basename(dir);
  const raw = loadJson5(join(dir, "openclaw.json5"), o.env, o.agentsDir);
  const gateway = obj(raw.gateway);
  const port = gateway.port;
  if (typeof port !== "number" || !Number.isInteger(port) || port < 1 || port > 65535) throw new ProfileError(`${id}: gateway.port must be a port number`);
  const host = BIND[String(gateway.bind ?? "loopback")];
  if (!host) throw new ProfileError(`${id}: gateway.bind must be loopback or lan`);
  const token = obj(gateway.auth).token;
  const chat = obj(obj(obj(gateway.http).endpoints).chatCompletions).enabled === true;
  const primary = obj(obj(obj(raw.agents).defaults).model).primary;

  const config = obj(obj(obj(raw.plugins).entries)["home-a2a"]).config;
  if (!isObject(config)) throw new ProfileError(`${id}: plugins.entries.home-a2a.config is missing`);
  const plugin = { ...config, peers: obj(config.peers), tokens: obj(config.tokens) } as Config;
  if (plugin.agentId !== id) throw new ProfileError(`${id}: agentId ${JSON.stringify(plugin.agentId)} is not the folder name`);
  if (!["home", "room", "external"].includes(plugin.role)) throw new ProfileError(`${id}: role must be home, room or external`);
  const publicPort = portOf(plugin.publicUrl);
  if (publicPort !== port) throw new ProfileError(`${id}: publicUrl port ${publicPort} is not gateway.port ${port}`);
  if (o.studio && (port < STUDIO_PORTS.min || port > STUDIO_PORTS.max))
    throw new ProfileError(`${id}: a Studio agent's port must be ${STUDIO_PORTS.min}-${STUDIO_PORTS.max}, not ${port}`);

  const guide = join(dir, "AGENTS.md");
  return {
    id, dir, studio: !!o.studio, port, host,
    token: typeof token === "string" ? token : "",
    chat,
    model: modelId(typeof primary === "string" ? primary : undefined, o.env),
    plugin,
    guide: existsSync(guide) ? readFileSync(guide, "utf8") : "",
  };
}

/** A light agent made in Studio (assistant or routine): `<dir>/agent.json` and `<dir>/AGENTS.md`. */
export function loadLight(dir: string): { spec: LightSpec; guide: string } {
  const id = basename(dir);
  let spec: any;
  try {
    spec = JSON.parse(readFileSync(join(dir, "agent.json"), "utf8"));
  } catch (err) {
    throw new ProfileError(`${id}: agent.json: ${(err as Error).message}`);
  }
  if (!isObject(spec) || spec.id !== id) throw new ProfileError(`${id}: agent.json must name this agent`);
  if (spec.kind !== "assistant" && spec.kind !== "routine") throw new ProfileError(`${id}: kind must be assistant or routine`);
  if (spec.kind === "routine") {
    const r = obj(spec.routine);
    const requests = Array.isArray(r.requests) ? r.requests : [];
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(String(r.at)) || !requests.length || requests.some((a) => checkAction(a) !== null))
      throw new ProfileError(`${id}: a routine needs \`at\` (HH:MM) and device.control actions`);
  }
  const bad = checkDecls(spec.settings);
  if (bad) throw new ProfileError(`${id}: ${bad}`);
  if (spec.tools !== undefined && (!Array.isArray(spec.tools) || spec.tools.some((t: unknown) => typeof t !== "string")))
    throw new ProfileError(`${id}: tools must be a list of tool names`);
  if (spec.sources !== undefined && (!Array.isArray(spec.sources) || spec.sources.some((t: unknown) => typeof t !== "string")))
    throw new ProfileError(`${id}: sources must be a list of source ids`);
  const watch = checkWatch(spec.watch);
  if (watch || (spec.watch !== undefined && spec.kind !== "assistant")) throw new ProfileError(`${id}: ${watch ?? "only an assistant has a schedule"}`);
  const guide = join(dir, "AGENTS.md");
  return {
    spec: { ...spec, name: typeof spec.name === "string" && spec.name ? spec.name : id, description: typeof spec.description === "string" ? spec.description : "" },
    guide: existsSync(guide) ? readFileSync(guide, "utf8") : "",
  };
}
