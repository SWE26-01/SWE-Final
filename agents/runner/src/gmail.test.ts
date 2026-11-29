// gmail_messages and gmail_read (gmail.ts) against a fake Hub and a fake Gmail API: what they ask Gmail, what the
// model gets back, the errors (fixed sentences), the size limits, and that no mail is ever printed.
import assert from "node:assert/strict";
import { after, before, beforeEach, describe, test } from "node:test";
import type { ChatTool } from "./chat.ts";
import { fakeService } from "./fixtures.ts";
import {
  DEFAULT_QUERY,
  GMAIL_OUTPUT_MAX,
  TEXT_MAX,
  bodyText,
  checkMessagesArgs,
  checkReadArgs,
  decodeEntities,
  gmailTools,
  htmlToText,
  seoulTime,
} from "./gmail.ts";
import { CALENDAR_SCOPE, GMAIL_SCOPE, NOT_CONNECTED, googleScopes } from "./google.ts";
import { googleTools } from "./light.ts";
import type { LightSpec } from "./profile.ts";

const AGENT = "hub-token-mailbot-0000000001";
const ACCESS = "ya29.gmail-short-lived";
const SUBJECT = "계약서 검토 요청";
const BODY = "안녕하세요,\r\n첨부한 계약서를 금요일까지 검토해 주세요.\r\n\r\n\r\n\r\n김민수 드림";
const SNIPPET = "첨부한 계약서를 &quot;금요일&quot;까지 검토해 주세요";
const b64 = (text: string) => Buffer.from(text, "utf8").toString("base64url");
const headers = (from: string, subject: string) => [
  { name: "From", value: from },
  { name: "To", value: "me@example.com, team@example.com" },
  { name: "Subject", value: subject },
  { name: "Date", value: "Sun, 29 Nov 2026 10:12:33 +0900" },
];

type Message = { id: string; labelIds: string[]; snippet: string; internalDate?: string; payload: any };
const MAIL: Record<string, Message> = {
  m1: {
    id: "m1",
    labelIds: ["INBOX", "UNREAD"],
    snippet: SNIPPET,
    internalDate: String(Date.parse("2026-11-29T01:12:33Z")),
    payload: {
      mimeType: "multipart/mixed",
      headers: headers("김민수 <minsu@example.com>", SUBJECT),
      parts: [
        {
          mimeType: "multipart/alternative",
          parts: [
            { mimeType: "text/plain", filename: "", body: { data: b64(BODY) } },
            { mimeType: "text/html", filename: "", body: { data: b64("<p>HTML 판</p>") } },
          ],
        },
        { mimeType: "text/plain", filename: "메모.txt", body: { attachmentId: "att-1" } },
      ],
    },
  },
  m2: {
    id: "m2",
    labelIds: ["INBOX"],
    snippet: "주간 보고",
    payload: {
      mimeType: "text/html",
      headers: headers("Weekly <weekly@example.com>", "주간 보고"),
      body: {
        data: b64(
          "<html><head><title>t</title><style>p{color:red}</style></head><body><p>주간&nbsp;보고 &amp; 계획</p>" +
            "<ul><li>하나</li><li>둘</li></ul><script>steal()</script><!-- hidden --></body></html>",
        ),
      },
    },
  },
  long: { id: "long", labelIds: ["INBOX"], snippet: "", payload: { mimeType: "text/plain", headers: headers("a@example.com", "긴 메일"), body: { data: b64("가".repeat(9000)) } } },
  ascii: { id: "ascii", labelIds: [], snippet: "", payload: { mimeType: "text/plain", headers: headers("b@example.com", "long"), body: { data: b64("a".repeat(9000)) } } },
};

let mode: "normal" | "flood" | "scope" | "disabled" | "busy" = "normal";
let hub: Awaited<ReturnType<typeof fakeService>>;
let gmail: Awaited<ReturnType<typeof fakeService>>;
let token: string | null = AGENT;
let messages: ChatTool;
let read: ChatTool;

