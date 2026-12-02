// Custom agents attached to the home (the smart home app's 커스텀 에이전트 등록: a desktop agent, one's
// own A2A agent). The person gives an address and the home itself reads the A2A Agent Card there: the
// Hub only passes the person's request on (POST /home/custom-agents) and keeps nothing. LG Home Agent
// then sees them beside the Hub's agents and asks them over A2A itself (orchestrate.ts); their answers
// come back to it. The home reads the address from where it runs, so the agent must be on a network
// the home reaches (the home network, when the home runs at home). It never reads link-local
// addresses (where the cloud keeps its metadata), and of a card it keeps only the fields below.
import { randomUUID } from "node:crypto";
import { lookup } from "node:dns/promises";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { isIP } from "node:net";
import { dirname } from "node:path";

import { HttpError } from "./net.ts";

export type CustomSkill = { name: string; description: string; examples: string[] };
export type CustomAgent = {
  id: string;
  name: string;
  description: string;
  skills: CustomSkill[];
  card_url: string;
  a2a_url: string;
  attached_at: string;
};
type Resolve = (host: string) => Promise<{ address: string }[]>;

export const CUSTOM_ID = /^custom-[a-z0-9-]{1,48}$/;
const CARD_PATH = "/.well-known/agent-card.json";
const CARD_MAX = 64 * 1024; // bytes of a card
const REPLY_MAX = 4000; // characters of an answer LG Home Agent passes on
const FETCH_MS = 5000;
const ASK_MS = 60_000;
const KEEP = 20; // custom agents one home keeps

/** The card's address: the one given, or the well-known path under a base address. */
export function cardLocation(raw: string): string {
  const url = raw.trim().replace(/\/+$/, "");
  if (!/^https?:\/\/[^\s]+$/i.test(url)) throw new HttpError(422, "the address must start with http:// or https://");
  return url.endsWith(CARD_PATH) ? url : url + CARD_PATH;
}

/** Addresses the home never reads: unspecified, link-local (169.254/16, fe80::/10: the cloud's
 * metadata and credentials live there), multicast, and AWS's IPv6 metadata. */
export function forbiddenIp(ip: string): boolean {
  const v = ip.toLowerCase();
  if (isIP(v) === 4) {
    const [a, b] = v.split(".").map(Number);
    return a === 0 || (a === 169 && b === 254) || a >= 224;
  }
  if (v.startsWith("::ffff:")) return forbiddenIp(v.slice(7));
  return v === "::" || /^fe[89ab]/.test(v) || v.startsWith("ff") || v.startsWith("fd00:ec2:");
}

async function checkAddress(url: string, resolve: Resolve): Promise<void> {
  const host = new URL(url).hostname.replace(/^\[|\]$/g, "");
  let ips: string[];
  try {
    ips = isIP(host) ? [host] : (await resolve(host)).map((a) => a.address);
  } catch {
    throw new HttpError(422, "the home cannot find this address");
  }
  if (!ips.length || ips.some(forbiddenIp)) throw new HttpError(422, "the home does not read this address");
}

/** The parts of an A2A 1.0 card the home keeps: name, description, skills and its JSON-RPC address. */
export function readCard(card: any): Omit<CustomAgent, "id" | "card_url" | "attached_at"> {
  if (!card || typeof card !== "object" || Array.isArray(card)) throw new HttpError(422, "the card is not a JSON object");
  const name = typeof card.name === "string" ? card.name.trim().slice(0, 80) : "";
  if (!name) throw new HttpError(422, "the card has no name");
  const interfaces: any[] = Array.isArray(card.supportedInterfaces) ? card.supportedInterfaces : [];
  const rpc = interfaces.find(
    (i) => i?.protocolBinding === "JSONRPC" && /^1\./.test(String(i?.protocolVersion ?? "")) && typeof i?.url === "string" && /^https?:\/\//i.test(i.url),
  );
  if (!rpc) throw new HttpError(422, "the card has no A2A 1.0 JSON-RPC interface");
  const text = (v: unknown, max: number) => (typeof v === "string" ? v.trim().slice(0, max) : "");
  const skills = (Array.isArray(card.skills) ? card.skills : [])
    .filter((s: any) => s && typeof s.name === "string" && s.name.trim())
    .slice(0, 12)
    .map((s: any) => ({
      name: text(s.name, 80),
      description: text(s.description, 300),
      examples: (Array.isArray(s.examples) ? s.examples : []).filter((e: unknown) => typeof e === "string").slice(0, 4).map((e: string) => e.slice(0, 80)),
    }));
  return { name, description: text(card.description, 300), skills, a2a_url: rpc.url };
}

async function readLimited(res: Response, max: number): Promise<string> {
  const reader = res.body?.getReader();
  if (!reader) return "";
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel();
      throw new HttpError(422, "the card is too large");
    }
    chunks.push(value);
  }
  return Buffer.concat(chunks).toString("utf8");
}

