// Studio's light agents (services/studio/render.py render_light): no profile and no port of their own.
// An assistant only chats (its AGENTS.md is the system prompt, no tools). A routine also sends, at its
// time of day (Asia/Seoul), one device.control per approved device to the LG Home Agent with its own
// Hub token, through the plugin's agent.call, so the Event Collector gets the same out/out-result lines.
// Its Agent Card is public at the control API: GET /agents/<id>/.well-known/agent-card.json.
import { randomUUID } from "node:crypto";
import { createAgent } from "../../home-a2a-plugin/src/agent.ts";
import type { ChatAgent } from "./chat.ts";
import type { Logger } from "./host.ts";
import { seoulNow } from "./net.ts";
import type { LightSpec } from "./profile.ts";

export type RoutineRun = { request_id: string; results: Record<string, unknown>[] };

export type LightAgent = {
  id: string;
  spec: LightSpec;
  card: Record<string, unknown>;
  chatAgent: ChatAgent;
  run(): Promise<RoutineRun>;
  stop(): void;
};

export function lightCard(spec: LightSpec, publicUrl: string) {
  const url = `${publicUrl.replace(/\/+$/, "")}/agents/${spec.id}`;
  const asks = spec.routine ? spec.routine.requests.map((r) => `request:${r.device}`) : [];
  return {
    name: spec.name,
    description: spec.description,
    version: "0.1.0",
    supportedInterfaces: [{ url: `${url}/a2a/v1`, protocolBinding: "JSONRPC", protocolVersion: "1.0" }],
    capabilities: { streaming: false, pushNotifications: false },
    defaultInputModes: ["text/plain"],
    defaultOutputModes: ["text/plain"],
    skills: [{ id: "chat", name: spec.name, description: spec.description || spec.name, tags: ["external", ...asks], inputModes: ["text/plain"], outputModes: ["text/plain"] }],
  };
}

export function startLight(
  spec: LightSpec,
  guide: string,
  token: string,
  o: { rootUrl: string; collectorUrl: string; publicUrl: string; model: string; logger: Logger; tickMs?: number; now?: () => Date },
): LightAgent {
  // The plugin's agent, only to call the LG Home Agent as this agent (its token) and log like every agent.
  const agent = createAgent(
    { agentId: spec.id, role: "external", publicUrl: `${o.publicUrl}/agents/${spec.id}`, peers: { root: o.rootUrl }, tokens: {}, token, collectorUrl: o.collectorUrl },
    o.logger,
  );
  let last: (RoutineRun & { at: string }) | null = null;
  let lastDay = "";

  async function run(): Promise<RoutineRun> {
    const request_id = randomUUID();
    const results: Record<string, unknown>[] = [];
    for (const action of spec.routine?.requests ?? []) {
      const r = await agent.call("root", { type: "device.control", request_id, target: "root", action });
      results.push({ action, ...r });
    }
    last = { at: new Date().toISOString(), request_id, results };
    o.logger.info(`routine ${request_id}: ${results.map((r) => r.reason_code).join(", ")}`);
    return { request_id, results };
  }

  const timer = spec.routine
    ? setInterval(() => {
        const now = seoulNow(o.now?.());
        if (now.time !== spec.routine!.at || lastDay === now.day) return;
        lastDay = now.day;
        run().catch((err) => o.logger.warn(`routine failed: ${(err as Error)?.message ?? err}`));
      }, o.tickMs ?? 20_000)
    : null;
  timer?.unref();
  o.logger.info(`started (light ${spec.kind}${spec.routine ? `, daily ${spec.routine.at}` : ""})`);

  return {
    id: spec.id,
    spec,
    card: lightCard(spec, o.publicUrl),
    chatAgent: {
      id: spec.id, guide, model: o.model, tools: [],
      extra: () => (spec.routine && last ? `## Last run\n${JSON.stringify(last)}` : ""),
    },
    run,
    stop: () => timer && clearInterval(timer),
  };
}
