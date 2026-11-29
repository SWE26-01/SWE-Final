// The home's agents in one Node process, without OpenClaw (scripts/run_agents.sh; the `agents`
// container's default). It reads the same openclaw.json5 profiles: every agents/internal/<id>/ (today
// the LG Home Agent, root) gets its port with the home-a2a plugin's A2A endpoint and an OpenAI-compatible
// chat; the control API (control.ts) starts the agents made in Studio when the Hub connects them.
//   node agents/runner/src/main.ts      (Node 24 runs the TypeScript sources as they are)
// Environment: RUNTIME_TOKEN, AGENT_HUB_URL, EVENT_COLLECTOR_URL, OPENROUTER_API_KEY, LLM_BASE_URL,
// AGENT_MODEL, AGENT_HOME, LAUNCHER_PORT (18700), LAUNCHER_HOST, LAUNCHER_PUBLIC_URL, ROOT_AGENT_URL,
// plus whatever the profiles read (agents/shared.json5, agents/gateway.json5).
import { existsSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createChat } from "./chat.ts";
import { createRunner } from "./control.ts";
import { prefixed } from "./host.ts";

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const AGENTS = join(REPO, "agents");
const env = process.env;
const say = prefixed("runner");
const PORT = Number(env.LAUNCHER_PORT || 18700);
const HOST = env.LAUNCHER_HOST || "127.0.0.1";
const trim = (url: string | undefined) => (url ?? "").replace(/\/+$/, "");

// A stray failure (a peer that hung up, a timer) is logged; it never takes every agent down with it.
process.on("unhandledRejection", (err) => say.warn(`unhandled rejection: ${(err as Error)?.stack ?? err}`));

const runner = createRunner({
  agentsDir: AGENTS,
  home: env.AGENT_HOME || join(env.HOME ?? "/tmp", ".home-a2a"),
  env,
  runtimeToken: env.RUNTIME_TOKEN ?? "",
  hubUrl: trim(env.AGENT_HUB_URL),
  rootUrl: trim(env.ROOT_AGENT_URL) || "http://127.0.0.1:19040/plugins/a2a",
  collectorUrl: trim(env.EVENT_COLLECTOR_URL),
  publicUrl: trim(env.LAUNCHER_PUBLIC_URL) || `http://127.0.0.1:${PORT}`,
  controlPort: PORT,
  chat: createChat({ apiKey: env.OPENROUTER_API_KEY ?? "", llmUrl: trim(env.LLM_BASE_URL) || "https://openrouter.ai/api/v1" }),
});

const internal = join(AGENTS, "internal");
for (const id of existsSync(internal) ? readdirSync(internal).sort() : []) {
  if (!existsSync(join(internal, id, "openclaw.json5"))) continue;
  await runner.start(id).catch((err) => say.warn(`${id} not started: ${(err as Error).message}`));
}
await runner.listen(PORT, HOST);
say.info(`control API on ${HOST}:${PORT}; agents: ${runner.running().join(", ") || "none"}`);
if (!env.RUNTIME_TOKEN) say.warn("RUNTIME_TOKEN is not set: every control call is refused");
if (!env.OPENROUTER_API_KEY) say.warn("OPENROUTER_API_KEY is not set: A2A works, chats answer 503");
if (env.AGENT_HUB_URL && env.RUNTIME_TOKEN) void runner.recover(); // Studio agents connected before a restart

for (const signal of ["SIGTERM", "SIGINT"] as const)
  process.on(signal, () => {
    say.info(`${signal}: stopping`);
    void runner.close().finally(() => process.exit(0));
  });
