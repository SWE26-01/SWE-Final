// One chat turn with an agent: OpenRouter's tool calling over the agent's tools (home-a2a plugin),
// with its AGENTS.md and the home's clock as the system prompt. Sessions stay in memory (sessions.ts).
// A turn may carry photos (data: URLs): they go to the model with the person's words, and the turn runs on
// the vision model (VISION_MODEL) when the agent's own may not read images; history keeps only "[사진 N장]".
// Nothing a person or the model wrote is ever logged: not the messages, not the photos, not the tool arguments.
import { type ContentPart, type FunctionTool, type LlmMessage, LlmError, type ServerTool, type ToolCall, complete } from "./llm.ts";
import { seoulNow } from "./net.ts";
import { type HistoryMessage, Sessions } from "./sessions.ts";

/** What a tool may know of the turn it runs in: the Hub's turn of a person's chat message (orchestrate.ts). */
export type ToolContext = { turn?: string; images?: string[] }; // images: the person's photos of this turn

export type ChatTool = {
  name: string;
  description: string;
  parameters: unknown;
  maxOutput?: number; // bytes of its answer the model gets (default TOOL_OUTPUT_MAX)
  run(args: any, ctx?: ToolContext): Promise<unknown>;
};

export type ChatAgent = {
  id: string;
  guide: string; // AGENTS.md
  model: string;
  tools: ChatTool[];
  check?: (tool: ChatTool, args: unknown) => string[]; // problems with a model's arguments
  extra?: () => string; // more system prompt, e.g. a routine's last run
  serverTools?: ServerTool[]; // OpenRouter runs these inside the call (web search, reading a page)
};

export type ChatInput = { session?: string; messages: HistoryMessage[]; images?: string[]; turn?: string };

