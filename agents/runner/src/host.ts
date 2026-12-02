// One agent profile on its own port, as its OpenClaw gateway served it:
//   /plugins/a2a/*             the home-a2a plugin's A2A endpoint and Agent Card (no token: checked per message)
//   POST /v1/chat/completions  OpenAI-compatible chat (scripts/say.sh, control /chat), Bearer gateway.auth.token
import { randomUUID } from "node:crypto";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { type Agent, createAgent } from "../../home-a2a-plugin/src/agent.ts";
import { BASE, a2aRoute } from "../../home-a2a-plugin/src/http.ts";
import { type Tool, checkArgs, toolsFor } from "../../home-a2a-plugin/src/tools.ts";
import type { CustomAgents } from "./custom.ts";
import { ASK_TOOL, CARDS_TOOL, checkAskArgs, orchestrationTools } from "./orchestrate.ts";
import type { Chat, ChatAgent } from "./chat.ts";
import { HttpError, bearerOk, closeServer, listen, readJson, sendJson } from "./net.ts";
import type { Profile } from "./profile.ts";
import type { HistoryMessage } from "./sessions.ts";

export type Logger = { info(m: string): void; warn(m: string): void };

export type Hosted = {
  id: string;
  profile: Profile;
  agent: Agent;
  tools: Tool[];
  server: Server;
  chatAgent: ChatAgent;
  close(): Promise<void>;
};

const SESSION = /^[A-Za-z0-9_.:@-]{1,120}$/;
const MESSAGE_MAX = 8000; // characters of the person's message

export const prefixed = (id: string): Logger => ({
  info: (m) => console.log(`[${id}] ${m}`),
  warn: (m) => console.warn(`[${id}] ${m}`),
});

/** OpenAI message content: a string, or text parts. */
function textOf(content: unknown): string | null {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return null;
  const parts = content.filter((p) => p?.type === "text" && typeof p.text === "string").map((p) => p.text);
  return parts.length ? parts.join("\n") : null;
}

/** The person's and the assistant's messages of a request (a client's system messages are not used). */
export function chatMessages(raw: unknown): HistoryMessage[] {
  if (!Array.isArray(raw) || !raw.length) throw new HttpError(400, "messages must be a non-empty list");
  const out: HistoryMessage[] = [];
  for (const m of raw) {
    if (m?.role !== "user" && m?.role !== "assistant") continue;
    const content = textOf(m.content);
    if (content !== null) out.push({ role: m.role, content });
  }
  const last = out.at(-1);
  if (!last || last.role !== "user") throw new HttpError(400, "the last message must be the person's");
  if (last.content.length > MESSAGE_MAX) throw new HttpError(400, "the message is too long");
  return out;
}

export async function startHost(p: Profile, deps: { chat: Chat; logger?: Logger; custom?: CustomAgents }): Promise<Hosted> {
  const logger = deps.logger ?? prefixed(p.id);
  const agent = createAgent(p.plugin, logger);
  // LG Home Agent, the home's one door, also reads the A2A cards and asks the agent that fits (orchestrate.ts).
  const token = p.plugin.token || p.plugin.tokens?.[p.id];
  // Agents attached to the home (custom.ts) are on its list too, and it asks them itself.
  const door = p.id === "root" && p.plugin.hubUrl && token ? orchestrationTools({ hubUrl: p.plugin.hubUrl, token, custom: deps.custom }) : [];
  const tools = toolsFor(p.plugin, agent);
  const chatAgent: ChatAgent = {
    id: p.id,
    guide: p.guide,
    model: p.model,
    tools: [...tools, ...door],
    check: (t, args) => (t.name === ASK_TOOL ? checkAskArgs(args) : t.name === CARDS_TOOL ? [] : checkArgs(t as Tool, args)),
  };
  const a2a = a2aRoute(agent);

  async function completions(req: IncomingMessage, res: ServerResponse) {
    if (req.method !== "POST") return sendJson(res, 405, { error: { message: "use POST" } });
    if (!bearerOk(req.headers.authorization, p.token)) return sendJson(res, 401, { error: { message: "unauthorized" } });
    const body = await readJson(req, 256 * 1024);
    if (body?.stream === true) throw new HttpError(400, "streaming is not supported");
    const messages = chatMessages(body?.messages);
    const session = typeof body?.user === "string" && SESSION.test(body.user) ? body.user : undefined;
    const [status, out] = await deps.chat.turn(chatAgent, { session, messages });
    if ("error" in out) return sendJson(res, status, { error: { message: out.error } });
    return sendJson(res, 200, {
      id: `chatcmpl-${randomUUID()}`,
      object: "chat.completion",
      created: Math.floor(Date.now() / 1000),
      model: p.model,
      choices: [{ index: 0, message: { role: "assistant", content: out.reply }, finish_reason: "stop" }],
    });
  }

  const server = createServer(async (req, res) => {
    const path = (req.url ?? "").split("?")[0];
    try {
      if (path === BASE || path.startsWith(`${BASE}/`)) return void (await a2a(req, res));
      if (path === "/v1/chat/completions" && p.chat) return void (await completions(req, res));
      sendJson(res, 404, { error: "not found" });
    } catch (err) {
      if (res.headersSent) return void res.destroy();
      if (err instanceof HttpError) return void sendJson(res, err.status, { error: { message: err.message } });
      logger.warn(`request to ${path} failed: ${(err as Error)?.name ?? "error"}`);
      sendJson(res, 500, { error: { message: "internal error" } });
    }
  });
  await listen(server, p.port, p.host);
  const stopSubscriptions = agent.startSubscriptions();
  logger.info(`listening on ${p.host}:${p.port} (${p.plugin.role}${p.studio ? ", Studio" : ""})`);

  return {
    id: p.id, profile: p, agent, tools, server, chatAgent,
    async close() {
      stopSubscriptions();
      await closeServer(server);
    },
  };
}
