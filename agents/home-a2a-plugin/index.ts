// OpenClaw plugin entry: a thin adapter that gives OpenClaw one agent profile's A2A v1.0 endpoint
// (src/http.ts) and tools (src/tools.ts). The runner (agents/runner) serves the same modules without
// OpenClaw; nothing under src/ imports OpenClaw.
import { createAgent, type Config } from "./src/agent.ts";
import { BASE, a2aRoute } from "./src/http.ts";
import { toolsFor } from "./src/tools.ts";

const text = (v: unknown) => ({ content: [{ type: "text" as const, text: JSON.stringify(v, null, 2) }], details: v });

export default {
  id: "home-a2a",
  name: "Home A2A",
  description: "Smart-home agents over standard A2A v1.0 (context sharing, subscription, ownership, policy)",
  register(api: any) {
    const cfg = api.pluginConfig as Config;
    if (!cfg?.agentId) return api.logger.warn("home-a2a: plugins.entries.home-a2a.config.agentId missing; disabled");
    const agent = createAgent(cfg, api.logger);

    // auth "plugin": bearer tokens are verified per peer in agent.inbound
    api.registerHttpRoute({ path: BASE, auth: "plugin", match: "prefix", handler: a2aRoute(agent) });

    let stopSubs = () => {};
    api.registerService({
      id: "home-a2a-subscriptions",
      start: () => void (stopSubs = agent.startSubscriptions()),
      stop: () => stopSubs(),
    });

    for (const t of toolsFor(cfg, agent))
      api.registerTool({
        name: t.name,
        label: t.name,
        description: t.description,
        parameters: t.parameters,
        execute: async (_id: string, params: any) => text(await t.run(params)),
      });
  },
};
