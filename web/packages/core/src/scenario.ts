// The evening scenario's clock and words (docs/evening-scenario.md §4), for Agent Cloud and the phone app.
import type { FlowEvent, ScenarioState, Scene } from "./types.ts"

/**
 * One line of a scene's picture: `from` sent `to` messages of these `types` (or ran `exec` on a device
 * in room `to`), `count` of them, and the first refusal's reason code. Built from the Collector's
 * events; what the messages said is never part of it.
 */
export type FlowEdge = { from: string; to: string; types: string[]; count: number; refused: string | null }

/** Who talked to whom in a scene ("user" is the person), and which rooms' devices ran, from its Collector events. */
export function flowEdges(events: FlowEvent[], roomOf: (entity: string) => string | null): FlowEdge[] {
  const edges = new Map<string, FlowEdge & { sent: number; got: number }>()
  const add = (from: string | undefined, to: string | undefined, type: string, how: "sent" | "got" | "result", refused: string | null) => {
    if (!from || !to || from === to) return
    const key = `${from}>${to}`
    const edge = edges.get(key) ?? { from, to, types: [], count: 0, refused: null, sent: 0, got: 0 }
    if (!edge.types.includes(type)) edge.types.push(type)
    if (how === "sent") edge.sent += 1
    if (how === "got") edge.got += 1
    edge.count = Math.max(edge.sent, edge.got, 1)
    edge.refused ??= refused
    edges.set(key, edge)
  }
  for (const e of events) {
    const refused = e.accepted === false ? e.reason_code || "REFUSED" : null
    const type = e.type || "message"
    if (e.dir === "out") add(e.agent, e.to, type, "sent", null)
    else if (e.dir === "in") add(e.from, e.agent, type, "got", refused)
    else if (e.dir === "out-result") add(e.agent, e.to, type, "result", refused)
    else if (e.dir === "out-error") add(e.agent, e.to, type, "result", e.reason_code || "PEER_UNREACHABLE")
    else if (e.dir === "exec" && e.action?.device) add(e.agent, roomOf(e.action.device) ?? undefined, "exec", "sent", refused)
  }
  return [...edges.values()].map(({ sent: _sent, got: _got, ...edge }) => edge)
}

/** Scene titles to show before the Hub's scenario runner answers; once it does, its own titles are used. */
export const SCENE_TITLES: { id: string; at: string; day: 1 | 2; title: string }[] = [
  { id: "meal", at: "19:30", day: 1, title: "탄수화물 위주 저녁, 식단 에이전트의 알림" },
  { id: "plan", at: "19:35", day: 1, title: "운동 에이전트가 오늘 운동을 바꿔 제안" },
  { id: "pace", at: "20:00", day: 1, title: "심박이 높아 걷는 속도를 늦춰요" },
  { id: "stretch", at: "20:10", day: 1, title: "걷기를 마치고 스트레칭" },
  { id: "relax", at: "21:30", day: 1, title: "스트레스가 높아 호흡 가이드 제안" },
  { id: "bedtime", at: "22:30", day: 1, title: "취침 준비" },
  { id: "morning", at: "07:00", day: 2, title: "다음 날 아침, 방송 대신 메시지" },
]

export const SCENARIO_STATUS: Record<ScenarioState["status"], string> = {
  idle: "준비",
  running: "진행 중",
  waiting: "수락 대기",
  done: "끝남",
  failed: "멈춤",
}

export const SCENE_STATUS: Record<Scene["status"], string> = {
  pending: "아직",
  running: "진행 중",
  waiting: "수락 대기",
  done: "끝남",
  failed: "실패",
}

/** "다음 날 07:00" or "19:35". */
export const sceneTime = (at: string, day: number) => (day === 2 ? `다음 날 ${at}` : at)

/** Minutes from the first evening's midnight: ("19:35", 1) -> 1175, ("07:00", 2) -> 1860. */
export function minuteOf(clock: string | null | undefined, day = 1): number | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(clock ?? "")
  if (!m) return null
  const hours = Number(m[1])
  const minutes = Number(m[2])
  if (hours > 23 || minutes > 59) return null
  return (day - 1) * 1440 + hours * 60 + minutes
}

/** Back from minutes: 1860 -> {clock: "07:00", day: 2}. */
export function clockAt(minutes: number): { clock: string; day: 1 | 2 } {
  const whole = Math.max(0, Math.floor(minutes))
  const inDay = whole % 1440
  const clock = `${String(Math.floor(inDay / 60)).padStart(2, "0")}:${String(inDay % 60).padStart(2, "0")}`
  return { clock, day: whole >= 1440 ? 2 : 1 }
}

/** The first scene after the current one that has not run yet. */
export function nextScene(state: Pick<ScenarioState, "current" | "scenes">): Scene | null {
  const at = state.scenes.findIndex((s) => s.id === state.current)
  return state.scenes.slice(at + 1).find((s) => s.status === "pending") ?? null
}

/**
 * The clock to show at `now`. While a scene runs, the Hub's clock (as of `updated_at`) moves on
 * `speed` times faster than real time, but never past the next scene: the Hub sets the clock there itself.
 */
export function liveClock(state: ScenarioState, now = Date.now()): { clock: string; day: 1 | 2 } {
  const as = { clock: state.clock, day: state.day }
  const base = minuteOf(state.clock, state.day)
  const since = Date.parse(state.updated_at)
  if (state.status !== "running" || base === null || !(state.speed > 0) || Number.isNaN(since)) return as
  const next = nextScene(state)
  const cap = next ? minuteOf(next.at, next.day) : null
  if (cap === null || cap <= base) return as
  return clockAt(Math.min(base + (Math.max(0, now - since) / 60_000) * state.speed, cap))
}