export const MAX_IMAGES = 3;
export const IMAGE_MAX = 4_000_000; // characters of one image's data: URL (about 3 MB)
const IMAGE = /^data:image\/(jpeg|png|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$/;

/** What is wrong with a turn's photos (null: fine). */
export function checkImages(images: unknown): string | null {
  if (images === undefined) return null;
  if (!Array.isArray(images) || images.length > MAX_IMAGES) return `at most ${MAX_IMAGES} images`;
  for (const image of images) {
    if (typeof image !== "string" || image.length > IMAGE_MAX || !IMAGE.test(image)) return "each image must be a data:image/(jpeg|png|webp|gif);base64 URL";
  }
  return null;
}
export type ChatResult = [status: number, body: { reply: string } | { error: string }];

export const MAX_ROUNDS = 8; // LLM calls per turn
export const DEADLINE_MS = 150_000; // a whole turn, under the Hub's 180 s
export const TOOL_OUTPUT_MAX = 8 * 1024; // bytes of one tool result given back to the model
export const ROUND_CAP_REPLY = "요청을 처리하는 단계가 너무 길어져서 멈췄어요. 조금 더 간단하게 다시 말씀해 주세요.";

/** A tool's answer as the model sees it, at most `max` bytes. */
/** The arguments' names and types for the log ("device:string command:string"), never their values. */
export function shape(raw: unknown): string {
  if (typeof raw !== "string" || !raw) return ""
  try {
    const args = JSON.parse(raw);
    if (!args || typeof args !== "object" || Array.isArray(args)) return typeof args;
    return Object.entries(args).map(([k, v]) => `${k.slice(0, 24)}:${Array.isArray(v) ? "array" : typeof v}`).join(" ");
  } catch {
    return "not json";
  }
}

/** A tool result in a few words for the log: ok, or the error/reason code it carries. */
export function outcome(output: string): string {
  try {
    const r = JSON.parse(output);
    if (r && typeof r === "object") {
      if (typeof r.error === "string") return `error: ${r.error.slice(0, 60)}${Array.isArray(r.problems) ? ` ${r.problems.join("; ").slice(0, 120)}` : ""}`;
      if (typeof r.reason_code === "string") {
        // A refusal's message is written by code (what was wrong with the request), cut short.
        const why = r.accepted === false && r.reason_code === "BAD_REQUEST" && typeof r.message === "string" ? `: ${r.message.replace(/=[^\s,]*/g, "=…").slice(0, 80)}` : "";
        return `${r.accepted === false ? "refused" : "ok"} ${r.reason_code}${why}`;
      }
    }
  } catch {
    // a non-JSON tool result
  }
  return "ok";
}

export function capped(text: string, max = TOOL_OUTPUT_MAX): string {
  if (Buffer.byteLength(text) <= max) return text;
  const note = " ...[truncated]";
  return Buffer.from(text).subarray(0, max - Buffer.byteLength(note)).toString("utf8").replace(/�+$/, "") + note;
}

export function createChat(o: {
  apiKey: string;
  llmUrl: string;
  sessions?: Sessions;
  maxRounds?: number;
  deadlineMs?: number;
  now?: () => Date;
  visionModel?: string; // the model of a turn with photos
}) {
  const sessions = o.sessions ?? new Sessions();
  const maxRounds = o.maxRounds ?? MAX_ROUNDS;

  async function runTool(agent: ChatAgent, call: ToolCall, ctx: ToolContext): Promise<string> {
    const tool = agent.tools.find((t) => t.name === call.function?.name);
    if (!tool) return JSON.stringify({ error: "unknown tool", tools: agent.tools.map((t) => t.name) });
    let args: unknown;
    try {
      args = call.function.arguments ? JSON.parse(call.function.arguments) : {};
    } catch {
      return JSON.stringify({ error: "the arguments are not valid JSON" });
    }
    const problems = agent.check?.(tool, args) ?? [];
    if (problems.length) return JSON.stringify({ error: "invalid arguments", problems });
    try {
      return capped(JSON.stringify((await tool.run(args, ctx)) ?? null), tool.maxOutput);
    } catch (err) {
      return JSON.stringify({ error: `the tool failed: ${(err as Error)?.message ?? err}` });
    }
  }

  async function turn(agent: ChatAgent, input: ChatInput): Promise<ChatResult> {
    if (!o.apiKey) return [503, { error: "OPENROUTER_API_KEY is not set" }];
    const last = input.messages.at(-1);
    if (!last || last.role !== "user" || !last.content.trim()) return [400, { error: "the last message must be the person's" }];
    const history = input.session ? sessions.history(agent.id, input.session) : input.messages.slice(0, -1);
    const system = [agent.guide.trim(), `Current time in the home (Asia/Seoul): ${seoulNow(o.now?.()).text}.`, agent.extra?.() ?? ""].filter(Boolean).join("\n\n");
    const images = input.images ?? [];
    const asked: string | ContentPart[] = images.length
      ? [{ type: "text", text: last.content }, ...images.map((url) => ({ type: "image_url" as const, image_url: { url } }))]
      : last.content;
    const model = images.length && o.visionModel ? o.visionModel : agent.model;
    const messages: LlmMessage[] = [{ role: "system", content: system }, ...history, { role: "user", content: asked }];
    const tools: (FunctionTool | ServerTool)[] = [
      ...agent.tools.map((t): FunctionTool => ({ type: "function", function: { name: t.name, description: t.description, parameters: t.parameters } })),
      ...(agent.serverTools ?? []),
    ];
    const signal = AbortSignal.timeout(o.deadlineMs ?? DEADLINE_MS);

    let reply = ROUND_CAP_REPLY;
    try {
      for (let round = 0; round < maxRounds; round++) {
        const answer = await complete({ url: o.llmUrl, key: o.apiKey, model, messages, tools, signal });
        // How many web searches or page reads OpenRouter ran for it (they cost per use), never what.
        if (answer.serverUses) console.log(`[chat] ${agent.id} round ${round + 1}: ${answer.serverUses} server tool use(s)`);
        if (!answer.tool_calls.length) {
          reply = answer.content ?? "";
          break;
        }
        messages.push({ role: "assistant", content: answer.content, tool_calls: answer.tool_calls });
        for (const call of answer.tool_calls) {
          if (signal.aborted) throw new LlmError("the turn took too long", 504);
          const output = await runTool(agent, call, { turn: input.turn, images });
          messages.push({ role: "tool", tool_call_id: call.id, content: output });
          // Which tool and how it ended, never the person's words or a value.
          console.log(`[chat] ${agent.id} round ${round + 1}: ${call.function?.name ?? "?"}(${shape(call.function?.arguments)}) -> ${outcome(output)}`);
        }
      }
    } catch (err) {
      return err instanceof LlmError ? [err.status, { error: err.message }] : [502, { error: "the chat failed" }];
    }
    const said = images.length ? `[사진 ${images.length}장] ${last.content}` : last.content;
    if (input.session) sessions.add(agent.id, input.session, { user: said, assistant: reply });
    return [200, { reply }];
  }

  return { turn, sessions };
}

export type Chat = ReturnType<typeof createChat>;
