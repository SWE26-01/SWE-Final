// npm test: where the three apps are, read at request time from the environment.
import assert from "node:assert/strict"
import { test } from "node:test"

import { appLinks, appUrl, publicUrl } from "./links.ts"

const headers = (values: Record<string, string>) => ({ get: (name: string) => values[name] ?? null })

test("addresses come from the environment, else one host (or the dev ports under next dev)", () => {
  assert.deepEqual(appLinks({}), { cloud: "/", home: "/home", showcase: "/showcase" })
  assert.equal(appLinks({ NODE_ENV: "development" }).home, "http://127.0.0.1:3001/home")
  assert.deepEqual(
    appLinks({ CLOUD_APP_URL: "http://127.0.0.1:3000", HOME_APP_URL: "http://127.0.0.1:3001/home", SHOWCASE_APP_URL: "http://127.0.0.1:3002/showcase" }),
    { cloud: "http://127.0.0.1:3000", home: "http://127.0.0.1:3001/home", showcase: "http://127.0.0.1:3002/showcase" },
  )
})

test("pages of another app join without double slashes", () => {
  assert.equal(appUrl("/", "/explore"), "/explore")
  assert.equal(appUrl("/"), "/")
  assert.equal(appUrl("/home", "?screen=chat&follow=1"), "/home?screen=chat&follow=1")
  assert.equal(appUrl("http://127.0.0.1:3000/", "studio"), "http://127.0.0.1:3000/studio")
  assert.equal(appUrl("http://127.0.0.1:3001/home/", "?screen=chat"), "http://127.0.0.1:3001/home?screen=chat")
})

test("a public address for a QR code: as it is, or on the host the request came to", () => {
  assert.equal(publicUrl("/home", headers({ host: "d1.cloudfront.net", "cloudfront-forwarded-proto": "https" })), "https://d1.cloudfront.net/home")
  assert.equal(publicUrl("/home", headers({ "x-forwarded-host": "demo.example, alb", host: "alb", "x-forwarded-proto": "https" })), "https://demo.example/home")
  assert.equal(publicUrl("/home", headers({ host: "127.0.0.1:3002" })), "http://127.0.0.1:3002/home")
  assert.equal(publicUrl("http://127.0.0.1:3001/home", headers({ host: "elsewhere" })), "http://127.0.0.1:3001/home")
  assert.equal(publicUrl("/home", headers({})), "/home")
})
