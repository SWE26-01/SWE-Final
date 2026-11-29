// Route handlers both apps mount: app/api/auth/[action]/route.ts and app/api/[service]/[...path]/route.ts.
import { SERVICES, allowed } from "./proxy.ts"
import { COOKIE, clearCookie, cookieHeader, forget, hubUrl, loginRequired, problem, whoIs } from "./session.ts"

type Params<T> = { params: Promise<T> }
/** What the handlers use of Next's request (NextRequest): the standard Request and its cookies. */
type NextRequest = Request & { cookies: { get(name: string): { value: string } | undefined } }

/** Server-side proxy: the browser never holds a service token. */
export async function proxy(request: NextRequest, { params }: Params<{ service: string; path?: string[] }>) {
  const { service, path: parts } = await params
  const path = (parts ?? []).join("/")
  const target = SERVICES[service]
  if (!target || !allowed(service, request.method, path)) return problem(404, "NOT_ALLOWED", "this call is not available on the screen")
  const session = request.cookies.get(COOKIE)?.value
  if (!session) return loginRequired()
  let token: string | undefined = session
  if (!target.session) {
    try {
      if (!(await whoIs(session))) return loginRequired()
    } catch (err) {
      return problem(502, "SERVICE_DOWN", `hub is not reachable (${(err as Error)?.name ?? "error"})`)
    }
    token = target.token?.()
    if (!token) return problem(503, "NO_TOKEN", `the screen server has no token for ${service}`)
  }
  const url = `${target.url().replace(/\/+$/, "")}/${path}${new URL(request.url).search}`
  const body = request.method === "POST" || request.method === "PUT" ? await request.text() : undefined
  try {
    const res = await fetch(url, {
      method: request.method,
      headers: { authorization: `Bearer ${token}`, ...(body ? { "content-type": "application/json" } : {}) },
      body,
      cache: "no-store",
      // Studio and a chat turn wait for an LLM
      signal: AbortSignal.timeout(path.endsWith("/chat") ? 180_000 : service === "studio" ? 90_000 : 15_000),
    })
    if (res.status === 401 && target.session) return loginRequired() // the session ended
    return new Response(await res.text(), {
      status: res.status,
      headers: { "content-type": res.headers.get("content-type") || "application/json", "cache-control": "no-store" },
    })
  } catch (err) {
    return problem(502, "SERVICE_DOWN", `${service} is not reachable (${(err as Error)?.name ?? "error"})`)
  }
}

/** Sign-up, login, logout and "who am I". The session token goes into an httpOnly cookie only. */
export async function authPost(request: NextRequest, { params }: Params<{ action: string }>) {
  const { action } = await params
  if (action === "logout") {
    const token = request.cookies.get(COOKIE)?.value
    if (token) {
      forget(token)
      await fetch(`${hubUrl()}/auth/logout`, { method: "POST", headers: { authorization: `Bearer ${token}` } }).catch(() => null)
    }
    return new Response(null, { status: 204, headers: { "set-cookie": clearCookie() } })
  }
  if (action !== "login" && action !== "signup") return problem(404, "NOT_ALLOWED", "unknown action")
  let res: Response
  try {
    res = await fetch(`${hubUrl()}/auth/${action}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: await request.text(),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    })
  } catch (err) {
    return problem(502, "SERVICE_DOWN", `hub is not reachable (${(err as Error)?.name ?? "error"})`)
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) return Response.json(data, { status: res.status })
  return Response.json({ user: data.user }, { status: res.status, headers: { "set-cookie": cookieHeader(data.token) } })
}

/**
 * Google sends the person back here (Agent Cloud's app/api/oauth/google/callback?code=&state=) after
 * they allow access. The Hub trades the code for the account, server to server, so the code never
 * passes through page script. Then back to the agent's sheet, with the outcome in `oauth`.
 */
export async function googleCallback(request: NextRequest) {
  const query = new URL(request.url).searchParams
  const code = query.get("code")
  const state = query.get("state")
  // Back to the app the sign-in started from (the Hub keeps `return_to` in its state): the smart
  // home app at /home on the same site, else this app.
  const back = (to: Record<string, string>, returnTo?: unknown) =>
    new Response(null, {
      status: 303,
      headers: { location: `${returnTo === "home" ? "/home" : (process.env.NEXT_PUBLIC_BASE_PATH ?? "")}/?${new URLSearchParams(to)}`, "cache-control": "no-store" },
    })
  if (!code || !state) return back({ oauth: query.get("error") ? "denied" : "failed" })
  const session = request.cookies.get(COOKIE)?.value
  let data: any = {}
  let ok = false
  try {
    const res = await fetch(`${hubUrl()}/oauth/google/callback`, {
      method: "POST",
      // the Hub knows the person from `state` too: they may come back to a browser without this app's session
      headers: { "content-type": "application/json", ...(session ? { authorization: `Bearer ${session}` } : {}) },
      body: JSON.stringify({ code, state }),
      cache: "no-store",
      signal: AbortSignal.timeout(15_000),
    })
    ok = res.ok
    data = await res.json().catch(() => ({}))
  } catch {
    ok = false
  }
  const agent = typeof data?.agent_id === "string" && /^[a-z0-9][a-z0-9_-]{0,63}$/.test(data.agent_id) ? data.agent_id : null
  return back({ ...(agent ? { agent, panel: data.connection_id ? "settings" : "connect" } : {}), oauth: ok ? "google" : "failed" }, data?.return_to)
}

export async function authGet(request: NextRequest, { params }: Params<{ action: string }>) {
  const { action } = await params
  if (action !== "me") return problem(404, "NOT_ALLOWED", "unknown action")
  try {
    const user = await whoIs(request.cookies.get(COOKIE)?.value)
    return user ? Response.json(user, { headers: { "cache-control": "no-store" } }) : loginRequired()
  } catch (err) {
    return problem(502, "SERVICE_DOWN", `hub is not reachable (${(err as Error)?.name ?? "error"})`)
  }
}
