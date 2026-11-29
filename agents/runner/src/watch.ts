// A Studio assistant that checks by itself on a schedule (agent.json `watch`: every N minutes, or a daily HH:MM in
// Asia/Seoul). At its time the runtime starts one chat turn of the agent with CHECK_PROMPT and these two tools on
// top of its data sources' tools (light.ts); the turn's reply goes nowhere:
//   notify_user  one short message to its person: the Hub inbox (POST <hub>/inbox, its own Hub token), which the
//                Hub keeps for the person who added the agent; the smart home app shows it in the chat
//   save_note    one note for its next check (kept in memory, also shown in its chats as 지난 확인 메모)
// Texts are never logged.
import type { ChatTool } from "./chat.ts";
import { seoulNow } from "./net.ts";

/** What a tool needs to reach the Hub as this agent. */
export type HubAccess = { hubUrl: string; token: () => string | null };

/** POST <hub><path> as the agent; the Hub's JSON, or the error the model gets. Never throws. */
export async function hubPost(o: HubAccess, path: string, body: unknown): Promise<unknown> {
  const token = o.token();
  if (!token) return { error: "this agent is not connected" };
  const res = await fetch(`${o.hubUrl.replace(/\/+$/, "")}${path}`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(12_000),
  }).catch(() => null);
  if (!res) return { error: "the Hub could not be reached" };
  const data = (await res.json().catch(() => null)) as any;
  if (!res.ok) {
    const detail = data?.detail;
    const message = typeof detail?.message === "string" ? detail.message : `the Hub answered ${res.status}`;
    return { error: message, ...(typeof detail?.reason_code === "string" ? { reason_code: detail.reason_code } : {}) };
  }
  return data;
}

export const NOTIFY_TOOL = "notify_user";
export const NOTE_TOOL = "save_note";
export const NOTIFY_MAX = 300; // characters of one message (the Hub keeps at most 400)
export const NOTE_MAX = 1000;
export const WATCH_MIN = 10; // minutes between checks, at least (services/studio/templates.py)

export type Watch = { every_minutes?: number; at?: string };

/** What is wrong with agent.json's `watch` (null: fine). */
export function checkWatch(watch: unknown): string | null {
  if (watch === undefined) return null;
  if (!watch || typeof watch !== "object" || Array.isArray(watch)) return "watch must be {every_minutes} or {at}";
  const keys = Object.keys(watch);
  const w = watch as Record<string, unknown>;
  if (keys.length === 1 && keys[0] === "every_minutes" && Number.isInteger(w.every_minutes) && (w.every_minutes as number) >= WATCH_MIN && (w.every_minutes as number) <= 1440)
    return null;
  if (keys.length === 1 && keys[0] === "at" && /^([01]\d|2[0-3]):[0-5]\d$/.test(String(w.at))) return null;
  return `watch must be {every_minutes: ${WATCH_MIN}-1440} or {at: HH:MM}`;
}

/** The message that starts a scheduled check (the agent's guide says what to do then). */
export function checkPrompt(now?: Date): string {
  return `[정기 확인] ${seoulNow(now).text}. 안내에 적힌 대로 지금 확인하고, 알려 줄 만한 게 있을 때만 ${NOTIFY_TOOL}로 알린 뒤 ${NOTE_TOOL}로 다음 확인에 쓸 메모를 남기세요.`;
}

/** Whether a check is due now, given when the last one started (ms; 0: never) and on which Seoul day. */
export function due(watch: Watch | undefined, now: Date, last: { at: number; day: string }): boolean {
  if (!watch) return false;
  if (watch.every_minutes) return now.getTime() - last.at >= watch.every_minutes * 60_000;
  if (watch.at) {
    const s = seoulNow(now);
    return s.time === watch.at && s.day !== last.day;
  }
  return false;
}

export function checkNotifyArgs(args: unknown): string[] {
  const text = (args as Record<string, unknown> | null)?.text;
  if (typeof text !== "string" || !text.trim()) return ["/text must be the message"];
  if (text.length > NOTIFY_MAX) return [`/text must be at most ${NOTIFY_MAX} characters`];
  return [];
}

export function checkNoteArgs(args: unknown): string[] {
  const note = (args as Record<string, unknown> | null)?.note;
  if (typeof note !== "string") return ["/note must be text"];
  if (note.length > NOTE_MAX) return [`/note must be at most ${NOTE_MAX} characters`];
  return [];
}

export function notifyTool(o: HubAccess, sent?: () => void): ChatTool {
  return {
    name: NOTIFY_TOOL,
    description: `Send one short message (at most ${NOTIFY_MAX} characters, Korean) to your person's chat in the smart home app. Only when something is worth telling now.`,
    parameters: {
      type: "object",
      properties: { text: { type: "string", description: "the message, with the facts and links your tools returned" } },
      required: ["text"],
      additionalProperties: false,
    },
    async run(args: { text: string }) {
      const r = (await hubPost(o, "/inbox", { text: args.text.trim() })) as Record<string, unknown>;
      if (r && typeof r === "object" && "error" in r) return r;
      sent?.();
      return { sent: true };
    },
  };
}

/** The note an agent keeps between its checks. */
export class Notebook {
  note = "";
  saved = "";
}

export function noteTool(book: Notebook, now: () => Date = () => new Date()): ChatTool {
  return {
    name: NOTE_TOOL,
    description: `Keep one note (at most ${NOTE_MAX} characters) for your next scheduled check, e.g. the items and prices you saw. It replaces the last note.`,
    parameters: {
      type: "object",
      properties: { note: { type: "string" } },
      required: ["note"],
      additionalProperties: false,
    },
    async run(args: { note: string }) {
      book.note = args.note.trim();
      book.saved = seoulNow(now()).text;
      return { saved: true };
    },
  };
}

/** The note as a section of the system prompt ("" without one). */
export function notePrompt(book: Notebook): string {
  return book.note ? `## 지난 확인 메모 (${book.saved})\n${book.note}` : "";
}
