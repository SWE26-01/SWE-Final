// Small node:http helpers shared by the agent hosts (host.ts) and the control API (control.ts).
import { timingSafeEqual } from "node:crypto";
import type { IncomingMessage, Server } from "node:http";
import { readBody } from "../../home-a2a-plugin/src/http.ts";

export { sendJson } from "../../home-a2a-plugin/src/http.ts";

/** An answer with this status and `{error: message}`. */
export class HttpError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function readJson(req: IncomingMessage, limit: number): Promise<any> {
  const text = await readBody(req, limit);
  if (text === null) throw new HttpError(413, "body too large");
  try {
    return JSON.parse(text || "{}");
  } catch {
    throw new HttpError(400, "body is not JSON");
  }
}

/** Constant-time check of `Authorization: Bearer <secret>`; an empty secret lets nobody in. */
export function bearerOk(header: string | undefined, secret: string): boolean {
  if (!secret) return false;
  const got = Buffer.from(String(header ?? ""));
  const want = Buffer.from(`Bearer ${secret}`);
  return got.length === want.length && timingSafeEqual(got, want);
}

export function listen(server: Server, port: number, host: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const failed = (err: Error) => {
      server.off("listening", listening);
      reject(err);
    };
    const listening = () => {
      server.off("error", failed);
      resolve();
    };
    server.once("error", failed);
    server.once("listening", listening);
    server.listen(port, host);
  });
}

/** Stop listening and close idle keep-alive sockets now; requests still running get `graceMs`. */
export function closeServer(server: Server, graceMs = 3000): Promise<void> {
  return new Promise((resolve) => {
    if (!server.listening) return resolve();
    const timer = setTimeout(() => server.closeAllConnections(), graceMs);
    timer.unref();
    server.close(() => {
      clearTimeout(timer);
      resolve();
    });
    server.closeIdleConnections();
  });
}

/** "2026-11-29 (Sun) 19:30" in Asia/Seoul, the home's clock. */
export function seoulNow(now = new Date()): { day: string; time: string; text: string } {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(now);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  const day = `${get("year")}-${get("month")}-${get("day")}`;
  const time = `${get("hour")}:${get("minute")}`;
  return { day, time, text: `${day} (${get("weekday")}) ${time}` };
}
