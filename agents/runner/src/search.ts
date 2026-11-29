// Naver Search tools of a Studio agent, through the Hub (POST <hub>/search/naver, Bearer = the agent's own Hub
// token): the platform's Naver Search key stays in the Hub (services/agenthub/search.py), the agent gets results.
//   shopping_search  Naver Shopping: products, lowest price in won, mall, brand, category, link (shopping.search)
//   web_search       the Korean web, news or blogs: title, link, snippet, date (web.search)
// Only the tools its agent.json lists (Studio writes them from its data sources; harness.check_agent locks them).
// Queries and results go back to the model in that chat or check and nowhere else: no log, no Collector event.
import type { ChatTool } from "./chat.ts";

export const SHOPPING_TOOL = "shopping_search";
export const WEB_SEARCH_TOOL = "web_search";
const SHOP_SORTS = ["sim", "asc", "date", "dsc"];
const WEB_KINDS = ["web", "news", "blog"];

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

const text = (v: unknown, max: number) => typeof v === "string" && v.trim().length > 0 && v.length <= max;

export function checkShoppingArgs(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return ["/ must be an object with query"];
  const a = args as Record<string, unknown>;
  const problems: string[] = [];
  if (!text(a.query, 100)) problems.push("/query must be 1 to 100 characters");
  if (a.sort !== undefined && !SHOP_SORTS.includes(a.sort as string)) problems.push(`/sort must be one of ${SHOP_SORTS.join(", ")}`);
  if (a.display !== undefined && !(Number.isInteger(a.display) && (a.display as number) >= 1 && (a.display as number) <= 20)) problems.push("/display must be 1 to 20");
  if (a.mall !== undefined && !text(a.mall, 30)) problems.push("/mall must be 1 to 30 characters");
  return problems;
}

export function checkWebArgs(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return ["/ must be an object with query"];
  const a = args as Record<string, unknown>;
  const problems: string[] = [];
  if (!text(a.query, 100)) problems.push("/query must be 1 to 100 characters");
  if (a.kind !== undefined && !WEB_KINDS.includes(a.kind as string)) problems.push(`/kind must be one of ${WEB_KINDS.join(", ")}`);
  if (a.sort !== undefined && !["sim", "date"].includes(a.sort as string)) problems.push("/sort must be sim or date");
  if (a.display !== undefined && !(Number.isInteger(a.display) && (a.display as number) >= 1 && (a.display as number) <= 10)) problems.push("/display must be 1 to 10");
  return problems;
}

export function shoppingTool(o: HubAccess): ChatTool {
  return {
    name: SHOPPING_TOOL,
    description:
      "Search Naver Shopping (Korean price comparison across many malls) by keyword. Returns items with title, price " +
      "(the lowest price in won), mall, brand, category and link. sort: sim (relevance), asc (cheapest first), date " +
      "(newest), dsc (most expensive). mall keeps only items whose mall name contains it, e.g. 쿠팡.",
    parameters: {
      type: "object",
      properties: {
        query: { type: "string", description: "Korean product keywords, e.g. 계란 30구" },
        sort: { type: "string", enum: SHOP_SORTS },
        display: { type: "integer", minimum: 1, maximum: 20, description: "how many items (default 10)" },
        mall: { type: "string", description: "only this mall, e.g. 쿠팡" },
      },
      required: ["query"],
      additionalProperties: false,
    },
    run: (args: { query: string; sort?: string; display?: number; mall?: string }) =>
      hubPost(o, "/search/naver", { kind: "shop", query: args.query.trim(), sort: args.sort, display: args.display, mall: args.mall?.trim() }),
  };
}

export function webSearchTool(o: HubAccess): ChatTool {
  return {
    name: WEB_SEARCH_TOOL,
    description:
      "Search the Korean web with Naver Search. kind: web (documents, the default), news or blog. Returns title, link, " +
      "a short snippet and, for news and blogs, the date. sort: sim (relevance) or date (newest; news and blogs).",
    parameters: {
      type: "object",
      properties: {
        query: { type: "string" },
        kind: { type: "string", enum: WEB_KINDS },
        sort: { type: "string", enum: ["sim", "date"] },
        display: { type: "integer", minimum: 1, maximum: 10, description: "how many results (default 5)" },
      },
      required: ["query"],
      additionalProperties: false,
    },
    run: (args: { query: string; kind?: string; sort?: string; display?: number }) =>
      hubPost(o, "/search/naver", { kind: args.kind ?? "web", query: args.query.trim(), sort: args.sort, display: args.display ?? 5 }),
  };
}