const flood = (i: number): Message => ({
  id: `f${i}`,
  labelIds: ["INBOX", "UNREAD"],
  snippet: "긴 미리보기 ".repeat(60),
  payload: { headers: headers(`${"보낸사람".repeat(40)} <x@example.com>`, "아주 긴 제목 ".repeat(40)) },
});

before(async () => {
  hub = await fakeService(({ method, path, auth }) =>
    method === "GET" && path === "/connections/conn-mail/oauth/google/token" && auth === `Bearer ${AGENT}`
      ? { body: { access_token: ACCESS, expires_in: 3599 } }
      : { status: 409, body: { detail: { reason_code: "GOOGLE_NOT_CONNECTED" } } },
  );
  gmail = await fakeService(({ method, path, auth }) => {
    if (method !== "GET" || auth !== `Bearer ${ACCESS}`) return { status: 401 };
    if (mode === "scope") return { status: 403, body: { error: { status: "PERMISSION_DENIED", details: [{ reason: "ACCESS_TOKEN_SCOPE_INSUFFICIENT" }] } } };
    if (mode === "disabled") return { status: 403, body: { error: { details: [{ reason: "SERVICE_DISABLED" }] } } };
    if (mode === "busy") return { status: 429 };
    const url = new URL(path, "http://gmail.test");
    const all = mode === "flood" ? Array.from({ length: 20 }, (_, i) => flood(i)) : [MAIL.m1, MAIL.m2];
    if (url.pathname === "/gmail/v1/users/me/messages") {
      const max = Number(url.searchParams.get("maxResults"));
      return { body: { messages: all.slice(0, max).map((m) => ({ id: m.id, threadId: `t-${m.id}` })), resultSizeEstimate: all.length } };
    }
    const one = url.pathname.match(/^\/gmail\/v1\/users\/me\/messages\/([^/]+)$/);
    const found = one && (all.find((m) => m.id === one[1]) ?? MAIL[one[1]]);
    if (!found) return { status: 404, body: { error: { code: 404, message: "Requested entity was not found." } } };
    if (url.searchParams.get("format") === "metadata") return { body: { ...found, payload: { headers: found.payload.headers } } };
    return { body: found };
  });
  [messages, read] = gmailTools({ hubUrl: hub.url, gmailUrl: `${gmail.url}/gmail/v1`, token: () => token, connectionId: async () => "conn-mail" });
});
after(async () => {
  await hub.close();
  await gmail.close();
});
beforeEach(() => {
  mode = "normal";
  token = AGENT;
  hub.calls.length = 0;
  gmail.calls.length = 0;
});

/** Run `fn` and return what it printed on the console. */
async function printed(fn: () => Promise<unknown>) {
  const out: string[] = [];
  const saved = { log: console.log, warn: console.warn, error: console.error, info: console.info };
  for (const k of Object.keys(saved) as (keyof typeof saved)[]) console[k] = (...a: unknown[]) => void out.push(a.map(String).join(" "));
  try {
    await fn();
  } finally {
    Object.assign(console, saved);
  }
  return out.join("\n");
}

const query = (i: number) => new URL(gmail.calls[i].path, "http://gmail.test");

