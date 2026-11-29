// google_calendar_events: the one built-in tool a Studio agent can get, read-only. Only an assistant whose
// settings declare a Google login (type oauth, provider google) has it, and only while it talks with its
// own person (never with another agent). Each call asks the Hub for a short-lived access token
// (GET <hub>/connections/<connection_id>/oauth/google/token, Bearer = the agent's Hub token; the Hub keeps
// and refreshes the Google tokens) and lists the primary calendar's events: start, end and title only.
// Event titles go back to the model in that chat and nowhere else: no log, no Collector event.
import type { ChatTool } from "./chat.ts";

export const CALENDAR_TOOL = "google_calendar_events";
export const GOOGLE_CALENDAR_URL = "https://www.googleapis.com/calendar/v3";
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const MAX_DAYS = 31;
const MAX_EVENTS = 20;
const DAY_MS = 86_400_000;

/** Midnight at the start of `date` in Asia/Seoul, or NaN. */
const seoulMidnight = (date: string) => (DATE.test(date) ? Date.parse(`${date}T00:00:00+09:00`) : Number.NaN);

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

export function calendarTool(o: {
  hubUrl: string;
  calendarUrl?: string;
  token: () => string | null; // the agent's Hub token (null while not connected)
  connectionId: () => Promise<string | undefined>; // its Hub connection
}): ChatTool {
  const hub = o.hubUrl.replace(/\/+$/, "");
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
      const token = o.token();
      if (!token) return { error: "this agent is not connected" };
      const connection = await o.connectionId().catch(() => undefined);
      if (!connection) return { error: "the Hub does not know this agent's connection" };
      const access = await fetch(`${hub}/connections/${encodeURIComponent(connection)}/oauth/google/token`, {
        headers: { authorization: `Bearer ${token}` },
        signal: AbortSignal.timeout(5000),
      }).catch(() => null);
      if (!access?.ok) return { error: access && [401, 403, 404, 409].includes(access.status) ? "Google 계정이 연결되지 않았어요" : "the Hub could not give a Google token" };
      const { access_token } = ((await access.json().catch(() => ({}))) ?? {}) as { access_token?: unknown };
      if (typeof access_token !== "string" || !access_token) return { error: "Google 계정이 연결되지 않았어요" };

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
        headers: { authorization: `Bearer ${access_token}` },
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