/** The answer's text: the task's status message (or, when it completed, its artifacts), or a message. */
function answerText(result: any): string {
  const texts = (parts: unknown) =>
    (Array.isArray(parts) ? parts : []).filter((p: any) => typeof p?.text === "string").map((p: any) => p.text as string);
  const task = result?.task ?? (result?.status ? result : null);
  if (task) {
    const said = texts(task.status?.message?.parts);
    const made = (Array.isArray(task.artifacts) ? task.artifacts : []).flatMap((a: any) => texts(a?.parts));
    return (made.length ? made : said).join("\n").trim();
  }
  return texts((result?.message ?? result)?.parts).join("\n").trim();
}

const slug = (name: string) =>
  name.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "agent";

export class CustomAgents {
  private agents = new Map<string, CustomAgent>();
  private file: string | null;
  private fetch: typeof fetch;
  private resolve: Resolve;
  private now: () => Date;

  constructor(file: string | null, deps: { fetch?: typeof fetch; resolve?: Resolve; now?: () => Date } = {}) {
    this.file = file;
    this.fetch = deps.fetch ?? fetch;
    this.resolve = deps.resolve ?? ((host) => lookup(host, { all: true }));
    this.now = deps.now ?? (() => new Date());
    if (file && existsSync(file)) {
      try {
        for (const a of JSON.parse(readFileSync(file, "utf8")) as CustomAgent[]) if (CUSTOM_ID.test(a?.id)) this.agents.set(a.id, a);
      } catch {
        // a broken file: the home starts with none attached
      }
    }
  }

  list(): CustomAgent[] {
    return [...this.agents.values()].sort((a, b) => a.attached_at.localeCompare(b.attached_at));
  }

  get(id: string): CustomAgent | undefined {
    return this.agents.get(id);
  }

  /** Read the card at `raw` and attach the agent (the same card address again: its card is read anew). */
  async attach(raw: string): Promise<CustomAgent> {
    const location = cardLocation(raw);
    await checkAddress(location, this.resolve);
    let res: Response;
    try {
      res = await this.fetch(location, { redirect: "manual", signal: AbortSignal.timeout(FETCH_MS), headers: { accept: "application/json" } });
    } catch {
      throw new HttpError(422, "the home cannot reach this address");
    }
    if (res.status !== 200) throw new HttpError(422, `the address answered ${res.status}`);
    let card: unknown;
    try {
      card = JSON.parse(await readLimited(res, CARD_MAX));
    } catch (err) {
      if (err instanceof HttpError) throw err;
      throw new HttpError(422, "the card is not JSON");
    }
    const info = readCard(card);
    await checkAddress(info.a2a_url, this.resolve);
    const before = this.list().find((a) => a.card_url === location);
    if (!before && this.agents.size >= KEEP) throw new HttpError(409, `the home keeps at most ${KEEP} custom agents`);
    let id = before?.id ?? `custom-${slug(info.name)}`;
    for (let n = 2; !before && this.agents.has(id); n++) id = `custom-${slug(info.name).slice(0, 36)}-${n}`;
    const agent: CustomAgent = { id, ...info, card_url: location, attached_at: before?.attached_at ?? this.now().toISOString() };
    this.agents.set(id, agent);
    this.save();
    return agent;
  }

  detach(id: string): boolean {
    const had = this.agents.delete(id);
    if (had) this.save();
    return had;
  }

  /** LG Home Agent asks the agent over A2A (SendMessage, one TextPart); the answer comes back to it. */
  async ask(id: string, text: string): Promise<{ answered: boolean; reply?: string; reason?: string }> {
    const agent = this.agents.get(id);
    if (!agent) return { answered: false, reason: "this agent is not attached to the home" };
    try {
      await checkAddress(agent.a2a_url, this.resolve);
      const res = await this.fetch(agent.a2a_url, {
        method: "POST",
        redirect: "manual",
        signal: AbortSignal.timeout(ASK_MS),
        headers: { "content-type": "application/json", "A2A-Version": "1.0" },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: randomUUID(),
          method: "SendMessage",
          params: { message: { messageId: randomUUID(), role: "ROLE_USER", parts: [{ text }] } },
        }),
      });
      if (!res.ok) return { answered: false, reason: `the agent answered ${res.status}` };
      const body: any = JSON.parse(await readLimited(res, 256 * 1024));
      if (body?.error) return { answered: false, reason: "the agent refused the request" };
      const reply = answerText(body?.result).slice(0, REPLY_MAX);
      return reply ? { answered: true, reply } : { answered: false, reason: "the agent answered without words" };
    } catch {
      return { answered: false, reason: "the agent could not be reached" };
    }
  }

  private save(): void {
    if (!this.file) return;
    mkdirSync(dirname(this.file), { recursive: true });
    const tmp = `${this.file}.${process.pid}.tmp`;
    writeFileSync(tmp, JSON.stringify(this.list(), null, 2));
    renameSync(tmp, this.file);
  }
}
