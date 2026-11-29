// The home's agents in one Node process, without OpenClaw (scripts/run_agents.sh; the `agents` container's
// default). RUNNER_MODE=home (default) reads the same openclaw.json5 profiles: every agents/internal/<id>/
// (today the LG Home Agent, root) gets its port with the home-a2a plugin's A2A endpoint and an
// OpenAI-compatible chat. RUNNER_MODE=cloud (AWS) loads no home profile and hosts only the light agents made
// in Studio, path-based on the control port. In both, the control API (control.ts) deploys, connects and
// disconnects the agents made in Studio when the Agent Hub says so.
//   node agents/runner/src/main.ts      (Node 24 runs the TypeScript sources as they are)
// Environment: RUNNER_MODE, RUNTIME_TOKEN, AGENT_HUB_URL, EVENT_COLLECTOR_URL, OPENROUTER_API_KEY, LLM_BASE_URL,
// AGENT_MODEL, AGENT_HOME, LAUNCHER_PORT (18700), LAUNCHER_HOST, PUBLIC_BASE_URL (or LAUNCHER_PUBLIC_URL),
// ROOT_AGENT_URL, GOOGLE_CALENDAR_URL, GMAIL_API_URL (both default to Google's), plus whatever the profiles read
// (agents/shared.json5, agents/gateway.json5).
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
const MODE = (env.RUNNER_MODE || "home") as "home" | "cloud";
const PORT = Number(env.LAUNCHER_PORT || 18700);
const HOST = env.LAUNCHER_HOST || "127.0.0.1";
const trim = (url: string | undefined) => (url ?? "").replace(/\/+$/, "");

if (MODE !== "home" && MODE !== "cloud") {
  say.warn(`RUNNER_MODE must be home or cloud, not ${JSON.stringify(MODE)}`);
  process.exit(2);
}

// A stray failure (a peer that hung up, a timer) is logged; it never takes every agent down with it.
process.on("unhandledRejection", (err) => say.warn(`unhandled rejection: ${(err as Error)?.stack ?? err}`));

const runner = createRunner({
  mode: MODE,
  agentsDir: AGENTS,
  home: env.AGENT_HOME || join(env.HOME ?? "/tmp", ".home-a2a"),
  env,
  runtimeToken: env.RUNTIME_TOKEN ?? "",
  hubUrl: trim(env.AGENT_HUB_URL),
  rootUrl: trim(env.ROOT_AGENT_URL) || "http://127.0.0.1:19040/plugins/a2a",
  collectorUrl: trim(env.EVENT_COLLECTOR_URL),
  publicUrl: trim(env.PUBLIC_BASE_URL) || trim(env.LAUNCHER_PUBLIC_URL) || `http://127.0.0.1:${PORT}`,
  calendarUrl: trim(env.GOOGLE_CALENDAR_URL) || undefined,
  gmailUrl: trim(env.GMAIL_API_URL) || undefined,
  controlPort: PORT,
  scheduledChecks: trim(env.SCHEDULED_CHECKS).toLowerCase() === "on", // an LLM call per check: off unless asked
  chat: createChat({
    apiKey: env.OPENROUTER_API_KEY ?? "",
    llmUrl: trim(env.LLM_BASE_URL) || "https://openrouter.ai/api/v1",
    visionModel: trim(env.VISION_MODEL) || "anthropic/claude-haiku-5.5", // a turn with photos (AGENT_MODEL may not read them)
  }),
});

const internal = join(AGENTS, "internal");
if (MODE === "home")
  for (const id of existsSync(internal) ? readdirSync(internal).sort() : []) {
    if (!existsSync(join(internal, id, "openclaw.json5"))) continue;
    await runner.start(id).catch((err) => say.warn(`${id} not started: ${(err as Error).message}`));
  }
await runner.listen(PORT, HOST);
say.info(`${MODE} mode, control API on ${HOST}:${PORT}; agents: ${runner.running().join(", ") || "none"}`);
say.info(`scheduled checks ${trim(env.SCHEDULED_CHECKS).toLowerCase() === "on" ? "on" : "off (SCHEDULED_CHECKS=on runs them)"}`);
if (!env.RUNTIME_TOKEN) say.warn("RUNTIME_TOKEN is not set: every control call is refused");
if (!env.OPENROUTER_API_KEY) say.warn("OPENROUTER_API_KEY is not set: A2A works, chats answer 503");
void runner.recover(); // the Studio agents deployed or connected before a restart

for (const signal of ["SIGTERM", "SIGINT"] as const)
  process.on(signal, () => {
    say.info(`${signal}: stopping`);
    void runner.close().finally(() => process.exit(0));
  });
