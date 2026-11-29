// The Google tools of a Studio agent. Only an assistant whose settings declare a Google login (type oauth,
// provider google) has them, only for the scopes that login asks for (`scopes`; a login without them is the
// calendar's, as before scopes existed), and only while it talks with its own person (never another agent):
//   google_calendar_events        here: the primary calendar's events, start, end and title only
//                                 (calendar.readonly, or calendar.events, which includes reading)
//   google_calendar_create_event  here: one new event (calendar.events); its guide (Studio) makes the agent restate
//                                 it and wait for the person's yes first. No tool changes or deletes an event.
//   gmail_messages, gmail_read    gmail.ts (gmail.readonly)
// Each call asks the Hub for a short-lived access token (GET <hub>/connections/<connection_id>/oauth/google/token,
// Bearer = the agent's Hub token; the Hub keeps and refreshes the Google tokens). What a tool reads or writes goes
// back to the model in that chat and nowhere else: no log, no Collector event; errors are fixed sentences.
import type { ChatTool } from "./chat.ts";
import type { SettingDecl } from "./settings.ts";

export const CALENDAR_TOOL = "google_calendar_events";
export const CALENDAR_CREATE_TOOL = "google_calendar_create_event";
export const GOOGLE_CALENDAR_URL = "https://www.googleapis.com/calendar/v3";
export const CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly";
export const CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"; // see and make events
export const GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly";
export const GOOGLE_SCOPES = [CALENDAR_SCOPE, CALENDAR_EVENTS_SCOPE, GMAIL_SCOPE]; // nothing else (the Hub's allowlist too)
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const MAX_DAYS = 31;
const MAX_EVENTS = 20;
const DAY_MS = 86_400_000;
export const NOT_CONNECTED = "Google 계정이 연결되지 않았어요";

/** The read-only Google scopes the agent's Google login asks for ([] without one). */
export function googleScopes(decls: SettingDecl[] = []): string[] {
  const google = decls.find((d) => d.type === "oauth" && d.provider === "google");
  if (!google) return [];
  return Array.isArray(google.scopes) && google.scopes.length ? GOOGLE_SCOPES.filter((s) => google.scopes!.includes(s)) : [CALENDAR_SCOPE];
}

/** What a Google tool needs to borrow an access token from the Hub for this agent's connection. */
export type GoogleAccess = {
  hubUrl: string;
  token: () => string | null; // the agent's Hub token (null while not connected)
  connectionId: () => Promise<string | undefined>; // its Hub connection
};

/** A short-lived Google access token from the Hub, or the error the model gets. Never throws. */
export async function borrowToken(o: GoogleAccess): Promise<{ access: string } | { error: string }> {
  const token = o.token();
  if (!token) return { error: "this agent is not connected" };
  const connection = await o.connectionId().catch(() => undefined);
  if (!connection) return { error: "the Hub does not know this agent's connection" };
  const hub = o.hubUrl.replace(/\/+$/, "");
  const res = await fetch(`${hub}/connections/${encodeURIComponent(connection)}/oauth/google/token`, {
    headers: { authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(5000),
  }).catch(() => null);
  if (!res?.ok) return { error: res && [401, 403, 404, 409].includes(res.status) ? NOT_CONNECTED : "the Hub could not give a Google token" };
  const { access_token } = ((await res.json().catch(() => ({}))) ?? {}) as { access_token?: unknown };
  return typeof access_token === "string" && access_token ? { access: access_token } : { error: NOT_CONNECTED };
}

/** Midnight at the start of `date` in Asia/Seoul, or NaN. */
const seoulMidnight = (date: string) => (DATE.test(date) ? Date.parse(`${date}T00:00:00+09:00`) : Number.NaN);

/** An instant as Asia/Seoul wall time with its offset: "2026-11-30T09:12:33+09:00". */
export const seoulTime = (ms: number) => new Date(ms + 9 * 3_600_000).toISOString().replace(/\.\d{3}Z$/, "+09:00");

const DATE_TIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d{1,3})?)?(Z|[+-]\d{2}:\d{2})?$/;

/** An ISO 8601 date-time as epoch ms, or NaN; without an offset it is Asia/Seoul wall time (never the
 * process's own zone). The day must exist: Date.parse would read 2026-02-31 as March 3. */
export function seoulInstant(text: string): number {
  const m = DATE_TIME.exec(text);
  if (!m) return Number.NaN;
  const [, y, mo, d, h, mi, s = "00", zone] = m;
  if (Number(h) > 23 || Number(mi) > 59 || Number(s) > 59) return Number.NaN;
  const day = new Date(Date.UTC(Number(y), Number(mo) - 1, Number(d)));
  if (day.getUTCFullYear() !== Number(y) || day.getUTCMonth() !== Number(mo) - 1 || day.getUTCDate() !== Number(d)) return Number.NaN;
  return Date.parse(`${y}-${mo}-${d}T${h}:${mi}:${s}${zone ?? "+09:00"}`);
}

