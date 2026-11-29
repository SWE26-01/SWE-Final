// Pages need a login: without the session cookie they go to /login first (the APIs answer 401
// themselves, and a session that ended is sent to /login by the page's own calls). Each app's
// proxy.ts calls this. With a basePath (/home) both the login page and the way back keep it.
import { COOKIE } from "./session.ts"

/** What the gate uses of Next's request (NextRequest): its cookies and nextUrl. */
type GateRequest = {
  cookies: { has(name: string): boolean }
  nextUrl: {
    basePath: string
    pathname: string
    search: string
    clone(): { pathname: string; search: string; searchParams: URLSearchParams; href: string }
  }
}

/** Nothing (go on) with a session, else a redirect to this app's login page. */
export function loginGate(request: GateRequest): Response | undefined {
  if (request.cookies.has(COOKIE)) return undefined
  const { basePath, pathname, search } = request.nextUrl
  // nextUrl's pathname is without the basePath; a clone puts it back in href. Next turns a same-host
  // redirect into a relative Location, so this also works behind CloudFront.
  const url = request.nextUrl.clone()
  url.pathname = "/login"
  url.search = ""
  url.searchParams.set("next", `${basePath}${pathname === "/" && basePath ? "" : pathname}${search}`)
  return Response.redirect(url.href, 307)
}
