// One OpenAI-style chat/completions call to OpenRouter (or LLM_BASE_URL). Errors carry the status
// only: neither the prompt nor the answer ever ends up in an error message or a log.

export type ToolCall = { id: string; type?: "function"; function: { name: string; arguments?: string } };
/** A user message with photos: its text, then each image as a data: URL. */
export type ContentPart = { type: "text"; text: string } | { type: "image_url"; image_url: { url: string } };
export type LlmMessage =
  | { role: "system"; content: string }
  | { role: "user"; content: string | ContentPart[] }
  | { role: "assistant"; content: string | null; tool_calls?: ToolCall[] }
  | { role: "tool"; tool_call_id: string; content: string };
export type FunctionTool = { type: "function"; function: { name: string; description: string; parameters: unknown } };
/** One of OpenRouter's server tools (openrouter:web_search, openrouter:web_fetch): OpenRouter runs it inside the
 * call and gives the model its results; the call's usage counts the uses. */
export type ServerTool = { type: `openrouter:${string}`; parameters?: Record<string, unknown> };

export class LlmError extends Error {
  status: number;

  constructor(message: string, status = 502) {
    super(message);
    this.status = status;
  }
}

export async function complete(o: {
  url: string;
  key: string;
  model: string;
  messages: LlmMessage[];
  tools?: (FunctionTool | ServerTool)[];
  signal?: AbortSignal;
}): Promise<{ content: string | null; tool_calls: ToolCall[]; serverUses: number }> {
  let res: Response;
  try {
    res = await fetch(`${o.url.replace(/\/+$/, "")}/chat/completions`, {
      method: "POST",
      headers: { authorization: `Bearer ${o.key}`, "content-type": "application/json" },
      body: JSON.stringify({ model: o.model, messages: o.messages, ...(o.tools?.length ? { tools: o.tools } : {}) }),
      signal: o.signal,
    });
  } catch (err) {
    const timeout = (err as Error)?.name === "TimeoutError" || (err as Error)?.name === "AbortError";
    throw timeout ? new LlmError("the LLM took too long", 504) : new LlmError("the LLM could not be reached");
  }
  if (!res.ok) throw new LlmError(`the LLM answered ${res.status}`);
  const data: any = await res.json().catch(() => null);
  const message = data?.choices?.[0]?.message;
  if (!message || typeof message !== "object") throw new LlmError("the LLM answer had no message");
  const used = data?.usage?.server_tool_use_details ?? {};
  return {
    content: typeof message.content === "string" ? message.content : null,
    tool_calls: Array.isArray(message.tool_calls) ? message.tool_calls.filter((c: any) => c && typeof c.id === "string" && c.function) : [],
    serverUses: Number(used.tool_calls_executed ?? used.web_search_requests ?? 0) || 0,
  };
}