/** What is wrong with a model's arguments for the calendar tool (empty: fine). */
export function checkCalendarArgs(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return ["/ must be an object with from (and to)"];
  const { from, to } = args as Record<string, unknown>;
  const start = typeof from === "string" ? seoulMidnight(from) : Number.NaN;
  const end = to === undefined ? start : typeof to === "string" ? seoulMidnight(to) : Number.NaN;
  if (Number.isNaN(start)) return ["/from must be a date, YYYY-MM-DD"];
  if (Number.isNaN(end)) return ["/to must be a date, YYYY-MM-DD"];
  if (end < start) return ["/to must not be before /from"];
  if ((end - start) / DAY_MS > MAX_DAYS) return [`at most ${MAX_DAYS} days at a time`];
  return [];
}

export function calendarTool(o: GoogleAccess & { calendarUrl?: string }): ChatTool {
  const calendar = (o.calendarUrl || GOOGLE_CALENDAR_URL).replace(/\/+$/, "");
  return {
    name: CALENDAR_TOOL,
    description:
      "Read this user's Google Calendar (read-only): the events from one day to another (Asia/Seoul), at most 20, " +
      "each with start, end and summary (title). Use it only when the user asks about their schedule; the titles are private to this user.",
    parameters: {
      type: "object",
      required: ["from"],
      properties: {
        from: { type: "string", description: "First day, YYYY-MM-DD (Asia/Seoul)" },
        to: { type: "string", description: "Last day, YYYY-MM-DD (default: the same day)" },
      },
    },
    async run(args: { from: string; to?: string }) {
      const problems = checkCalendarArgs(args);
      if (problems.length) return { error: "invalid arguments", problems };
      const borrowed = await borrowToken(o);
      if ("error" in borrowed) return borrowed;

      const start = seoulMidnight(args.from);
      const end = seoulMidnight(args.to ?? args.from) + DAY_MS;
      const query = new URLSearchParams({
        timeMin: new Date(start).toISOString(),
        timeMax: new Date(end).toISOString(),
        singleEvents: "true",
        orderBy: "startTime",
        maxResults: String(MAX_EVENTS),
        timeZone: "Asia/Seoul",
        fields: "items(start,end,summary)",
      });
      const res = await fetch(`${calendar}/calendars/primary/events?${query}`, {
        headers: { authorization: `Bearer ${borrowed.access}` },
        signal: AbortSignal.timeout(8000),
      }).catch(() => null);
      if (!res?.ok) return { error: `Google Calendar did not answer${res ? ` (${res.status})` : ""}` };
      const data: any = await res.json().catch(() => ({}));
      const items: any[] = Array.isArray(data?.items) ? data.items : [];
      const when = (t: any) => (typeof t?.dateTime === "string" ? t.dateTime : typeof t?.date === "string" ? t.date : null);
      return { events: items.slice(0, MAX_EVENTS).map((e) => ({ start: when(e?.start), end: when(e?.end), summary: typeof e?.summary === "string" ? e.summary : "" })) };
    },
  };
}

const SUMMARY_MAX = 120;
const DESCRIPTION_MAX = 1000;
const LOCATION_MAX = 200;
const MINUTES = { min: 5, max: 1440, default: 60 };
const MINUTE_MS = 60_000;

/** What is wrong with a model's arguments for google_calendar_create_event (empty: fine). */
export function checkCreateArgs(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return ["/ must be an object with summary and start"];
  const { summary, start, end, duration_minutes, description, location } = args as Record<string, unknown>;
  const problems: string[] = [];
  if (typeof summary !== "string" || !summary.trim() || summary.length > SUMMARY_MAX) problems.push(`/summary must be the event's title, 1-${SUMMARY_MAX} characters`);
  const from = typeof start === "string" ? seoulInstant(start) : Number.NaN;
  if (Number.isNaN(from)) problems.push("/start must be an ISO 8601 date-time such as 2026-12-01T15:00:00+09:00");
  if (end !== undefined && duration_minutes !== undefined) problems.push("give end or duration_minutes, not both");
  if (end !== undefined) {
    const to = typeof end === "string" ? seoulInstant(end) : Number.NaN;
    if (Number.isNaN(to)) problems.push("/end must be an ISO 8601 date-time");
    else if (!Number.isNaN(from) && (to - from < MINUTES.min * MINUTE_MS || to - from > MINUTES.max * MINUTE_MS))
      problems.push(`/end must be ${MINUTES.min} minutes to 24 hours after /start`);
  }
  if (duration_minutes !== undefined && !(Number.isInteger(duration_minutes) && (duration_minutes as number) >= MINUTES.min && (duration_minutes as number) <= MINUTES.max))
    problems.push(`/duration_minutes must be an integer from ${MINUTES.min} to ${MINUTES.max}`);
  if (description !== undefined && (typeof description !== "string" || description.length > DESCRIPTION_MAX)) problems.push(`/description must be text of at most ${DESCRIPTION_MAX} characters`);
  if (location !== undefined && (typeof location !== "string" || location.length > LOCATION_MAX)) problems.push(`/location must be text of at most ${LOCATION_MAX} characters`);
  return problems;
}

