// A2A v1.0 for text conversations with Studio's light agents: a SendMessage with TextParts in, a Task out
// whose status message (and, when it completed, artifact) holds the answer as a TextPart. A rejection
// also carries a DataPart {accepted, reason_code, message} like every Home A2A result (spec 2).
import { randomUUID } from "node:crypto";

export type TextState = "TASK_STATE_COMPLETED" | "TASK_STATE_REJECTED" | "TASK_STATE_FAILED";

/** The text of a message: its TextParts joined ("" when it has none). */
export function textOf(message: any): string {
  const parts: any[] = Array.isArray(message?.parts) ? message.parts : [];
  return parts
    .filter((p) => typeof p?.text === "string")
    .map((p) => p.text)
    .join("\n")
    .trim();
}

export function textTask(rpcId: unknown, contextId: string | undefined, state: TextState, text: string, data?: Record<string, unknown>) {
  const context = contextId ?? randomUUID();
  return {
    jsonrpc: "2.0",
    id: rpcId ?? null,
    result: {
      task: {
        id: randomUUID(),
        contextId: context,
        status: {
          state,
          timestamp: new Date().toISOString(),
          message: { messageId: randomUUID(), contextId: context, role: "ROLE_AGENT", parts: [{ text }, ...(data ? [{ data }] : [])] },
        },
        ...(state === "TASK_STATE_COMPLETED" ? { artifacts: [{ artifactId: randomUUID(), name: "reply", parts: [{ text }] }] } : {}),
      },
    },
  };
}
