// npm test: the evening scenario's clock as the screens show it.
import assert from "node:assert/strict"
import { test } from "node:test"

import { clockAt, liveClock, minuteOf, nextScene, sceneTime } from "./scenario.ts"
import type { ScenarioState, Scene } from "./types.ts"

const scene = (id: string, at: string, status: Scene["status"] = "pending", day: 1 | 2 = 1): Scene => ({
  id, at, day, title: id, summary: "", status, flows: [], agents: [], devices: [],
})
const T0 = Date.parse("2026-11-29T10:00:00.000Z")
const state = (extra: Partial<ScenarioState> = {}): ScenarioState => ({
  id: "evening",
  run: "ev0a1b2c",
  status: "running",
  clock: "19:35",
  day: 1,
  speed: 60,
  updated_at: new Date(T0).toISOString(),
  current: "plan",
  waiting: null,
  agents: [],
  scenes: [scene("meal", "19:30", "done"), scene("plan", "19:35", "running"), scene("pace", "20:00"), scene("morning", "07:00", "pending", 2)],
  ...extra,
})

test("clock strings and minutes", () => {
  assert.equal(minuteOf("19:35"), 1175)
  assert.equal(minuteOf("07:00", 2), 1860)
  assert.equal(minuteOf("25:00"), null)
  assert.equal(minuteOf("7:5"), null)
  assert.equal(minuteOf(null), null)
  assert.deepEqual(clockAt(1175), { clock: "19:35", day: 1 })
  assert.deepEqual(clockAt(1860), { clock: "07:00", day: 2 })
  assert.equal(sceneTime("07:00", 2), "다음 날 07:00")
  assert.equal(sceneTime("19:30", 1), "19:30")
})

test("the next scene is the first after the current one that has not run", () => {
  assert.equal(nextScene(state())?.id, "pace")
  assert.equal(nextScene({ current: null, scenes: [scene("meal", "19:30"), scene("plan", "19:35")] })?.id, "meal")
  assert.equal(nextScene({ current: "morning", scenes: [scene("morning", "07:00", "done", 2)] }), null)
})

test("while a scene runs the clock moves at the scenario's speed, up to the next scene", () => {
  assert.deepEqual(liveClock(state(), T0), { clock: "19:35", day: 1 })
  assert.deepEqual(liveClock(state(), T0 + 10_000), { clock: "19:45", day: 1 }) // 10 s x 60
  assert.deepEqual(liveClock(state(), T0 + 3_600_000), { clock: "20:00", day: 1 }) // stops at "pace"
  assert.deepEqual(liveClock(state(), T0 - 5_000), { clock: "19:35", day: 1 }) // the Hub's clock is ahead of ours
  assert.deepEqual(liveClock(state({ status: "waiting" }), T0 + 10_000), { clock: "19:35", day: 1 })
  assert.deepEqual(liveClock(state({ speed: 0 }), T0 + 10_000), { clock: "19:35", day: 1 })
  const night = state({ clock: "22:30", current: "bedtime", scenes: [scene("bedtime", "22:30", "running"), scene("morning", "07:00", "pending", 2)] })
  assert.deepEqual(liveClock(night, T0 + 120_000), { clock: "00:30", day: 2 }) // past midnight
  const last = state({ clock: "07:00", day: 2, current: "morning", scenes: [scene("morning", "07:00", "running", 2)] })
  assert.deepEqual(liveClock(last, T0 + 120_000), { clock: "07:00", day: 2 })
})