type CreateArgs = { summary: string; start: string; end?: string; duration_minutes?: number; description?: string; location?: string };

/** Google Calendar's refusal as a fixed sentence: nothing of the event. */
function createFailure(status: number, why: string): string {
  if (status === 401) return "Google 로그인이 만료됐어요. Hub에서 Google 계정을 다시 연결해 주세요";
  if (status === 403 && /SERVICE_DISABLED|accessNotConfigured/.test(why))
    return "Google Calendar API가 켜져 있지 않아요 (Google Cloud 프로젝트에서 Calendar API 사용 설정 필요)";
  if (status === 403) return "Google 캘린더에 일정을 만들 권한이 없어요. Hub에서 Google 계정을 다시 연결하고 일정 만들기를 허용해 주세요";
  if (status === 400) return "Google 캘린더가 그 일정을 받지 않았어요. 제목, 날짜와 시간을 확인해 주세요";
  if (status === 429) return "Google 캘린더가 잠시 요청을 받지 않아요. 잠시 뒤에 다시 해 주세요";
  return `Google Calendar did not answer (${status})`;
}

export function calendarCreateTool(o: GoogleAccess & { calendarUrl?: string }): ChatTool {
  const calendar = (o.calendarUrl || GOOGLE_CALENDAR_URL).replace(/\/+$/, "");
  return {
    name: CALENDAR_CREATE_TOOL,
    description:
      "Create ONE new event in this user's primary Google Calendar (Asia/Seoul). Only call it after you restated the title, " +
      "date and time and the user clearly said yes in this chat. It cannot change or delete events. Returns the new event's id, summary, start, end and link.",
    parameters: {
      type: "object",
      required: ["summary", "start"],
      properties: {
        summary: { type: "string", maxLength: SUMMARY_MAX, description: "The event's title" },
        start: { type: "string", description: "Start, ISO 8601 date-time, e.g. 2026-12-01T15:00:00+09:00 (no offset: Asia/Seoul)" },
        end: { type: "string", description: "End, ISO 8601 date-time (or give duration_minutes)" },
        duration_minutes: { type: "integer", minimum: MINUTES.min, maximum: MINUTES.max, description: `Length in minutes instead of end (default ${MINUTES.default})` },
        description: { type: "string", maxLength: DESCRIPTION_MAX },
        location: { type: "string", maxLength: LOCATION_MAX },
      },
    },
    async run(args: CreateArgs) {
      const problems = checkCreateArgs(args);
      if (problems.length) return { error: "invalid arguments", problems };
      const borrowed = await borrowToken(o);
      if ("error" in borrowed) return borrowed;
      const start = seoulInstant(args.start);
      const end = args.end !== undefined ? seoulInstant(args.end) : start + (args.duration_minutes ?? MINUTES.default) * MINUTE_MS;
      const event = {
        summary: args.summary.replace(/\s+/g, " ").trim(),
        start: { dateTime: seoulTime(start), timeZone: "Asia/Seoul" },
        end: { dateTime: seoulTime(end), timeZone: "Asia/Seoul" },
        ...(args.description?.trim() ? { description: args.description.trim() } : {}),
        ...(args.location?.trim() ? { location: args.location.replace(/\s+/g, " ").trim() } : {}),
      };
      // Never retried: a second POST would make a second event.
      const res = await fetch(`${calendar}/calendars/primary/events?fields=id,summary,start,end,htmlLink`, {
        method: "POST",
        headers: { authorization: `Bearer ${borrowed.access}`, "content-type": "application/json" },
        body: JSON.stringify(event),
        signal: AbortSignal.timeout(10_000),
      }).catch(() => null);
      if (!res) return { error: "Google 캘린더가 제때 답하지 않았어요. 일정이 만들어졌는지 캘린더에서 확인한 뒤 다시 해 주세요" };
      if (!res.ok) return { error: createFailure(res.status, await res.text().catch(() => "")) };
      const made: any = await res.json().catch(() => ({}));
      const when = (t: any) => (typeof t?.dateTime === "string" ? t.dateTime : typeof t?.date === "string" ? t.date : null);
      return {
        id: typeof made?.id === "string" ? made.id : null,
        summary: typeof made?.summary === "string" ? made.summary : event.summary,
        start: when(made?.start) ?? event.start.dateTime,
        end: when(made?.end) ?? event.end.dateTime,
        link: typeof made?.htmlLink === "string" ? made.htmlLink : null,
      };
    },
  };
}