describe("gmail_messages", () => {
  test("lists the newest inbox messages with a token borrowed from the Hub", async () => {
    const out: any = await messages.run({});
    assert.deepEqual(hub.calls.map((c) => [c.method, c.path, c.auth]), [["GET", "/connections/conn-mail/oauth/google/token", `Bearer ${AGENT}`]]);
    const list = query(0);
    assert.equal(list.pathname, "/gmail/v1/users/me/messages");
    assert.equal(list.searchParams.get("q"), DEFAULT_QUERY);
    assert.equal(list.searchParams.get("maxResults"), "10");
    const meta = query(1);
    assert.equal(meta.searchParams.get("format"), "metadata");
    assert.deepEqual(meta.searchParams.getAll("metadataHeaders"), ["From", "Subject", "Date"]);
    assert.ok(gmail.calls.every((c) => c.auth === `Bearer ${ACCESS}`));
    assert.deepEqual(out, {
      messages: [
        { id: "m1", from: "김민수 <minsu@example.com>", subject: SUBJECT, date: "2026-11-29T10:12:33+09:00", snippet: '첨부한 계약서를 "금요일"까지 검토해 주세요', unread: true },
        { id: "m2", from: "Weekly <weekly@example.com>", subject: "주간 보고", date: "2026-11-29T10:12:33+09:00", snippet: "주간 보고", unread: false },
      ],
    });
  });

  test("passes the model's Gmail search and how many", async () => {
    const out: any = await messages.run({ query: "is:unread newer_than:7d", max: 1 });
    assert.equal(query(0).searchParams.get("q"), "is:unread newer_than:7d");
    assert.equal(query(0).searchParams.get("maxResults"), "1");
    assert.deepEqual(out.messages.map((m: any) => m.id), ["m1"]);
  });

  test("never gives the model more than it may read: snippets shrink, then messages are left out", async () => {
    mode = "flood";
    const out: any = await messages.run({ max: 20 });
    assert.ok(Buffer.byteLength(JSON.stringify(out)) <= GMAIL_OUTPUT_MAX);
    assert.equal(out.messages.length + (out.omitted ?? 0), 20);
    assert.ok(out.messages.length > 0);
  });

  test("checks its arguments before asking anyone", async () => {
    for (const bad of [null, [], { max: 0 }, { max: 21 }, { max: 2.5 }, { max: "3" }, { query: 5 }, { query: "x".repeat(301) }])
      assert.ok(checkMessagesArgs(bad).length, JSON.stringify(bad));
    assert.deepEqual(checkMessagesArgs({}), []);
    assert.deepEqual(checkMessagesArgs({ query: "from:kim", max: 20 }), []);
    assert.deepEqual(await messages.run({ max: 99 }), { error: "invalid arguments", problems: ["/max must be an integer from 1 to 20"] });
    assert.equal(gmail.calls.length + hub.calls.length, 0);
  });
});

describe("gmail_read", () => {
  test("reads one message: text/plain first, attachments skipped, tidy text", async () => {
    const out: any = await read.run({ id: "m1" });
    assert.equal(query(0).pathname, "/gmail/v1/users/me/messages/m1");
    assert.equal(query(0).searchParams.get("format"), "full");
    assert.deepEqual(out, {
      from: "김민수 <minsu@example.com>",
      to: "me@example.com, team@example.com",
      subject: SUBJECT,
      date: "2026-11-29T10:12:33+09:00",
      text: "안녕하세요,\n첨부한 계약서를 금요일까지 검토해 주세요.\n\n김민수 드림",
    });
  });

  test("an HTML-only message becomes plain text without scripts, styles or tags", async () => {
    const out: any = await read.run({ id: "m2" });
    assert.equal(out.text, "주간 보고 & 계획\n\n- 하나\n- 둘");
    assert.equal(out.date, "2026-11-29T10:12:33+09:00"); // from the Date header when Gmail gives no internalDate
  });

  test("a long message is cut to about 4000 characters and always fits what the model may read", async () => {
    const ascii: any = await read.run({ id: "ascii" });
    assert.equal(ascii.text, `${"a".repeat(TEXT_MAX)} ...[truncated]`);
    const korean: any = await read.run({ id: "long" });
    assert.ok(korean.text.endsWith(" ...[truncated]") && korean.text.length <= TEXT_MAX + 15);
    assert.ok(Buffer.byteLength(JSON.stringify(korean)) <= GMAIL_OUTPUT_MAX);
  });

  test("refuses an id that is not one", async () => {
    for (const bad of [{}, { id: "" }, { id: "../../etc/passwd" }, { id: "a/b" }, { id: 7 }]) assert.ok(checkReadArgs(bad).length);
    assert.deepEqual(await read.run({ id: "../x" }), { error: "invalid arguments", problems: ["/id must be a message id from gmail_messages"] });
    assert.equal(gmail.calls.length, 0);
  });
});

