// RUNNER_MODE=cloud: Studio's light agents in AWS, path-based on the control port, deployed before they are
// connected, with per-install settings and the read-only Google Calendar tool. Hub, Google and the LLM are stubs.
import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { after, before, beforeEach, describe, test } from "node:test";
import { createChat } from "./chat.ts";
import { type Runner, createRunner } from "./control.ts";
import { TV, fakeService, freePort, homeAgents, quiet, tempDir } from "./fixtures.ts";
import { CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE, GMAIL_SCOPE, checkCalendarArgs } from "./google.ts";
import { checkDecls, checkValues, settingTags, settingsPrompt } from "./settings.ts";

const RT = "runtime-token-cloud-0123456789";
const COACH = "hub-token-coach-000000000001";
const WAKE = "hub-token-wake-0000000000001";
const DIET = "hub-token-diet-0000000000001"; // another connected agent
const MAILBOT = "hub-token-mailbot-0000000001";
const PLANNER = "hub-token-planner-0000000001";
const EVENT = "치과 정기검진";
const PUBLIC = "https://d111.cloudfront.example";
const SECRET = "SECRET-NOTION-KEY-42";
const TITLE = "치과 예약 (강남)";
const MAIL_SUBJECT = "계약서 검토 요청";
const MAIL_TEXT = "금요일까지 계약서를 검토해 주세요";

const coachSpec = {
  id: "coach", kind: "assistant", name: "운동 코치", description: "일정에 맞춰 운동을 추천해요", draft: "d9",
  settings: [
    { name: "city", type: "text", label: "사는 도시" },
    { name: "notion_key", type: "secret", label: "Notion 키" },
    { name: "google", type: "oauth", provider: "google", label: "Google 캘린더" },
  ],
};
const wakeSpec = {
  id: "wake", kind: "routine", name: "기상 루틴", description: "아침에 TV를 켜요",
  routine: { at: "07:30", via: "root", requests: [{ device: TV, command: "TURN_ON" }] },
};
// What Studio writes for "최근 메일을 확인하고 질의가 가능한 에이전트" answered with Gmail.
const mailSpec = {
  id: "mailbot", kind: "assistant", name: "메일 비서", description: "최근 메일을 읽고 답해요", draft: "d10",
  settings: [{ name: "google", type: "oauth", provider: "google", label: "Google 계정 (Gmail 읽기)", required: true, scopes: [GMAIL_SCOPE] }],
  tools: ["gmail_messages", "gmail_read"],
};
// What Studio writes for "구글캘린더 확인하고 일정 만드는 에이전트".
const planSpec = {
  id: "planner", kind: "assistant", name: "일정 비서", description: "일정을 보고 새 일정을 만들어요", draft: "d11",
  settings: [{ name: "google", type: "oauth", provider: "google", label: "Google 계정 (캘린더 일정 만들기)", required: true, scopes: [CALENDAR_EVENTS_SCOPE] }],
  tools: ["google_calendar_events", "google_calendar_create_event"],
};
const filesOf = (spec: object, guide = "# 코치\n짧게 답해요.") => ({ "agent.json": JSON.stringify(spec), "AGENTS.md": guide });

type Llm = (body: any) => { body?: unknown; status?: number };
let script: Llm[] = [];
const said = (content: string) => ({ body: { choices: [{ message: { role: "assistant", content } }] } });

let hub: Awaited<ReturnType<typeof fakeService>>;
let google: Awaited<ReturnType<typeof fakeService>>;
let llm: Awaited<ReturnType<typeof fakeService>>;
let homeAgent: Awaited<ReturnType<typeof fakeService>>;
let collector: Awaited<ReturnType<typeof fakeService>>;
let runner: Runner;
let control: string;
let agentsDir: string;
let home: string;
let rootPort: number;
const verified: Record<string, { agent_id: string; connection_id: string }> = {
  [COACH]: { agent_id: "coach", connection_id: "conn-coach" },
  [WAKE]: { agent_id: "wake", connection_id: "conn-wake" },
  [DIET]: { agent_id: "diet", connection_id: "conn-diet" },
  [MAILBOT]: { agent_id: "mailbot", connection_id: "conn-mail" },
  [PLANNER]: { agent_id: "planner", connection_id: "conn-plan" },
};

