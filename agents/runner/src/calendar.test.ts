// google_calendar_create_event (google.ts) against a fake Hub and a fake Google Calendar API: the event it sends,
// what the model gets back, the argument checks, the errors (fixed sentences) and that nothing is printed.
import assert from "node:assert/strict";
import { after, before, beforeEach, describe, test } from "node:test";
import type { ChatTool } from "./chat.ts";
import { fakeService } from "./fixtures.ts";
import { CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE, NOT_CONNECTED, calendarCreateTool, checkCreateArgs, seoulInstant } from "./google.ts";
import { googleTools } from "./light.ts";
import type { LightSpec } from "./profile.ts";

const AGENT = "hub-token-planner-0000000001";
const ACCESS = "ya29.calendar-short-lived";
const TITLE = "치과 예약";
const PLACE = "강남 치과";

let mode: "ok" | "scope" | "disabled" | "bad" = "ok";
let token: string | null = AGENT;
let hub: Awaited<ReturnType<typeof fakeService>>;
let calendar: Awaited<ReturnType<typeof fakeService>>;
let create: ChatTool;

before(async () => {
  hub = await fakeService(({ method, path, auth }) =>
    method === "GET" && path === "/connections/conn-plan/oauth/google/token" && auth === `Bearer ${AGENT}`
      ? { body: { access_token: ACCESS, expires_in: 3599 } }
      : { status: 409, body: { detail: { reason_code: "GOOGLE_NOT_CONNECTED" } } },
  );
  calendar = await fakeService(({ method, path, auth, body }) => {
    if (auth !== `Bearer ${ACCESS}`) return { status: 401 };
    if (mode === "scope") return { status: 403, body: { error: { details: [{ reason: "ACCESS_TOKEN_SCOPE_INSUFFICIENT" }] } } };
    if (mode === "disabled") return { status: 403, body: { error: { details: [{ reason: "SERVICE_DISABLED" }] } } };
    if (mode === "bad") return { status: 400, body: { error: { message: "Bad Request" } } };
    if (method !== "POST" || new URL(path, "http://c").pathname !== "/calendar/v3/calendars/primary/events") return { status: 404 };
    return { body: { id: "evt123", summary: body.summary, start: body.start, end: body.end, htmlLink: "https://calendar.google.com/event?eid=evt123" } };
  });
  create = calendarCreateTool({ hubUrl: hub.url, calendarUrl: `${calendar.url}/calendar/v3`, token: () => token, connectionId: async () => "conn-plan" });
});
after(async () => {
  await hub.close();
  await calendar.close();
});
beforeEach(() => {
  mode = "ok";
  token = AGENT;
  hub.calls.length = 0;
  calendar.calls.length = 0;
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

describe("google_calendar_create_event", () => {
  test("creates one event in Asia/Seoul with a token borrowed from the Hub", async () => {
    const out = await create.run({ summary: `  ${TITLE}  `, start: "2026-12-01T15:00:00+09:00", end: "2026-12-01T16:30:00+09:00", location: " 강남   치과 ", description: "스케일링" });
    assert.deepEqual(hub.calls.map((c) => [c.method, c.path, c.auth]), [["GET", "/connections/conn-plan/oauth/google/token", `Bearer ${AGENT}`]]);
    assert.equal(calendar.calls.length, 1); // one POST, never retried
    const sent = calendar.calls[0];
    assert.equal(sent.method, "POST");
    assert.equal(sent.auth, `Bearer ${ACCESS}`);
    assert.equal(new URL(sent.path, "http://c").searchParams.get("fields"), "id,summary,start,end,htmlLink");
    assert.deepEqual(sent.body, {
      summary: TITLE,
      start: { dateTime: "2026-12-01T15:00:00+09:00", timeZone: "Asia/Seoul" },
      end: { dateTime: "2026-12-01T16:30:00+09:00", timeZone: "Asia/Seoul" },
      description: "스케일링",
      location: PLACE,
    });
    assert.deepEqual(out, { id: "evt123", summary: TITLE, start: "2026-12-01T15:00:00+09:00", end: "2026-12-01T16:30:00+09:00", link: "https://calendar.google.com/event?eid=evt123" });
  });

  test("without an end it lasts duration_minutes, else an hour; a time without an offset is Seoul's", async () => {
    await create.run({ summary: TITLE, start: "2026-12-01T09:00" });
    assert.deepEqual([calendar.calls[0].body.start.dateTime, calendar.calls[0].body.end.dateTime], ["2026-12-01T09:00:00+09:00", "2026-12-01T10:00:00+09:00"]);
    await create.run({ summary: TITLE, start: "2026-12-01T06:00:00Z", duration_minutes: 30 });
    assert.deepEqual([calendar.calls[1].body.start.dateTime, calendar.calls[1].body.end.dateTime], ["2026-12-01T15:00:00+09:00", "2026-12-01T15:30:00+09:00"]);
    assert.equal(calendar.calls[1].body.description, undefined);
  });

  test("checks its arguments before asking anyone", async () => {
    const ok = { summary: TITLE, start: "2026-12-01T15:00:00+09:00" };
    assert.deepEqual(checkCreateArgs(ok), []);
    for (const bad of [
      null,
      [],
      {},
      { ...ok, summary: "  " },
      { ...ok, summary: "가".repeat(121) },
      { ...ok, start: "내일 오후 3시" },
      { ...ok, start: "2026-02-31T10:00:00+09:00" }, // Date.parse would say March 3
      { ...ok, start: "2026-12-01T24:00" },
      { ...ok, end: "2026-12-01T14:00:00+09:00" }, // before the start
      { ...ok, end: "2026-12-03T15:00:00+09:00" }, // longer than a day
      { ...ok, end: "2026-12-01T16:00:00+09:00", duration_minutes: 60 },
      { ...ok, duration_minutes: 4 },
      { ...ok, duration_minutes: 1441 },
      { ...ok, duration_minutes: 2.5 },
      { ...ok, description: "가".repeat(1001) },
      { ...ok, location: "가".repeat(201) },
    ])
      assert.ok(checkCreateArgs(bad).length, JSON.stringify(bad));
    assert.ok(Number.isNaN(seoulInstant("2026-02-29T10:00")) && !Number.isNaN(seoulInstant("2028-02-29T10:00")));
    assert.deepEqual(await create.run({ ...ok, duration_minutes: 2000 }), { error: "invalid arguments", problems: ["/duration_minutes must be an integer from 5 to 1440"] });
    assert.equal(hub.calls.length + calendar.calls.length, 0);
  });

  test("errors come back as fixed sentences", async () => {
    const ok = { summary: TITLE, start: "2026-12-01T15:00:00+09:00" };
    token = null;
    assert.deepEqual(await create.run(ok), { error: "this agent is not connected" });
    token = "hub-token-of-someone-else-0001";
    assert.deepEqual(await create.run(ok), { error: NOT_CONNECTED });
    token = AGENT;
    mode = "scope";
    assert.match(String(((await create.run(ok)) as any).error), /^Google 캘린더에 일정을 만들 권한이 없어요/);
    mode = "disabled";
    assert.match(String(((await create.run(ok)) as any).error), /^Google Calendar API가 켜져 있지 않아요/);
    mode = "bad";
    assert.match(String(((await create.run(ok)) as any).error), /^Google 캘린더가 그 일정을 받지 않았어요/);
    const down = calendarCreateTool({ hubUrl: hub.url, calendarUrl: "http://127.0.0.1:9/calendar/v3", token: () => AGENT, connectionId: async () => "conn-plan" });
    assert.match(String(((await down.run(ok)) as any).error), /일정이 만들어졌는지 캘린더에서 확인한 뒤/);
  });

  test("nothing of the event or the token is printed", async () => {
    const output = await printed(async () => {
      await create.run({ summary: TITLE, start: "2026-12-01T15:00:00+09:00", location: PLACE });
      mode = "bad";
      await create.run({ summary: TITLE, start: "2026-12-01T15:00:00+09:00", location: PLACE });
    });
    for (const secret of [TITLE, PLACE, ACCESS, AGENT]) assert.ok(!output.includes(secret), `printed: ${secret}`);
  });
});

describe("which calendar tools an assistant gets", () => {
  const google = (scopes: string[]) => ({ name: "google", type: "oauth" as const, provider: "google", scopes });
  const spec = (over: Partial<LightSpec>): LightSpec => ({ id: "p", kind: "assistant", name: "p", description: "", ...over });
  const names = (s: LightSpec) => googleTools(s, { hubUrl: hub.url, token: () => AGENT, connectionId: async () => "c" }).map((t) => t.name);

  test("making events needs calendar.events, which reads events too", () => {
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_EVENTS_SCOPE])] })), ["google_calendar_events", "google_calendar_create_event"]);
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_SCOPE])] })), ["google_calendar_events"]);
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_SCOPE])], tools: ["google_calendar_events", "google_calendar_create_event"] })), ["google_calendar_events"]);
    assert.deepEqual(names(spec({ settings: [google([CALENDAR_EVENTS_SCOPE])], tools: ["google_calendar_events"] })), ["google_calendar_events"]);
  });
});