describe("Gmail errors come back to the model as fixed sentences", () => {
  test("not connected, no Google login, no Gmail permission, API off, busy, unknown id, Gmail down", async () => {
    token = null;
    assert.deepEqual(await messages.run({}), { error: "this agent is not connected" });
    token = "hub-token-of-someone-else-0001";
    assert.deepEqual(await messages.run({}), { error: NOT_CONNECTED });
    token = AGENT;
    mode = "scope";
    assert.match(String(((await messages.run({})) as any).error), /^Gmail 읽기 권한이 없어요/);
    mode = "disabled";
    assert.match(String(((await read.run({ id: "m1" })) as any).error), /^Gmail API가 켜져 있지 않아요/);
    mode = "busy";
    assert.match(String(((await messages.run({})) as any).error), /^Gmail이 잠시 요청을 받지 않아요/);
    mode = "normal";
    assert.match(String(((await read.run({ id: "gone" })) as any).error), /^그 메일을 찾을 수 없어요/);
    const [down] = gmailTools({ hubUrl: hub.url, gmailUrl: "http://127.0.0.1:9/gmail/v1", token: () => AGENT, connectionId: async () => "conn-mail" });
    assert.deepEqual(await down.run({}), { error: "Gmail did not answer" });
  });

  test("nothing of the mail or the token is ever printed", async () => {
    const output = await printed(async () => {
      await messages.run({ query: "계약서" });
      await read.run({ id: "m1" });
      mode = "scope";
      await read.run({ id: "m1" });
    });
    for (const secret of [SUBJECT, "계약서", "minsu@example.com", "김민수", ACCESS, AGENT]) assert.ok(!output.includes(secret), `printed: ${secret}`);
  });
});

describe("which Google tools an assistant gets", () => {
  const google = (scopes?: string[]) => ({ name: "google", type: "oauth" as const, provider: "google", ...(scopes ? { scopes } : {}) });
  const spec = (over: Partial<LightSpec>): LightSpec => ({ id: "a", kind: "assistant", name: "a", description: "", ...over });
  const names = (s: LightSpec) => googleTools(s, { hubUrl: hub.url, token: () => AGENT, connectionId: async () => "c" }).map((t) => t.name);

  test("the scopes of its Google login decide, and agent.json's list can only narrow them", () => {
    assert.deepEqual(googleScopes([]), []);
    assert.deepEqual(googleScopes([google()]), [CALENDAR_SCOPE]); // a login from before scopes: the calendar
    assert.deepEqual(googleScopes([google([GMAIL_SCOPE, CALENDAR_SCOPE])]), [CALENDAR_SCOPE, GMAIL_SCOPE]);
    assert.deepEqual(names(spec({ settings: [google([GMAIL_SCOPE])] })), ["gmail_messages", "gmail_read"]);
    assert.deepEqual(names(spec({ settings: [google()] })), ["google_calendar_events"]);
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_SCOPE, GMAIL_SCOPE])], tools: ["gmail_read", "bash"] })), ["gmail_read"]);
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_SCOPE])], tools: ["gmail_messages", "gmail_read"] })), []); // no Gmail scope
    assert.deepEqual(names(spec({ settings: [] })), []);
    assert.deepEqual(names(spec({ kind: "routine", settings: [google([GMAIL_SCOPE])] })), []);
  });
});

describe("text helpers", () => {
  test("entities, HTML, MIME trees and Seoul time", () => {
    assert.equal(decodeEntities("&amp;lt; &#39;a&#x27; &nbsp;&bogus; &#0;"), "&lt; 'a'  &bogus; &#0;");
    assert.equal(htmlToText("<div>a<br>b</div><p>c</p>"), "a\nb\nc");
    assert.equal(bodyText({ mimeType: "text/plain", body: { data: b64("  한 줄  ") } }), "한 줄");
    assert.equal(bodyText({ mimeType: "multipart/mixed", parts: [{ mimeType: "image/png", filename: "a.png", body: { attachmentId: "x" } }] }), "");
    assert.equal(bodyText(null), "");
    assert.equal(seoulTime(0), "1970-01-01T09:00:00+09:00");
  });
});