// Everything the runner and its agents log, to check that no value, title or message ever gets there.
const logged: string[] = [];
const keep = { info: (m: string) => void logged.push(m), warn: (m: string) => void logged.push(m) };
const runnerFor = () =>
  createRunner({
    mode: "cloud", agentsDir, home, env: { OPENCLAW_GATEWAY_TOKEN: "gw" }, runtimeToken: RT, hubUrl: hub.url, rootUrl: homeAgent.url,
    collectorUrl: collector.url, publicUrl: PUBLIC, calendarUrl: google.url, gmailUrl: `${google.url}/gmail/v1`, chat: createChat({ apiKey: "k", llmUrl: llm.url }),
    logger: keep, agentLogger: () => keep, retryMs: 20,
  });

before(async () => {
  hub = await fakeService(({ method, path, auth, body }) => {
    if (method === "POST" && path === "/tokens/verify") {
      if (auth !== `Bearer ${RT}`) return { status: 401 };
      const v = verified[body?.token];
      return { body: v ? { active: true, permissions: [], ...v } : { active: false } };
    }
    const token = path.match(/^\/connections\/([^/]+)\/oauth\/google\/token$/);
    if (method === "GET" && token) {
      const v = verified[auth.replace("Bearer ", "")];
      const google = v && v.connection_id === token[1] && ["coach", "mailbot", "planner"].includes(v.agent_id);
      return google ? { body: { access_token: "ya29.short-lived", expires_in: 3599 } } : { status: 404 };
    }
    return { status: 404 };
  });
  google = await fakeService(({ method, auth, path, body }) => {
    if (auth !== "Bearer ya29.short-lived") return { status: 401 };
    const gmail = new URL(path, "http://g").pathname;
    if (method === "POST" && gmail === "/calendars/primary/events")
      return { body: { id: "evt9", summary: body.summary, start: body.start, end: body.end, htmlLink: "https://calendar.google.com/event?eid=evt9" } };
    if (gmail === "/gmail/v1/users/me/messages") return { body: { messages: [{ id: "m1", threadId: "t1" }] } };
    if (gmail === "/gmail/v1/users/me/messages/m1")
      return { body: { id: "m1", labelIds: ["INBOX", "UNREAD"], snippet: MAIL_TEXT, internalDate: "1795914753000",
        payload: { mimeType: "text/plain", headers: [{ name: "From", value: "김민수 <minsu@example.com>" }, { name: "Subject", value: MAIL_SUBJECT }],
          body: { data: Buffer.from(MAIL_TEXT).toString("base64url") } } } };
    return { body: { items: [
      { summary: TITLE, start: { dateTime: "2026-11-30T10:00:00+09:00" }, end: { dateTime: "2026-11-30T11:00:00+09:00" },
        description: "private notes", attendees: [{ email: "a@example.com" }], location: "강남" },
      { summary: "휴가", start: { date: "2026-12-01" }, end: { date: "2026-12-02" } },
    ] } };
  });
  llm = await fakeService((call) => (script.shift() ?? (() => said("네")))(call.body));
  homeAgent = await fakeService(({ body }) => ({
    body: { jsonrpc: "2.0", id: body.id, result: { task: { status: { state: "TASK_STATE_COMPLETED" }, artifacts: [{ parts: [{ data: { accepted: true, reason_code: "OK", message: "done" } }] }] } } },
  }));
  collector = await fakeService();
  agentsDir = tempDir();
  home = tempDir();
  rootPort = await freePort();
  homeAgents(agentsDir, rootPort); // a home profile on disk that cloud mode must not load
  runner = runnerFor();
  await runner.recover();
  await runner.listen(0, "127.0.0.1");
  control = `http://127.0.0.1:${(runner.server.address() as AddressInfo).port}`;
});
after(async () => {
  await runner.close();
  for (const s of [hub, google, llm, homeAgent, collector]) await s.close();
});
beforeEach(() => {
  script = [];
});

async function ctl(method: string, path: string, body?: unknown, token: string | null = RT) {
  const res = await fetch(control + path, {
    method,
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: res.status, body: (await res.json()) as any };
}

/** A2A SendMessage with a TextPart to a light agent; returns state, reply text and DataPart. */
async function say(id: string, text: string, token: string | null, contextId?: string, method = "SendMessage") {
  const res = await fetch(`${control}/agents/${id}/a2a/v1`, {
    method: "POST",
    headers: { "content-type": "application/json", "A2A-Version": "1.0", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ jsonrpc: "2.0", id: 5, method, params: { message: { messageId: "m", role: "ROLE_USER", contextId, parts: [{ text }] } } }),
  });
  const body: any = await res.json();
  const task = body.result?.task;
  return {
    error: body.error,
    state: task?.status?.state,
    text: task?.status?.message?.parts?.[0]?.text,
    data: task?.status?.message?.parts?.[1]?.data,
    artifact: task?.artifacts?.[0]?.parts?.[0]?.text,
    contextId: task?.contextId,
  };
}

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

