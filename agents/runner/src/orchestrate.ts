// LG Home Agent as the home's one door. Every message of the phone chat comes to it first (Hub POST
// /agents/root/chat, which opens a "turn" for that person's message). When the message needs what another agent
// knows, LG Home Agent itself
//   list_agent_cards  reads the A2A Agent Cards of the agents this person may use (Hub GET /turns/<turn>/cards),
//   ask_agent         asks the one that fits over A2A (Hub POST /turns/<turn>/ask: the Hub carries the call as that
//                     person, with their photos, and shows the agent's answer to them directly).
// The cloud agents (운동·식단·건강) answer LG Home Agent with conclusions and no record value (`reply`), and LG Home
// Agent combines them into one answer. When the person asks to see their own records (`for_person`), and for other
// agents, the answer holds their records: it goes to the person as it is and never comes back here. Either way LG
// Home Agent gets the device changes the agent asked it for, with their results (services/agenthub/turns.py).
// Agents the person attached to the home by address (custom.ts, `attached: "home"` on the list) are not the Hub's:
// LG Home Agent asks them itself over A2A and their answer comes back to it, to tell the person.
// Both tools act only inside a person's chat turn; they call the Hub with LG Home Agent's own token.
import type { ChatTool, ToolContext } from "./chat.ts";
import { CUSTOM_ID, type CustomAgents } from "./custom.ts";

export const CARDS_TOOL = "list_agent_cards";
export const ASK_TOOL = "ask_agent";
const AGENT = /^[a-z0-9][a-z0-9_-]{0,63}$/;

export type HubAccess = { hubUrl: string; token: string; custom?: CustomAgents };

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
        "the agent should also do, e.g. ask you for the bedroom devices it recommends). A cloud agent answers you (`reply`: " +
        "its conclusions, no record value) with the device changes it asked you for: combine the answers into your one " +
        "reply. Set `for_person` only when the person asks to see their own records in detail (e.g. 내 혈당 기록 보여줘): " +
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
        return hub(o, "POST", `/turns/${encodeURIComponent(ctx.turn)}/ask`, {
          agent_id: args.agent,
          request: args.request.trim(),
          for_person: args.for_person === true,
        });
      },
    },
  ];
}
