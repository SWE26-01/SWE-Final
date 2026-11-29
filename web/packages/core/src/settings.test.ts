// npm test: per-install settings before connecting an agent.
import assert from "node:assert/strict"
import { test } from "node:test"

import { fieldStatus, isGoogleSignIn, missingSettings, typedSettings } from "./settings.ts"
import type { SettingField } from "./types.ts"

const schema: SettingField[] = [
  { name: "calendar", label: "캘린더 이름", type: "text", required: true },
  { name: "api_key", label: "API 키", type: "secret", required: true },
  { name: "note", label: "메모", type: "text", required: false },
  { name: "google", label: "Google 계정", type: "oauth", provider: "google", required: true },
]

test("required text, secret and Google account block connecting until given", () => {
  assert.deepEqual(missingSettings(schema, {}).map((f) => f.name), ["calendar", "api_key", "google"])
  assert.deepEqual(missingSettings(schema, { calendar: "가족", api_key: "  " }).map((f) => f.name), ["api_key", "google"])
  assert.deepEqual(missingSettings(schema, { calendar: "가족", api_key: "k" }, { google: { saved: true, email: "a@b.com" } }), [])
  assert.deepEqual(missingSettings(null, {}), [])
})

test("the Hub's status reads as saved or not, with the Google account", () => {
  assert.deepEqual(fieldStatus({ google: { saved: true, email: "me@gmail.com" } }, "google"), { saved: true, email: "me@gmail.com" })
  assert.deepEqual(fieldStatus({ api_key: true }, "api_key"), { saved: true, email: null })
  assert.deepEqual(fieldStatus({ api_key: "saved" }, "api_key"), { saved: true, email: null })
  assert.deepEqual(fieldStatus({ api_key: { saved: false } }, "api_key"), { saved: false, email: null })
  assert.deepEqual(fieldStatus(null, "api_key"), { saved: false, email: null })
})

test("only typed values are sent, and only Google's sign-in page is followed", () => {
  assert.deepEqual(typedSettings({ a: "x", b: "", c: "  " }), { a: "x" })
  assert.equal(isGoogleSignIn("https://accounts.google.com/o/oauth2/v2/auth?client_id=x"), true)
  assert.equal(isGoogleSignIn("https://evil.example/accounts.google.com/"), false)
  assert.equal(isGoogleSignIn("javascript:alert(1)"), false)
  assert.equal(isGoogleSignIn(undefined), false)
})