describe("cloud mode", () => {
  test("loads no home profile", async () => {
    assert.deepEqual((await ctl("GET", "/health", undefined, null)).body, { ok: true, agents: [], deployed: [] });
    await assert.rejects(fetch(`http://127.0.0.1:${rootPort}/plugins/a2a/.well-known/agent-card.json`));
    assert.equal((await ctl("POST", "/agents/root/start")).status, 404);
  });

  test("refuses room profiles: in the cloud a Studio agent owns no device", async () => {
    const r = await ctl("POST", "/deploy", { id: "lamp", files: { "openclaw.json5": "{}", "AGENTS.md": "#" } });
    assert.equal(r.status, 422);
    assert.equal(existsSync(join(agentsDir, "generated/lamp")), false);
  });

  test("deploy serves the card at once; the agent acts only after /launch", async () => {
    const d = await ctl("POST", "/deploy", { id: "coach", files: filesOf(coachSpec) });
    assert.deepEqual(d.body, { id: "coach", deployed: true, card: `${PUBLIC}/agents/coach/.well-known/agent-card.json` });
    const card = await ctl("GET", "/agents/coach/.well-known/agent-card.json", undefined, null);
    assert.equal(card.body.name, "coach"); // the Hub makes the card name its id
    assert.equal(card.body.supportedInterfaces[0].url, `${PUBLIC}/agents/coach/a2a/v1`);
    assert.deepEqual(card.body.skills[0].tags, ["external", "setting:city:text", "setting:notion_key:secret", "setting:google:oauth:google"]);
    assert.equal(card.body.skills[0].name, "운동 코치");
    assert.deepEqual((await ctl("GET", "/health")).body, { ok: true, agents: [], deployed: ["coach"] });

    const early = await say("coach", "안녕", DIET);
    assert.equal(early.state, "TASK_STATE_REJECTED");
    assert.match(early.text, /연결되지 않은/);
    assert.equal((await ctl("POST", "/chat", { id: "coach", message: "안녕" })).status, 409);
    assert.equal((await ctl("PUT", "/agents/coach/settings", { settings: { city: "서울" } })).status, 409);

    const launch = await ctl("POST", "/launch", { id: "coach", token: COACH, settings: { city: "서울", notion_key: SECRET } });
    assert.deepEqual(launch.body, { id: "coach", running: true });
    assert.deepEqual((await ctl("GET", "/health")).body, { ok: true, agents: ["coach"], deployed: [] });
    assert.deepEqual((await ctl("GET", "/launch")).body, { running: ["coach"] });
    const file = join(home, "state/coach/settings.json");
    assert.equal(statSync(file).mode & 0o777, 0o600);
    assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { city: "서울", notion_key: SECRET });
  });

  test("an assistant answers TextParts: another agent gets neither the calendar nor the settings", async () => {
    script = [() => said("오늘은 가볍게 걸어요")];
    const r = await say("coach", "오늘 운동 뭐 할까?", DIET, "ctx-1");
    assert.equal(r.state, "TASK_STATE_COMPLETED");
    assert.equal(r.text, "오늘은 가볍게 걸어요");
    assert.equal(r.artifact, "오늘은 가볍게 걸어요");
    assert.equal(r.contextId, "ctx-1");
    const sent = llm.calls.at(-1)!.body;
    assert.equal(sent.tools, undefined);
    assert.doesNotMatch(sent.messages[0].content, /사용자 설정|서울|SECRET/);

    // The same conversation goes on; a new one starts empty.
    script = [() => said("좋아요")];
    await say("coach", "그럼 몇 분?", DIET, "ctx-1");
    assert.deepEqual(llm.calls.at(-1)!.body.messages.slice(1).map((m: any) => m.content), ["오늘 운동 뭐 할까?", "오늘은 가볍게 걸어요", "그럼 몇 분?"]);
    await say("coach", "새 대화", DIET, "ctx-2");
    assert.equal(llm.calls.at(-1)!.body.messages.length, 2);
  });

  test("its own person (the Hub, with RUNTIME_TOKEN) gets the text settings and the calendar; never the secret", async () => {
    await say("coach", "안녕", RT);
    const sent = llm.calls.at(-1)!.body;
    assert.deepEqual(sent.tools.map((t: any) => t.function.name), ["google_calendar_events"]);
    assert.match(sent.messages[0].content, /## 사용자 설정\n- 사는 도시 \(city\): 서울/);
    assert.doesNotMatch(JSON.stringify(sent), new RegExp(SECRET));
  });

  test("refuses unknown tokens and non-text or non-SendMessage requests", async () => {
    const no = await say("coach", "hi", "bad-token");
    assert.equal(no.state, "TASK_STATE_REJECTED");
    assert.deepEqual(no.data, { accepted: false, reason_code: "UNAUTHORIZED", message: "unknown bearer token" });
    assert.equal((await say("coach", "hi", null)).data.reason_code, "UNAUTHORIZED");
    assert.equal((await say("coach", "hi", DIET, undefined, "GetTask")).error.code, -32004);
    assert.equal((await say("coach", "", DIET)).error.code, -32602);
    const raw = await fetch(`${control}/agents/coach/a2a/v1`, { method: "POST", body: "{nope" });
    assert.equal(((await raw.json()) as any).error.code, -32700);
    assert.equal((await fetch(`${control}/agents/nobody/a2a/v1`, { method: "POST", body: "{}" })).status, 404);
  });

  test("google_calendar_events: a short-lived token from the Hub, start/end/summary only, titles never printed or sent elsewhere", async () => {
    collector.calls.length = 0;
    script = [
      () => ({ body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [{ id: "g1", type: "function", function: { name: "google_calendar_events", arguments: '{"from":"2026-11-30","to":"2026-12-01"}' } }] } }] } }),
      () => said("내일 10시에 일정이 있어요"),
    ];
    const output = await printed(async () => {
      const r = await ctl("POST", "/chat", { id: "coach", port: 18700, session: "hub-u1", message: "내일 일정 알려 줘" });
      assert.deepEqual(r.body, { reply: "내일 10시에 일정이 있어요" });
    });
    // The Hub gave the access token for this agent's connection (looked up with the Hub, not sent on /launch).
    const asked = hub.calls.filter((c) => c.path.includes("/oauth/google/token"));
    assert.deepEqual(asked.map((c) => [c.method, c.path, c.auth]), [["GET", "/connections/conn-coach/oauth/google/token", `Bearer ${COACH}`]]);
    const read = google.calls.at(-1)!;
    assert.equal(read.method, "GET");
    assert.equal(read.auth, "Bearer ya29.short-lived");
    const q = new URL(read.path, "http://x").searchParams;
    assert.equal(new URL(read.path, "http://x").pathname, "/calendars/primary/events");
    assert.equal(q.get("timeMin"), "2026-11-29T15:00:00.000Z");
    assert.equal(q.get("timeMax"), "2026-12-01T15:00:00.000Z");
    assert.equal(q.get("maxResults"), "20");
    assert.equal(q.get("singleEvents"), "true");
    const tool = llm.calls.at(-1)!.body.messages.find((m: any) => m.role === "tool");
    assert.deepEqual(JSON.parse(tool.content), {
      events: [
        { start: "2026-11-30T10:00:00+09:00", end: "2026-11-30T11:00:00+09:00", summary: TITLE },
        { start: "2026-12-01", end: "2026-12-02", summary: "휴가" },
      ],
    });
    assert.doesNotMatch(output, /치과|휴가|ya29|SECRET/);
    assert.doesNotMatch(JSON.stringify(collector.calls), /치과|휴가/);
  });

  test("the calendar tool reports a missing Google login and bad dates to the model", async () => {
    assert.deepEqual(checkCalendarArgs({ from: "2026-11-30" }), []);
    assert.equal(checkCalendarArgs({ from: "tomorrow" }).length, 1);
    assert.equal(checkCalendarArgs({ from: "2026-11-30", to: "2026-11-01" }).length, 1);
    assert.equal(checkCalendarArgs({ from: "2026-01-01", to: "2026-03-01" }).length, 1);
    verified[COACH].connection_id = "conn-elsewhere"; // the Hub no longer has a Google login for it
    await ctl("POST", "/launch", { id: "coach", token: COACH, connection_id: "conn-gone" }); // reconnected: settings kept on disk
    script = [
      () => ({ body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [{ id: "g2", type: "function", function: { name: "google_calendar_events", arguments: '{"from":"2026-11-30"}' } }] } }] } }),
      () => said("연결이 필요해요"),
    ];
    await ctl("POST", "/chat", { id: "coach", session: "hub-u1", message: "일정?" });
    const tool = llm.calls.at(-1)!.body.messages.find((m: any) => m.role === "tool");
    assert.deepEqual(JSON.parse(tool.content), { error: "Google 계정이 연결되지 않았어요" });
    assert.ok(hub.calls.some((c) => c.path === "/connections/conn-gone/oauth/google/token"));
    assert.match(llm.calls.at(-1)!.body.messages[0].content, /서울/); // its settings survived the reconnect
    verified[COACH].connection_id = "conn-coach";
  });

  test("settings: PUT changes them and answers names only; unknown names and non-text values are refused without echo", async () => {
    assert.deepEqual((await ctl("PUT", "/agents/coach/settings", { settings: { city: "부산" } })).body, { id: "coach", settings: ["city"] });
    await ctl("POST", "/chat", { id: "coach", session: "hub-u2", message: "어디야?" });
    assert.match(llm.calls.at(-1)!.body.messages[0].content, /부산/);
    const unknown = await ctl("PUT", "/agents/coach/settings", { settings: { home_address: "서울시 비밀구" } });
    assert.equal(unknown.status, 400);
    assert.doesNotMatch(JSON.stringify(unknown.body), /비밀구/);
    const notText = await ctl("PUT", "/agents/coach/settings", { settings: { city: { street: "비밀길 1" } } });
    assert.equal(notText.status, 400);
    assert.doesNotMatch(JSON.stringify(notText.body), /비밀길/);
    assert.equal((await ctl("PUT", "/agents/nobody/settings", { settings: {} })).status, 404);
    assert.equal((await ctl("POST", "/launch", { id: "coach", token: COACH, settings: { nope: "x" } })).status, 400);
  });

  test("a routine says what it does over A2A and asks the LG Home Agent with its own token on /run", async () => {
    await ctl("POST", "/deploy", { id: "wake", files: filesOf(wakeSpec, "# 기상") });
    assert.deepEqual((await ctl("GET", "/agents/wake/.well-known/agent-card.json", undefined, null)).body.skills[0].tags, ["external", `request:${TV}`]);
    await ctl("POST", "/launch", { id: "wake", token: WAKE });
    const r = await say("wake", "뭐 하는 에이전트야?", DIET);
    assert.equal(r.state, "TASK_STATE_COMPLETED");
    assert.match(r.text, /매일 07:30.*input_boolean\.living_tv 켜기/);
    const run = await ctl("POST", "/run/wake");
    assert.equal(run.body.results[0].reason_code, "OK");
    assert.equal(homeAgent.calls.at(-1)!.auth, `Bearer ${WAKE}`);
    assert.deepEqual(homeAgent.calls.at(-1)!.body.params.message.parts[0].data.action, { device: TV, command: "TURN_ON" });
  });

  test("a Gmail assistant: its person gets exactly the read-only Gmail tools; the mail stays in that chat", async () => {
    const d = await ctl("POST", "/deploy", { id: "mailbot", files: filesOf(mailSpec, "# 메일 비서\n메일은 도구로만 읽어요.") });
    assert.equal(d.body.deployed, true);
    assert.deepEqual((await ctl("POST", "/launch", { id: "mailbot", token: MAILBOT, connection_id: "conn-mail" })).body, { id: "mailbot", running: true });
    collector.calls.length = 0;

    await say("mailbot", "안녕", DIET); // another agent: no tools, no mail
    assert.equal(llm.calls.at(-1)!.body.tools, undefined);

    const call = (id: string, name: string, args: object) => () => ({
      body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [{ id, type: "function", function: { name, arguments: JSON.stringify(args) } }] } }] },
    });
    script = [call("g1", "gmail_messages", { query: "newer_than:7d", max: 5 }), call("g2", "gmail_read", { id: "m1" }), () => said("계약서 검토 요청이 와 있어요")];
    const output = await printed(async () => {
      const r = await ctl("POST", "/chat", { id: "mailbot", session: "hub-u1", message: "최근 메일 요약해 줘" });
      assert.deepEqual(r.body, { reply: "계약서 검토 요청이 와 있어요" });
    });
    const sent = llm.calls.at(-1)!.body;
    assert.deepEqual(sent.tools.map((t: any) => t.function.name), ["gmail_messages", "gmail_read"]); // no calendar: no calendar scope
    const [listed, read] = sent.messages.filter((m: any) => m.role === "tool").map((m: any) => JSON.parse(m.content));
    assert.deepEqual(listed, {
      messages: [{ id: "m1", from: "김민수 <minsu@example.com>", subject: MAIL_SUBJECT, date: "2026-11-29T10:12:33+09:00", snippet: MAIL_TEXT, unread: true }],
    });
    assert.equal(read.text, MAIL_TEXT);
    const asked = hub.calls.filter((c) => c.path === "/connections/conn-mail/oauth/google/token");
    assert.ok(asked.length >= 1 && asked.every((c) => c.auth === `Bearer ${MAILBOT}`));
    const list = google.calls.find((c) => c.path.startsWith("/gmail/v1/users/me/messages?"))!;
    assert.equal(new URL(list.path, "http://g").searchParams.get("q"), "newer_than:7d");
    for (const secret of [MAIL_SUBJECT, MAIL_TEXT, "minsu@example.com", "ya29", MAILBOT]) {
      assert.ok(!output.includes(secret), `printed: ${secret}`);
      assert.ok(!JSON.stringify(collector.calls).includes(secret), `collector: ${secret}`);
    }
    assert.match(output, /gmail_messages\(query:string max:number\) -> ok/); // what is logged: names and outcome only

    assert.deepEqual((await ctl("DELETE", "/deploy/mailbot")).body, { id: "mailbot", removed: true });
  });

  test("a calendar assistant: its person gets the calendar tools; an event is made once and never printed", async () => {
    await ctl("POST", "/deploy", { id: "planner", files: filesOf(planSpec, "# 일정 비서\n만들기 전에 확인해요.") });
    await ctl("POST", "/launch", { id: "planner", token: PLANNER, connection_id: "conn-plan" });
    google.calls.length = 0;
    script = [
      () => ({ body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [{ id: "c1", type: "function", function: { name: "google_calendar_create_event", arguments: JSON.stringify({ summary: EVENT, start: "2026-12-01T15:00:00+09:00", duration_minutes: 30 }) } }] } }] } }),
      () => said("만들었어요"),
    ];
    const output = await printed(async () => {
      const r = await ctl("POST", "/chat", { id: "planner", session: "hub-u1", message: "응, 만들어 줘" });
      assert.deepEqual(r.body, { reply: "만들었어요" });
    });
    const sent = llm.calls.at(-1)!.body;
    assert.deepEqual(sent.tools.map((t: any) => t.function.name), ["google_calendar_events", "google_calendar_create_event"]);
    const posted = google.calls.filter((c) => c.method === "POST");
    assert.equal(posted.length, 1);
    assert.deepEqual(posted[0].body.end, { dateTime: "2026-12-01T15:30:00+09:00", timeZone: "Asia/Seoul" });
    const made = JSON.parse(sent.messages.find((m: any) => m.role === "tool").content);
    assert.deepEqual(made, { id: "evt9", summary: EVENT, start: "2026-12-01T15:00:00+09:00", end: "2026-12-01T15:30:00+09:00", link: "https://calendar.google.com/event?eid=evt9" });
    assert.ok(!output.includes(EVENT) && !JSON.stringify(collector.calls).includes(EVENT));
    assert.match(output, /google_calendar_create_event\(summary:string start:string duration_minutes:number\) -> ok/);
    await say("planner", "안녕", DIET); // another agent: no tools
    assert.equal(llm.calls.at(-1)!.body.tools, undefined);
    assert.deepEqual((await ctl("DELETE", "/deploy/planner")).body, { id: "planner", removed: true });
  });

  test("a deploy whose Google login asks for a scope outside the allowlist is refused", async () => {
    const bad = { ...mailSpec, id: "greedy", settings: [{ ...mailSpec.settings[0], scopes: ["https://mail.google.com/"] }] };
    assert.equal((await ctl("POST", "/deploy", { id: "greedy", files: filesOf(bad) })).status, 422);
    const odd = { ...mailSpec, id: "odd", settings: [{ name: "city", type: "text", scopes: [CALENDAR_SCOPE] }] };
    assert.equal((await ctl("POST", "/deploy", { id: "odd", files: filesOf(odd) })).status, 422);
    const card = await ctl("GET", "/agents/greedy/.well-known/agent-card.json", undefined, null);
    assert.equal(card.status, 404); // never served
    await ctl("DELETE", "/deploy/greedy");
    await ctl("DELETE", "/deploy/odd");
  });

  test("disconnecting keeps the card; removing deletes files, token and settings", async () => {
    assert.deepEqual((await ctl("DELETE", "/launch/coach")).body, { id: "coach", stopped: true });
    assert.equal((await ctl("GET", "/agents/coach/.well-known/agent-card.json", undefined, null)).status, 200);
    assert.equal(existsSync(join(home, "state/coach/settings.json")), false);
    assert.equal((await say("coach", "안녕", DIET)).state, "TASK_STATE_REJECTED");
    assert.deepEqual((await ctl("GET", "/health")).body, { ok: true, agents: ["wake"], deployed: ["coach"] });

    // After a restart: deployed agents serve their cards again, connected ones act again.
    const again = runnerFor();
    try {
      await again.recover();
      assert.deepEqual(again.deployed(), ["coach"]);
      assert.deepEqual(again.running(), ["wake"]);
    } finally {
      await again.close();
    }

    assert.deepEqual((await ctl("DELETE", "/deploy/coach")).body, { id: "coach", removed: true });
    assert.equal((await ctl("GET", "/agents/coach/.well-known/agent-card.json", undefined, null)).status, 404);
    assert.equal(existsSync(join(agentsDir, "generated/coach")), false);
    assert.equal(existsSync(join(home, "state/coach")), false);
    assert.deepEqual((await ctl("DELETE", "/deploy/coach")).body, { id: "coach", removed: false });
  });

  test("logs and Collector events carry no setting value, calendar title, token or message", () => {
    assert.ok(logged.length > 0);
    const everything = `${logged.join("\n")}\n${JSON.stringify(collector.calls.map((c) => c.body))}`; // the events, not their auth header
    for (const secret of [SECRET, "서울", "부산", "치과", "휴가", "ya29", COACH, WAKE, DIET, MAILBOT, MAIL_SUBJECT, MAIL_TEXT, "minsu@example.com", "오늘 운동 뭐 할까", "내일 일정 알려 줘", "오늘은 가볍게 걸어요", "최근 메일 요약해 줘"])
      assert.ok(!everything.includes(secret), `logged: ${secret}`);
  });
});

