// web_page: a Studio agent reads one public web page (web.read). The runtime runs inside the cloud next to the
// Hub and other services, so a page address is checked like an untrusted request:
//   - http or https on the default ports only, no user:password@, at most MAX_REDIRECTS redirects (each checked);
//   - every address the name resolves to must be public: loopback, private, link-local (cloud metadata),
//     carrier-grade NAT, multicast and reserved ranges are refused, and the connection uses the address that
//     was checked (no second DNS answer);
//   - at most MAX_BYTES are read within TIMEOUT_MS; only text, HTML and JSON pages; the text is cut to MAX_TEXT.
// What a page says goes back to the model in that chat or check only: no log of addresses or contents.
import { lookup as dnsLookup } from "node:dns";
import type { LookupAddress } from "node:dns";
import http from "node:http";
import https from "node:https";
import { BlockList, isIP } from "node:net";
import type { ChatTool } from "./chat.ts";

export const WEB_PAGE_TOOL = "web_page";
const MAX_REDIRECTS = 3;
const MAX_BYTES = 1_500_000;
const MAX_TEXT = 4000;
const TIMEOUT_MS = 10_000;
const PORTS = new Set(["", "80", "443"]);

const BLOCKED = new BlockList();
for (const [net, prefix] of [
  ["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16], ["172.16.0.0", 12],
  ["192.0.0.0", 24], ["192.0.2.0", 24], ["192.168.0.0", 16], ["198.18.0.0", 15], ["198.51.100.0", 24],
  ["203.0.113.0", 24], ["224.0.0.0", 4], ["240.0.0.0", 4],
] as const) BLOCKED.addSubnet(net, prefix, "ipv4");
for (const [net, prefix] of [
  ["::", 128], ["::1", 128], ["64:ff9b::", 96], ["100::", 64], ["2001:db8::", 32], ["fc00::", 7], ["fe80::", 10], ["ff00::", 8],
] as const) BLOCKED.addSubnet(net, prefix, "ipv6");

/** Whether `address` is one a page may not be fetched from (also IPv4 written as IPv6). */
export function isBlocked(address: string): boolean {
  const family = isIP(address);
  if (family === 4) return BLOCKED.check(address, "ipv4");
  if (family !== 6) return true;
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/i.exec(address);
  if (mapped) return BLOCKED.check(mapped[1], "ipv4");
  return BLOCKED.check(address, "ipv6");
}

/** What is wrong with an address before any connection (empty: fine to try). */
export function checkUrl(raw: unknown, ports: Set<string> = PORTS): string[] {
  if (typeof raw !== "string" || raw.length > 2000) return ["/url must be an http(s) address"];
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return ["/url must be an http(s) address"];
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return ["/url must start with http:// or https://"];
  if (url.username || url.password) return ["/url must not carry a user name or password"];
  if (!ports.has(url.port)) return ["/url must use the default port"];
  const host = url.hostname.replace(/^\[|\]$/g, "");
  if (isIP(host) && isBlocked(host)) return ["/url must be a public address"];
  if (host === "localhost" || host.endsWith(".localhost") || host.endsWith(".internal") || host.endsWith(".local"))
    return ["/url must be a public address"];
  return [];
}

export function checkPageArgs(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return ["/ must be an object with url"];
  return checkUrl((args as Record<string, unknown>).url);
}

type Resolve = (hostname: string, cb: (err: Error | null, addresses: LookupAddress[]) => void) => void;
type Lookup = (hostname: string, options: any, callback: (...args: any[]) => void) => void;

/** A lookup for http.request that answers only with public addresses (every one must be public), so the
 * connection goes to the address that was checked. */
export function guarded(resolve: Resolve = (h, cb) => dnsLookup(h, { all: true, verbatim: true }, cb as any)): Lookup {
  return (hostname, options, callback) =>
    resolve(hostname, (err, addresses) => {
      if (err) return callback(err);
      if (!addresses?.length || addresses.some((a) => isBlocked(a.address))) {
        return callback(Object.assign(new Error("not a public address"), { code: "EBLOCKED" }));
      }
      if (options?.all) return callback(null, addresses);
      return callback(null, addresses[0].address, addresses[0].family);
    });
}

/** Tests: another lookup and other ports (a local server); never set in production. */
export type PageOptions = { lookup?: Lookup; ports?: Set<string> };

type Fetched = { status: number; type: string; body: Buffer; location?: string };

function fetchOnce(url: URL, lookup: Lookup): Promise<Fetched> {
  return new Promise((resolve, reject) => {
    const lib = url.protocol === "https:" ? https : http;
    const req = lib.request(
      url,
      {
        method: "GET",
        lookup: lookup as any,
        timeout: TIMEOUT_MS,
        headers: {
          "user-agent": "Mozilla/5.0 (compatible; SWEAgentStudio/1.0; reads one page for its person)",
          accept: "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.1",
          "accept-language": "ko,en;q=0.8",
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        let size = 0;
        res.on("data", (c: Buffer) => {
          size += c.length;
          if (size > MAX_BYTES) {
            res.destroy();
            return;
          }
          chunks.push(c);
        });
        const done = () =>
          resolve({ status: res.statusCode ?? 0, type: String(res.headers["content-type"] ?? ""), body: Buffer.concat(chunks), location: res.headers.location });
        res.on("end", done);
        res.on("close", done);
        res.on("error", reject);
      },
    );
    req.on("timeout", () => req.destroy(new Error("timed out")));
    req.on("error", reject);
    req.end();
  });
}

const ENTITIES: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", "#39": "'" };

function decodeEntities(text: string): string {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+\d*);/gi, (m, name: string) => {
    if (name[0] === "#") {
      const code = name[1].toLowerCase() === "x" ? Number.parseInt(name.slice(2), 16) : Number.parseInt(name.slice(1), 10);
      return Number.isFinite(code) && code > 0 && code < 0x110000 ? String.fromCodePoint(code) : m;
    }
    return ENTITIES[name.toLowerCase()] ?? m;
  });
}

