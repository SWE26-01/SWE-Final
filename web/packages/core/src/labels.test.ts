// npm test (Node's runner, TypeScript stripped): what people read for ids, states and codes.
import assert from "node:assert/strict"
import { test } from "node:test"

import {
  MEDICAL_NOTE, actionLine, clockText, collaborationStatus, codeText, deviceName, displayName, kindOf, nameOf, permission, spaceName, spaceOf, stateOf,
  stateText, typeText, valuesText,
} from "./labels.ts"
import type { Agent, Device } from "./types.ts"

const device = (entity: string, state: string, extra: Partial<Device> = {}): Device => ({
  entity,
  space: entity.includes("bedroom") ? "bedroom" : "living_room",
  owner: "root",
  state,
  attributes: {},
  ...extra,
})

test("device kinds come from the Gateway first, else from the entity id", () => {
  assert.equal(kindOf("input_boolean.living_light"), "light")
  assert.equal(kindOf("input_select.living_light_scene"), "light_scene")
  assert.equal(kindOf("input_boolean.living_tv"), "tv")
  assert.equal(kindOf("input_select.living_tv_content"), "tv_content")
  assert.equal(kindOf("input_select.living_tv_speed"), "playback_speed")
  assert.equal(kindOf("input_select.living_music"), "music")
  assert.equal(kindOf("input_select.living_announcement"), "announcement")
  assert.equal(kindOf("input_boolean.bedroom_light"), "light")
  assert.equal(kindOf("input_boolean.bedroom_ac"), "ac")
  assert.equal(kindOf("input_number.bedroom_ac_temperature"), "ac_temperature")
  assert.equal(kindOf("input_boolean.bedroom_sleep_mode"), "sleep_mode")
  assert.equal(kindOf("input_select.odd_name", [{ entity: "input_select.odd_name", kind: "music" }]), "music")
  assert.equal(kindOf("sensor.unknown"), "device")
})

test("states read as words: options by name, numbers with their unit", () => {
  assert.deepEqual(stateOf("light_scene", "bright"), { text: "밝게", on: true })
  assert.deepEqual(stateOf("light_scene", "normal"), { text: "기본", on: false })
  assert.deepEqual(stateOf("tv_content", "walking"), { text: "걷기 영상", on: true })
  assert.deepEqual(stateOf("playback_speed", "slow"), { text: "느리게", on: true })
  assert.deepEqual(stateOf("music", "silent"), { text: "꺼짐", on: false })
  assert.equal(stateOf("music", "calm").text, "잔잔한 음악")
  assert.equal(stateOf("announcement", "morning_tip").text, "아침 식단 안내")
  assert.equal(stateOf("ac_temperature", "26.0").text, "26°C")
  assert.equal(stateOf("ac_temperature", "25.5").text, "25.5°C")
  assert.equal(stateOf(null, "40", { unit_of_measurement: "%", min: 0, max: 100 }).text, "40%")
  assert.deepEqual(stateOf("light", "on"), { text: "켜짐", on: true })
  assert.deepEqual(stateOf("sleep_mode", "off"), { text: "꺼짐", on: false })
  assert.equal(stateOf("music", "disco").text, "disco") // an option added later shows as it is
  assert.equal(stateOf("light", undefined).text, "알 수 없음")
  assert.equal(stateOf("light", "unavailable").text, "알 수 없음")
  assert.equal(stateText(device("input_number.bedroom_ac_temperature", "24.0")), "24°C")
  assert.equal(stateText(device("input_select.living_tv_speed", "slower", { kind: "playback_speed" })), "더 느리게")
})

test("what a device accepts", () => {
  assert.equal(valuesText("light_scene", { options: ["normal", "bright"] }), "기본 · 밝게")
  assert.equal(valuesText("ac_temperature", { min: 18, max: 28, step: 0.5, unit_of_measurement: "°C" }), "18~28°C, 0.5씩")
  assert.equal(valuesText("light", {}), "")
})

