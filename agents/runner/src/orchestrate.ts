// LG Home Agent as the home's one door. Every message of the phone chat comes to it first (Hub POST
// /agents/root/chat, which opens a "turn" for that person's message). When the message needs what another agent
// knows, LG Home Agent itself
//   list_agent_cards  reads the A2A Agent Cards of the agents this person may use (Hub GET /turns/<turn>/cards),
//   ask_agent         asks the one that fits over A2A.
// A cloud agent (운동·식단·건강) gets the A2A SendMessage from LG Home Agent itself: the Hub checks the person may
// use it, connects it for them if needed and gives a pass for that agent and this turn only (POST
// /turns/<turn>/pass; the agent checks it with the Hub). The agent answers LG Home Agent with conclusions and no
// record value (metadata audience "home"), LG Home Agent tells the Hub what came of it (POST /turns/<turn>/answered:
// whether it answered, its steps and the device changes, never the answer) and combines the answers into one.
// When the person asks to see their own records (`for_person`), and for other agents (Studio's, open-source ones),
// the answer holds their records: the Hub carries that ask as the person (POST /turns/<turn>/ask) and shows the
// answer to them as it is; it never comes back here. Either way LG Home Agent gets the device changes the agent
// asked it for, with their results (services/agenthub/turns.py).
// Agents the person attached to the home by address (custom.ts, `attached: "home"` on the list) are not the Hub's:
// LG Home Agent asks them itself over A2A and their answer comes back to it, to tell the person.
// Both tools act only inside a person's chat turn; they call the Hub with LG Home Agent's own token, which never
// goes to another agent (a pass does).
import { randomUUID } from "node:crypto";
import type { ChatTool, ToolContext } from "./chat.ts";
import { CUSTOM_ID, type CustomAgents } from "./custom.ts";

export const CARDS_TOOL = "list_agent_cards";
export const ASK_TOOL = "ask_agent";
const AGENT = /^[a-z0-9][a-z0-9_-]{0,63}$/;

export type HubAccess = { hubUrl: string; token: string; custom?: CustomAgents; budgetMs?: number };

const BUDGET_MS = 90_000; // how long a cloud agent may take to answer (the Hub waits as long)
const REPLY_MAX = 1200; // characters of its answer LG Home Agent reads
const WORKING = new Set(["TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"]);
const ASKING = new Set(["TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED"]);
const HOME_NOTE = "이 에이전트의 결론이에요. 다른 답과 합쳐 사람에게 한 번에 알려 주세요.";