/** A page's bytes as text, in its charset (headers, then <meta>; Korean sites still use EUC-KR). */
export function decode(body: Buffer, type: string): string {
  const head = body.subarray(0, 4096).toString("latin1");
  const charset = (/charset=["']?([\w-]+)/i.exec(type)?.[1] ?? /<meta[^>]+charset=["']?([\w-]+)/i.exec(head)?.[1] ?? "utf-8").toLowerCase();
  try {
    return new TextDecoder(charset).decode(body);
  } catch {
    return new TextDecoder("utf-8").decode(body);
  }
}

/** The readable text of an HTML page: its title, and its body without scripts, styles and markup. */
export function pageText(html: string): { title: string; text: string } {
  const title = decodeEntities(/<title[^>]*>([\s\S]*?)<\/title>/i.exec(html)?.[1] ?? "").replace(/\s+/g, " ").trim();
  const body = html
    .replace(/<!--[\s\S]*?-->/g, " ")
    .replace(/<(script|style|noscript|svg|template|iframe|head|title)\b[\s\S]*?<\/\1\s*>/gi, " ")
    .replace(/<(br|p|div|li|tr|h[1-6]|section|article|header|footer|ul|ol|table)\b[^>]*>/gi, "\n")
    .replace(/<[^>]+>/g, " ");
  const text = decodeEntities(body)
    .split("\n")
    .map((line) => line.replace(/[ \t\f\v\r]+/g, " ").trim())
    .filter(Boolean)
    .join("\n");
  return { title: title.slice(0, 200), text };
}

/** Read one public page: {url, title, text} or {error} for the model. Never throws. */
export async function readPage(raw: string, o: PageOptions = {}): Promise<Record<string, unknown>> {
  const lookup = o.lookup ?? guarded();
  if (checkUrl(raw, o.ports).length) return { error: "이 주소는 읽을 수 없어요 (공개된 http/https 페이지만 읽어요)" };
  let url = new URL(raw);
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    const problems = checkUrl(url.href, o.ports);
    if (problems.length) return { error: "이 주소는 읽을 수 없어요 (공개된 http/https 페이지만 읽어요)" };
    let got: Fetched;
    try {
      got = await fetchOnce(url, lookup);
    } catch (err) {
      const blocked = (err as { code?: string })?.code === "EBLOCKED";
      return { error: blocked ? "이 주소는 읽을 수 없어요 (공개된 http/https 페이지만 읽어요)" : "페이지에 연결하지 못했어요" };
    }
    if (got.status >= 300 && got.status < 400 && got.location) {
      url = new URL(got.location, url);
      continue;
    }
    if (got.status === 401 || got.status === 403) return { error: "이 페이지는 자동 방문을 막아 두었거나 로그인이 필요해요" };
    if (got.status >= 400) return { error: `페이지가 ${got.status} 오류로 답했어요` };
    const type = got.type.toLowerCase();
    if (type && !/text\/|application\/(xhtml\+xml|json|xml)/.test(type)) return { error: "글로 된 페이지가 아니에요" };
    const raw = decode(got.body, type);
    const { title, text } = type.includes("html") || /<html|<body/i.test(raw.slice(0, 2000)) ? pageText(raw) : { title: "", text: raw };
    const cut = text.length > MAX_TEXT;
    return { url: url.href, title, text: cut ? `${text.slice(0, MAX_TEXT)} ...[truncated]` : text };
  }
  return { error: "페이지가 너무 많이 다른 곳으로 넘겨서 멈췄어요" };
}

export function webPageTool(o: PageOptions = {}): ChatTool {
  return {
    name: WEB_PAGE_TOOL,
    description:
      "Read one public web page by its http(s) address: its title and text (cut to about 4000 characters). Pages " +
      "behind a login, pages that block automated visits and private addresses cannot be read.",
    parameters: {
      type: "object",
      properties: { url: { type: "string", description: "the page's full address, https://..." } },
      required: ["url"],
      additionalProperties: false,
    },
    maxOutput: 14 * 1024, // 4000 characters of Korean are about 12 KB
    run: (args: { url: string }) => readPage(args.url, o),
  };
}
