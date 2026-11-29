// npm test: pages without a session go to this app's login page and come back afterwards.
import assert from "node:assert/strict"
import { test } from "node:test"

import { loginGate } from "./gate.ts"

/** Like Next's nextUrl: pathname without the basePath, href with it. */
function nextUrl(basePath: string, path: string) {
  const make = (url: URL) => ({
    basePath,
    get pathname() { return url.pathname },
    set pathname(v: string) { url.pathname = v },
    get search() { return url.search },
    set search(v: string) { url.search = v },
    get searchParams() { return url.searchParams },
    get href() { return `${url.origin}${basePath}${url.pathname}${url.search}` },
    clone: () => make(new URL(url)),
  })
  return make(new URL(path, "http://127.0.0.1:3001"))
}

const visit = (basePath: string, path: string, session = false) =>
  loginGate({ cookies: { has: () => session }, nextUrl: nextUrl(basePath, path) })

test("with a session the page opens", () => {
  assert.equal(visit("/home", "/", true), undefined)
})

test("without one, the login page of the same app, and back to where the person was", () => {
  const home = visit("/home", "/?screen=chat&follow=1")!
  assert.equal(home.status, 307)
  const to = new URL(home.headers.get("location")!)
  assert.equal(to.pathname, "/home/login")
  assert.equal(to.searchParams.get("next"), "/home?screen=chat&follow=1")
  const cloud = new URL(visit("", "/scenario")!.headers.get("location")!)
  assert.equal(cloud.pathname, "/login")
  assert.equal(cloud.searchParams.get("next"), "/scenario")
})
