// npm test: Google's way back to Agent Cloud goes to the Hub server to server, then to the agent's sheet.
import assert from "node:assert/strict"
import { afterEach, test } from "node:test"

import { googleCallback, kakaoCallback, kakaoStart } from "./handlers.ts"

const realFetch = globalThis.fetch
afterEach(() => {
  globalThis.fetch = realFetch
})

const request = (query: string, session?: string) =>
  ({
    url: `https://cloud.example/api/oauth/google/callback${query}`,
    cookies: { get: (name: string) => (name === "ah_session" && session ? { value: session } : undefined) },
  }) as unknown as Parameters<typeof googleCallback>[0]

test("the code goes to the Hub with the session, and the person returns to the agent", async () => {
  let sent: { url: string; init: RequestInit } | null = null
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    sent = { url, init }
    return Response.json({ agent_id: "google-calendar", connection_id: null, email: "me@gmail.com" })
  }) as typeof fetch
  const res = await googleCallback(request("?code=c0de&state=s1", "sess"))
  assert.equal(res.status, 303)
  assert.equal(res.headers.get("location"), "/?agent=google-calendar&panel=connect&oauth=google")
  assert.match(sent!.url, /\/oauth\/google\/callback$/)
  assert.equal((sent!.init.headers as Record<string, string>).authorization, "Bearer sess")
  assert.deepEqual(JSON.parse(String(sent!.init.body)), { code: "c0de", state: "s1" })
})

test("a refusal at Google or at the Hub comes back as such", async () => {
  globalThis.fetch = (async () => Response.json({ detail: { reason_code: "BAD_STATE" } }, { status: 400 })) as unknown as typeof fetch
  assert.equal((await googleCallback(request("?code=c&state=s"))).headers.get("location"), "/?oauth=failed")
  assert.equal((await googleCallback(request("?error=access_denied&state=s"))).headers.get("location"), "/?oauth=denied")
})

test("a sign-in started in the smart home app returns there (one site: /home)", async () => {
  globalThis.fetch = (async () =>
    Response.json({ agent_id: "mail-ab12", connection_id: "c0ffee", return_to: "home" })) as unknown as typeof fetch
  const res = await googleCallback(request("?code=c0de&state=s1", "sess"))
  assert.equal(res.headers.get("location"), "/home/?agent=mail-ab12&panel=settings&oauth=google")
  globalThis.fetch = (async () => Response.json({ agent_id: "mail-ab12", return_to: "elsewhere.example" })) as unknown as typeof fetch
  const odd = await googleCallback(request("?code=c0de&state=s1", "sess"))
  assert.equal(odd.headers.get("location"), "/?agent=mail-ab12&panel=connect&oauth=google") // only "home" moves it
})

const kakaoRequest = (path: string, headers: Record<string, string> = {}) =>
  ({
    url: `https://swe-phone-app.vercel.app${path}`,
    headers: new Headers(headers),
    cookies: { get: () => undefined },
  }) as unknown as Parameters<typeof kakaoStart>[0]

test("카카오로 시작하기 asks the Hub for Kakao's page, with the person's own site", async () => {
  let sent: any = null
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    sent = { url, body: JSON.parse(String(init.body)) }
    return Response.json({ url: "https://kauth.kakao.com/oauth/authorize?client_id=k" })
  }) as typeof fetch
  const res = await kakaoStart(kakaoRequest("/api/auth/kakao/start?next=/home", { "x-forwarded-host": "swe-agent-cloud.vercel.app" }))
  assert.equal(res.status, 303)
  assert.equal(res.headers.get("location"), "https://kauth.kakao.com/oauth/authorize?client_id=k")
  assert.match(sent.url, /\/auth\/kakao\/start$/)
  assert.deepEqual(sent.body, { next: "/home", origin: "https://swe-agent-cloud.vercel.app" })
  globalThis.fetch = (async () => Response.json({ url: "https://evil.example/" })) as unknown as typeof fetch
  assert.equal((await kakaoStart(kakaoRequest("/api/auth/kakao/start?next=//evil"))).headers.get("location"), "/login?kakao=failed")
})

test("Kakao's way back puts the session in this site's cookie and goes on", async () => {
  globalThis.fetch = (async () => Response.json({ token: "sess-tok", next: "/home", user: { id: "kakao_1" } })) as unknown as typeof fetch
  const res = await kakaoCallback(kakaoRequest("/api/auth/kakao/callback?code=c&state=s"))
  assert.equal(res.status, 303)
  assert.equal(res.headers.get("location"), "/home")
  assert.match(res.headers.get("set-cookie") ?? "", /sess-tok; Path=\/; HttpOnly/)
  globalThis.fetch = (async () => Response.json({ detail: { reason_code: "KAKAO_REJECTED" } }, { status: 401 })) as unknown as typeof fetch
  assert.equal((await kakaoCallback(kakaoRequest("/api/auth/kakao/callback?code=c&state=s"))).headers.get("location"), "/login?kakao=failed")
  assert.equal((await kakaoCallback(kakaoRequest("/api/auth/kakao/callback?error=access_denied"))).headers.get("location"), "/login?kakao=denied")
  globalThis.fetch = (async () => Response.json({ token: "t", next: "https://evil.example" })) as unknown as typeof fetch
  assert.equal((await kakaoCallback(kakaoRequest("/api/auth/kakao/callback?code=c&state=s"))).headers.get("location"), "/")
})
