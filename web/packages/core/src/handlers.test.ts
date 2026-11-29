// npm test: Google's way back to Agent Cloud goes to the Hub server to server, then to the agent's sheet.
import assert from "node:assert/strict"
import { afterEach, test } from "node:test"

import { googleCallback } from "./handlers.ts"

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