test("requests read as what they change", () => {
  const devices = [device("input_select.living_light_scene", "normal", { attributes: { friendly_name: "거실 조명 분위기" } })]
  assert.equal(actionLine({ device: "input_select.living_light_scene", command: "SET", value: "bright" }, devices), "거실 조명 분위기 → 밝게")
  assert.equal(actionLine({ device: "input_number.bedroom_ac_temperature", command: "SET", value: 26 }), "침실 에어컨 온도 → 26°C")
  assert.equal(actionLine({ device: "input_select.living_announcement", command: "SET", value: "morning_tip" }), "거실 안내 방송 → 아침 식단 안내")
  assert.equal(actionLine({ device: "input_boolean.bedroom_light", command: "TURN_OFF" }), "침실 조명 끄기")
  assert.equal(actionLine(null), "상태 공유")
})

test("devices the Gateway does not name get a name and a room from their id", () => {
  assert.equal(deviceName("input_select.living_music"), "거실 음악")
  assert.equal(deviceName("input_boolean.bedroom_sleep_mode"), "침실 수면 모드")
  assert.equal(deviceName("input_boolean.garage_door"), "input_boolean.garage_door")
  assert.equal(spaceOf("input_number.bedroom_ac_temperature"), "bedroom")
  assert.equal(spaceOf("input_select.living_tv_speed"), "living_room")
  assert.equal(spaceOf("input_boolean.odd", [device("input_boolean.odd", "on", { space: "bedroom" })]), "bedroom")
  assert.equal(spaceOf("input_boolean.garage_door"), null)
})

test("agents, spaces, permissions and codes in Korean", () => {
  assert.equal(nameOf("root"), "LG Home Agent")
  assert.equal(nameOf("workout"), "운동 에이전트")
  assert.equal(nameOf("diet"), "식단 에이전트")
  assert.equal(nameOf("health"), "건강 에이전트")
  assert.equal(nameOf("google-calendar"), "캘린더 에이전트")
  assert.equal(nameOf("room1"), "내 방 에이전트") // removed, but still in older history
  assert.equal(nameOf("helper-ab12", [{ id: "helper-ab12", name: "My helper" } as Agent]), "My helper")
  assert.equal(nameOf(null), "?")
  assert.equal(displayName({ id: "health", name: "health" }), "건강 에이전트")
  assert.equal(displayName({ id: "weather", name: "Weather" }), "Weather")
  assert.equal(spaceName("living_room"), "거실")
  assert.equal(spaceName("bedroom"), "침실")
  assert.deepEqual(permission("request:input_select.living_music"), {
    kind: "request", id: "input_select.living_music", label: "거실 음악", detail: "LG Home Agent에게 제어 요청",
  })
  assert.deepEqual(permission("context:health.body_state"), {
    kind: "context", id: "context:health.body_state", label: "몸 상태", detail: "건강 에이전트의 상태 읽기",
  })
  assert.equal(codeText("DECLINED"), "사람이 거절함")
  assert.equal(codeText("EXPIRED"), "제안 만료")
  assert.equal(codeText("SAFETY_POLICY"), "안전 정책으로 거절")
  assert.equal(typeText("device.control"), "기기 요청")
  assert.equal(typeText("context.update"), "상태 알림")
  assert.match(MEDICAL_NOTE, /의료진/)
})

test("clock times are the viewer's hours and minutes", () => {
  assert.equal(clockText(new Date(2026, 10, 29, 19, 36, 12).toISOString()), "19:36")
  assert.equal(clockText(null), "")
  assert.equal(clockText("not a date"), "")
})

test("partner messages are named status updates while Home Agent and the person keep their own messages", () => {
  assert.equal(collaborationStatus("workout"), "운동 에이전트와 대화 중…")
  assert.equal(collaborationStatus("diet"), "식단 에이전트와 대화 중…")
  assert.equal(collaborationStatus("root"), null)
  assert.equal(collaborationStatus("user"), null)
})