describe("settings", () => {
  test("declarations, values, prompt and card hints", () => {
    assert.equal(checkDecls(coachSpec.settings), null);
    assert.match(String(checkDecls([{ name: "Bad Name", type: "text" }])), /unique name/);
    assert.match(String(checkDecls([{ name: "g", type: "oauth", provider: "facebook" }])), /provider/);
    assert.match(String(checkDecls([{ name: "a", type: "text" }, { name: "a", type: "secret" }])), /unique/);
    const decls = coachSpec.settings as any;
    assert.deepEqual(checkValues(decls, { city: "서울", google: "ignored" }), { city: "서울" });
    assert.throws(() => checkValues(decls, { city: 3 }), /city must be text/);
    assert.throws(() => checkValues(decls, { "rm -rf": "x" }), (e: Error) => !e.message.includes("rm -rf"));
    assert.equal(settingsPrompt(decls, { notion_key: SECRET }), "");
    assert.equal(settingsPrompt(decls, { city: " 서울\n강남 ", notion_key: SECRET }), "## 사용자 설정\n- 사는 도시 (city): 서울 강남");
    assert.deepEqual(settingTags(decls), ["setting:city:text", "setting:notion_key:secret", "setting:google:oauth:google"]);
  });

  test("a Google login may ask only for read-only Google scopes, each once", () => {
    const google = (scopes: unknown) => [{ name: "google", type: "oauth", provider: "google", scopes }];
    assert.equal(checkDecls(google([GMAIL_SCOPE])), null);
    assert.equal(checkDecls(google([CALENDAR_SCOPE, GMAIL_SCOPE])), null);
    for (const bad of [[], [GMAIL_SCOPE, GMAIL_SCOPE], ["https://mail.google.com/"], ["https://www.googleapis.com/auth/gmail.modify"], "gmail"])
      assert.match(String(checkDecls(google(bad))), /read-only Google scopes/, JSON.stringify(bad));
    assert.match(String(checkDecls([{ name: "city", type: "text", scopes: [CALENDAR_SCOPE] }])), /only a Google login has scopes/);
  });
});