async function hub(o: HubAccess, method: "GET" | "POST", path: string, body?: unknown): Promise<unknown> {
  const res = await fetch(`${o.hubUrl.replace(/\/+$/, "")}${path}`, {
    method,
    headers: { authorization: `Bearer ${o.token}`, ...(body ? { "content-type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(120_000), // an agent's answer may take a while (the Hub waits up to 90 s)
  }).catch(() => null);
  if (!res) return { error: "the Hub could not be reached" };
  const data = (await res.json().catch(() => null)) as any;
  if (!res.ok) {
    const detail = data?.detail;
    return { error: typeof detail?.message === "string" ? detail.message : `the Hub answered ${res.status}` };
  }
  return data;
}

const noTurn = { error: "this tool works only while answering a person's message in the phone chat" };

/** data:image/<kind>;base64,<bytes> -> A2A v1.0 file parts, as the Hub sends them (chat.py photo_parts). */
export function photoParts(images: string[]): { raw: string; mediaType: string; filename: string }[] {
  return images.map((url, i) => {
    const comma = url.indexOf(",");
    const kind = url.slice(5, comma).replace(/;base64$/, "");
    return { raw: url.slice(comma + 1), mediaType: kind, filename: `photo-${i + 1}.${kind.split("/").pop()?.replace("jpeg", "jpg")}` };
  });
}

const texts = (parts: any): string[] =>
  (Array.isArray(parts) ? parts : []).filter((p) => typeof p?.text === "string" && p.text.trim()).map((p) => p.text);

/** The `key` lists (`trace`, `home`) of the DataParts in a Message or Task. */
function lists(answer: any, key: string): unknown[] {
  const parts = [...(answer?.parts ?? []), ...(answer?.status?.message?.parts ?? []), ...(answer?.artifacts ?? []).flatMap((a: any) => a?.parts ?? [])];
  return parts.flatMap((p: any) => (Array.isArray(p?.data?.[key]) ? p.data[key] : []));
}

/** The words of an answer: a Message's TextParts, or a Task's artifacts (its status message when it asks for more). */
export function replyOf(answer: any): string {
  if (!answer?.status) return texts(answer?.parts).join("\n");
  const asked = texts(answer.status.message?.parts);
  const made: string[] = (answer.artifacts ?? []).flatMap((a: any) => texts(a?.parts));
  return (ASKING.has(answer.status.state) ? (asked.length ? asked : made) : made.length ? made : asked).join("\n");
}

type Pass = { agent_id: string; agent_name?: string; direct: boolean; url?: string; token?: string; reason?: string };

/** LG Home Agent's own A2A SendMessage to a cloud agent, with the Hub's pass; GetTask while it works. */
async function sendDirect(pass: Pass, text: string, images: string[], budgetMs: number) {
  const deadline = Date.now() + budgetMs;
  const call = async (method: string, params: unknown) => {
    const left = Math.max(1000, deadline - Date.now());
    const res = await fetch(pass.url!, {
      method: "POST",
      redirect: "manual",
      signal: AbortSignal.timeout(left),
      headers: { "content-type": "application/json", "A2A-Version": "1.0", authorization: `Bearer ${pass.token}` },
      body: JSON.stringify({ jsonrpc: "2.0", id: randomUUID(), method, params }),
    });
    if (!res.ok) throw new Error(`the agent answered ${res.status}`);
    const body: any = await res.json();
    if (body?.error || !body?.result) throw new Error("the agent answered an A2A error");
    return body.result;
  };
  const message = {
    messageId: randomUUID(),
    role: "ROLE_USER",
    parts: [{ text }, ...photoParts(images)],
    metadata: { audience: "home" }, // the answer is LG Home Agent's: conclusions, no record value
  };
  const result = await call("SendMessage", { message });
  let answer = result.task ?? result.message;
  for (let wait = 500; answer?.status && WORKING.has(answer.status.state); wait = Math.min(wait * 2, 5000)) {
    if (Date.now() + wait > deadline || !answer.id) throw new Error("the agent is still working after 90 seconds");
    await new Promise((r) => setTimeout(r, wait));
    answer = await call("GetTask", { id: answer.id });
  }
  if (!answer) throw new Error("the agent answered neither a task nor a message");
  return { state: answer.status?.state as string | undefined, reply: replyOf(answer), trace: lists(answer, "trace"), home: lists(answer, "home") };
}

/** Ask a cloud agent directly (the Hub gave a pass): its answer, and what came of it told to the Hub. */
async function askDirect(o: HubAccess, turn: string, pass: Pass, request: string, images: string[]) {
  const named = { agent_id: pass.agent_id, agent_name: pass.agent_name };
  const answered = (body: object) => hub(o, "POST", `/turns/${encodeURIComponent(turn)}/answered`, { agent_id: pass.agent_id, ...body });
  try {
    const got = await sendDirect(pass, request, images, o.budgetMs ?? BUDGET_MS);
    const told: any = await answered({ answered: true, trace: got.trace.slice(0, 32), home: got.home.slice(0, 32) });
    return { ...named, answered: true, sent: "LG Home Agent → A2A SendMessage", home: Array.isArray(told?.home) ? told.home : [], reply: got.reply.slice(0, REPLY_MAX), note: HOME_NOTE };
  } catch (err) {
    await answered({ answered: false });
    return { ...named, answered: false, reason: `${pass.agent_name ?? pass.agent_id}이(가) 답하지 못했어요 (${(err as Error).message})` };
  }
}

export function checkAskArgs(args: unknown): string[] {
  const a = (args ?? {}) as Record<string, unknown>;
  const problems: string[] = [];
  if (typeof a.agent !== "string" || !AGENT.test(a.agent)) problems.push("/agent must be an agent id from list_agent_cards");
  if (typeof a.request !== "string" || !a.request.trim() || a.request.length > 2000) problems.push("/request must be 1 to 2000 characters");
  if (a.for_person !== undefined && typeof a.for_person !== "boolean") problems.push("/for_person must be true or false");
  return problems;
}

export function orchestrationTools(o: HubAccess): ChatTool[] {
  return [
    {
      name: CARDS_TOOL,
      description:
        "Read the A2A Agent Cards of the agents this person may use: each agent's id, name, description and skills " +
        "(name, description, example requests), and the agents attached to the home (attached: home). Call it before " +
        "ask_agent to find the agent whose skills fit.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      run: async (_args: unknown, ctx?: ToolContext) => {
        if (!ctx?.turn) return noTurn;
        const cards: any = await hub(o, "GET", `/turns/${encodeURIComponent(ctx.turn)}/cards`);
        const home = (o.custom?.list() ?? []).map((a) => ({ id: a.id, name: a.name, description: a.description, skills: a.skills, attached: "home" }));
        if (!home.length) return cards;
        return { ...(cards?.error ? { hub_error: cards.error } : cards), agents: [...(Array.isArray(cards?.agents) ? cards.agents : []), ...home] };
      },
    },
    {
      name: ASK_TOOL,
      description:
        "Ask one agent over A2A on the person's behalf. `request` is what the person needs, in their own words (add what " +
        "the agent should also do, e.g. ask you for the bedroom devices it recommends). A cloud agent gets your A2A " +
        "message directly and answers you (`reply`: its conclusions, no record value) with the device changes it asked " +
        "you for: combine the answers into your one reply. Set `for_person` only when the person asks to see their own records in detail (e.g. 내 혈당 기록 보여줘): " +
        "that answer is shown to them as it is and you get only whether it answered. An agent attached to the home " +
        "(attached: home) answers you too.",
      parameters: {
        type: "object",
        properties: {
          agent: { type: "string", description: "the agent's id from list_agent_cards" },
          request: { type: "string" },
          for_person: { type: "boolean", description: "true only when the person asks to see their own records" },
        },
        required: ["agent", "request"],
        additionalProperties: false,
      },
      run: async (args: { agent: string; request: string; for_person?: boolean }, ctx?: ToolContext) => {
        if (!ctx?.turn) return noTurn;
        const attached = CUSTOM_ID.test(args.agent) ? o.custom?.get(args.agent) : undefined;
        if (attached) {
          const out = await o.custom!.ask(attached.id, args.request.trim());
          return {
            agent_id: attached.id,
            agent_name: attached.name,
            attached: "home",
            ...out,
            note: "This agent is attached to the home, not the Hub: its answer came back to you. Tell the person what it said, as its answer.",
          };
        }
        const turn = encodeURIComponent(ctx.turn);
        if (args.for_person !== true) {
          // (an error, e.g. a Hub without passes: the Hub carries the ask as before)
          const pass = (await hub(o, "POST", `/turns/${turn}/pass`, { agent_id: args.agent })) as Pass & { error?: string };
          if (!pass.error && pass.direct && pass.url && pass.token) return askDirect(o, ctx.turn, pass, args.request.trim(), ctx.images ?? []);
          if (!pass.error && pass.reason) return { agent_id: pass.agent_id, agent_name: pass.agent_name, answered: false, reason: pass.reason };
        }
        return hub(o, "POST", `/turns/${turn}/ask`, {
          agent_id: args.agent,
          request: args.request.trim(),
          for_person: args.for_person === true,
        });
      },
    },
  ];
}
