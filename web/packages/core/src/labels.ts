// Plain-language names for what the services return as ids and codes.
// Device names come live from the Gateway (devices.yaml `name`); these are the rest.
import type { Agent, Device } from "./types.ts"

/** Pinned above every conversation with the health, diet and workout agents. */
export const MEDICAL_NOTE = "가상 시나리오예요. 건강 안내는 참고용이고 진단·약 조절은 의료진과 상의하세요."

export const SPACES: Record<string, string> = {
  living_room: "거실",
  bedroom: "침실",
  // The home's spaces before 2026-11-29, for agents made then.
  my_room: "내 방",
  protected_room: "보호 방",
  kitchen: "주방",
}

/** The fields agents share: conclusions only, never raw records (docs/evening-scenario.md §3). */
export const FIELDS: Record<string, string> = {
  meal_balance: "식사 균형",
  minutes_since_meal: "식사 후 지난 시간",
  glucose_trend: "혈당 흐름",
  heart_rate_zone: "심박 구간",
  body_state: "몸 상태",
  stress: "스트레스",
  plan_today: "오늘 운동 계획",
  session_state: "운동 진행 상태",
  // Fields of the agents removed on 2026-11-29, for older records.
  meeting_app_active: "회의 중인지",
  pc_state: "PC 상태",
  presence: "집에 있는지",
}

export const ROLES: Record<string, string> = { home: "Home Agent", room: "Room Agent", external: "External Agent" }
export const ORIGINS: Record<string, string> = { platform: "기본 에이전트", studio: "Studio에서 만듦", external: "외부 에이전트" }

export const SKILLS: Record<string, string> = {
  meeting_mode: "회의 모드",
  sleep_mode: "수면 모드",
  energy_saving: "절전",
  location_aware: "외출·귀가 자동화",
  temperature_monitoring: "온도 감시",
  "device.control": "기기 제어",
  "home.energy_saving": "집 전체 절전",
  "context.subscribe": "상태 구독",
  "context.query": "상태 조회",
}

/** Agents by the names people use for them (the home's, the evening's and the catalog's open-source ones); others keep their card name. */
export const HOME_NAMES: Record<string, string> = {
  root: "LG Home Agent",
  workout: "운동 에이전트",
  diet: "식단 에이전트",
  health: "건강 에이전트",
  "google-calendar": "캘린더 에이전트",
  "google-calendar-agent": "캘린더 에이전트",
  "n8n-agent": "워크플로 에이전트",
  "documentation-agent": "문서 검색 에이전트",
  "mock-agent": "테스트 에이전트",
  browser: "브라우저 에이전트",
  n8n: "워크플로 에이전트",
  documentation: "문서 검색 에이전트",
  mock: "테스트 에이전트",
  user: "나", // the person, in Collector events (to/from "user")
  hub: "허브", // the Hub, in a routed chat's trace
  // Agents removed on 2026-11-29: older Collector history still names them.
  room1: "내 방 에이전트",
  room2: "보호 방 에이전트",
  kitchen: "주방 에이전트",
  desktop: "PC",
  smartphone: "스마트폰",
}
export const displayName = (a: Pick<Agent, "id" | "name">) => HOME_NAMES[a.id] ?? a.name
export const nameOf = (id: string | null | undefined, agents?: Agent[] | null) =>
  !id ? "?" : HOME_NAMES[id] ?? agents?.find((a) => a.id === id)?.name ?? id

/** A partner's inbox event appears as a collaboration status in the home conversation. */
export function collaborationStatus(sender: string, agents?: Agent[] | null): string | null {
  if (sender === "root" || sender === "user") return null
  const name = nameOf(sender, agents)
  const last = name.charCodeAt(name.length - 1)
  const particle = last >= 0xac00 && last <= 0xd7a3 && (last - 0xac00) % 28 !== 0 ? "과" : "와"
  return `${name}${particle} 대화 중…`
}

const REASONS: Record<string, string> = {
  OWNERSHIP_CONFLICT: "기기마다 주인은 하나예요",
  ALREADY_CONNECTED: "이미 연결되어 있어요",
  ALREADY_REVOKED: "이미 해제된 연결이에요",
  NOT_REQUESTED: "에이전트가 요청하지 않은 권한이에요",
  UNKNOWN_AGENT: "그런 에이전트가 없어요",
  UNKNOWN_DEVICE: "집에 없는 기기예요",
  INVALID_CARD: "Agent Card를 읽을 수 없어요",
  AGENT_EXISTS: "이미 등록된 에이전트예요",
  HOST_NOT_ALLOWED: "Agent Hub가 아직 받지 않는 주소예요",
  CARD_UNAVAILABLE: "에이전트가 응답하지 않아요",
  PLATFORM_AGENT: "기본 에이전트는 삭제할 수 없고 연결만 해제할 수 있어요",
  NOT_READY: "아직 승인할 수 있는 상태가 아니에요",
  NOT_ASKING: "Studio가 질문하고 있지 않아요",
  HARNESS: "안전 검사를 통과하지 못했어요",
  HUB: "Agent Cloud에 등록하지 못했어요",
  UNKNOWN_SPACE: "그런 공간이 없어요",
  EMPTY: "만들고 싶은 에이전트를 적어 주세요",
  SERVICE_DOWN: "서비스에 연결할 수 없어요",
  NO_TOKEN: "화면 서버에 토큰이 설정되지 않았어요 (.env)",
  NOT_ALLOWED: "화면에서 쓸 수 없는 요청이에요",
  LOGIN_REQUIRED: "로그인이 필요해요",
  BAD_LOGIN: "아이디나 비밀번호가 맞지 않아요",
  USERNAME_TAKEN: "이미 쓰고 있는 아이디예요",
  NOT_CREATOR: "만든 사람만 바꿀 수 있어요",
  ACCOUNT_ONLY: "계정으로 로그인해야 별을 줄 수 있어요",
  NOT_CONNECTED: "먼저 우리 집에 연결해야 해요",
  NOT_A_ROUTINE: "실행할 루틴이 없는 에이전트예요",
  CHAT_UNAVAILABLE: "이 에이전트와는 화면에서 대화할 수 없어요",
  AGENT_UNREACHABLE: "에이전트가 답하지 않아요. 막 연결했다면 잠시 뒤 다시 보내 보세요",
  ALREADY_DECIDED: "이미 답한 제안이에요",
  PROPOSAL_EXPIRED: "시간이 지나 만료된 제안이에요",
  SCENARIO_BUSY: "장면이 아직 진행 중이에요. 끝나면 다시 눌러 주세요",
  WAITING_FOR_USER: "폰에서 제안에 답하면 이어서 진행해요",
}

/** One line for an error detail ({reason_code, message, owners ...}). */
export function reasonText(detail: any): string {
  if (!detail) return "알 수 없는 오류"
  const base = REASONS[detail.reason_code as string]
  if (detail.reason_code === "OWNERSHIP_CONFLICT" && detail.owners) {
    const holders = [...new Set(Object.values(detail.owners as Record<string, string>))].join(", ")
    return `${base}. 먼저 ${holders} 연결을 해제하세요.`
  }
  if (base) return detail.message && detail.reason_code !== "NO_TOKEN" ? `${base} (${detail.message})` : base
  return detail.message || String(detail.detail || "알 수 없는 오류")
}

/** What each kind of device is (devices.yaml `kind`). */
export const KINDS: Record<string, string> = {
  light: "조명",
  light_scene: "조명 장면",
  tv: "TV",
  tv_content: "TV 콘텐츠",
  playback_speed: "재생 속도",
  music: "음악",
  announcement: "안내 방송",
  ac: "에어컨",
  ac_temperature: "에어컨 온도",
  sleep_mode: "수면 모드",
}

// Entity names end in their kind (input_select.living_tv_speed -> playback_speed); longest first.
const KIND_SUFFIXES: [string, string][] = [
  ["light_scene", "light_scene"],
  ["tv_content", "tv_content"],
  ["tv_speed", "playback_speed"],
  ["ac_temperature", "ac_temperature"],
  ["sleep_mode", "sleep_mode"],
  ["announcement", "announcement"],
  ["music", "music"],
  ["light_mode", "light_mode"], // kinds of the home before 2026-11-29
  ["tv_muted", "tv_muted"],
  ["light", "light"],
  ["tv", "tv"],
]

/** The device kind: the Gateway's `kind` when `devices` has it, else from the entity id. */
export function kindOf(entity = "", devices?: readonly Pick<Device, "entity" | "kind">[] | null): string {
  const known = devices?.find((d) => d.entity === entity)?.kind
  if (known) return known
  const name = entity.split(".").pop() ?? ""
  for (const [suffix, kind] of KIND_SUFFIXES) if (name.endsWith(suffix)) return kind
  if (name.endsWith("_ac")) return "ac"
  if (name.endsWith("occupied")) return "occupancy"
  return "device"
}

/** A device's kind, preferring the Gateway's. */
export const deviceKind = (d: Pick<Device, "entity" | "kind">) => d.kind || kindOf(d.entity)

// Entity names start with their space: living_* -> living_room, bedroom_* -> bedroom.
const SPACE_PREFIXES: Record<string, string> = { living: "living_room", bedroom: "bedroom" }

export const spaceName = (id?: string | null): string => (id && SPACES[id]) ?? id ?? ""

/** Where a device is: the Gateway's `space`, else from its id. */
export function spaceOf(entity: string, devices?: readonly Pick<Device, "entity" | "space">[] | null): string | null {
  return devices?.find((d) => d.entity === entity)?.space ?? SPACE_PREFIXES[(entity.split(".").pop() ?? "").split("_")[0] ?? ""] ?? null
}

/** A device's name: the Gateway's (devices.yaml `name`), else from its id (input_select.living_music -> "거실 음악"). */
export function deviceName(entity: string, devices?: Device[] | null): string {
  const named = devices?.find((d) => d.entity === entity)?.attributes?.friendly_name
  if (named) return named
  const space = spaceOf(entity)
  const kind = KINDS[kindOf(entity)]
  return space && kind ? `${spaceName(space)} ${kind}` : entity
}

/** "device:<entity>" owns it, "request:<entity>" asks the LG Home Agent for it, "context:<agent>.<field>" reads it. */
export function permission(p: string, devices?: Device[] | null) {
  if (p.startsWith("request:")) {
    const id = p.slice(8)
    return { kind: "request", id, label: deviceName(id, devices), detail: `${HOME_NAMES.root}에게 제어 요청` }
  }
  if (p.startsWith("device:")) {
    const id = p.slice(7)
    return { kind: "device", id, label: deviceName(id, devices), detail: "기기 제어" }
  }
  const [agent, field] = p.slice(8).split(".")
  return { kind: "context", id: p, label: (field && FIELDS[field]) ?? field ?? p, detail: `${nameOf(agent)}의 상태 읽기` }
}

/** The options of an input_select in words, by kind (devices.yaml `options`). */
export const OPTIONS: Record<string, Record<string, string>> = {
  light_scene: { normal: "기본", bright: "밝게", soft: "은은하게", indirect: "간접 조명" },
  tv_content: { none: "없음", walking: "걷기 영상", stretching: "스트레칭 영상", breathing: "호흡 가이드" },
  playback_speed: { normal: "보통 속도", slow: "느리게", slower: "더 느리게" },
  music: { silent: "꺼짐", upbeat: "신나는 음악", moderate: "중간 템포", calm: "잔잔한 음악" },
  announcement: { none: "없음", meal_warning: "식사 주의 안내", workout_start: "운동 시작 안내", bedtime: "취침 안내", morning_tip: "아침 식단 안내" },
  light_mode: { normal: "일반", meeting: "회의", eco: "절전" },
}
// The option that means nothing is going on (shown as not active).
const RESTING: Record<string, string> = { light_scene: "normal", tv_content: "none", playback_speed: "normal", music: "silent", announcement: "none", light_mode: "normal" }
const UNITS: Record<string, string> = { ac_temperature: "°C" }
const BINARY: Record<string, [string, string]> = { occupancy: ["사람 있음", "비어 있음"], tv_muted: ["음소거", "소리 켬"] }

/** "26.0" -> "26°C", "25.5" -> "25.5°C". */
function numberText(value: string, unit = "") {
  const n = Number(value)
  return value.trim() !== "" && Number.isFinite(n) ? `${Math.round(n * 10) / 10}${unit}` : value
}

/** A device's state in words, by what it is: "켜짐", "밝게", "26°C". `on` marks it as doing something. */
export function stateOf(kind: string | null | undefined, state: string | null | undefined, attributes?: Device["attributes"] | null) {
  if (state === undefined || state === null || state === "" || state === "unknown" || state === "unavailable") return { text: "알 수 없음", on: false }
  const options = kind ? OPTIONS[kind] : undefined
  if (kind && options) return { text: options[state] ?? state, on: state !== RESTING[kind] }
  const unit = attributes?.unit_of_measurement ?? (kind ? UNITS[kind] : undefined)
  if (unit !== undefined || attributes?.min !== undefined) return { text: numberText(state, unit), on: false }
  const [yes, no] = BINARY[kind ?? ""] ?? ["켜짐", "꺼짐"]
  if (state === "on") return { text: yes, on: true }
  if (state === "off") return { text: no, on: false }
  return { text: state, on: false }
}

export function stateText(device?: { state?: string | null; entity?: string; kind?: string | null; attributes?: Device["attributes"] } | null): string {
  if (!device?.state) return ""
  return stateOf(device.kind || (device.entity ? kindOf(device.entity) : null), device.state, device.attributes).text
}

/** What an input_select or input_number accepts, in words: "기본 · 밝게 · …", "18~28°C, 0.5씩". */
export function valuesText(kind: string | null | undefined, attributes?: Device["attributes"] | null): string {
  if (attributes?.options?.length) return attributes.options.map((o) => stateOf(kind, o, attributes).text).join(" · ")
  if (attributes?.min !== undefined && attributes?.max !== undefined) {
    const unit = attributes.unit_of_measurement ?? (kind ? UNITS[kind] : undefined) ?? ""
    return `${numberText(String(attributes.min))}~${numberText(String(attributes.max), unit)}${attributes.step ? `, ${attributes.step}씩` : ""}`
  }
  return ""
}

/** Routine agents ask the LG Home Agent at a time of day (request:<entity> permissions). */
export const isRoutine = (a: Agent) => a.origin === "studio" && a.permissions.some((p) => p.startsWith("request:"))

/** Short note under an agent's name: where it works and what it is. */
export function agentNote(a: Agent): string {
  if (isRoutine(a)) return `${a.space ? `${spaceName(a.space)} · ` : ""}루틴 에이전트`
  if (a.origin === "studio" && a.role === "external" && !a.owned_devices?.length) return "대화형 에이전트"
  return [a.space ? spaceName(a.space) : null, (a.role && ROLES[a.role]) ?? (a.origin === "external" ? "External" : null)].filter(Boolean).join(" · ")
}

const ACTIONS: Record<string, string> = {
  register: "등록됨", connect: "연결됨", disconnect: "연결 해제", remove: "삭제됨", discover: "Agent Card로 등록",
  refresh: "카드 새로 읽음", share: "카탈로그에 공유", unshare: "공유 중지", signup: "가입", run: "루틴 실행", handover: "기기 넘김",
}
export const actionText = (a: string) => ACTIONS[a] ?? a

/** "@alice · 앨리스" or who made it, for an agent's card. */
export const makerText = (a: Agent): string =>
  a.origin === "platform" ? "우리 집 기본 에이전트" : a.created_by ? `@${a.created_by}${a.creator_name ? ` · ${a.creator_name}` : ""}` : "외부 에이전트"

export const dateText = (iso?: string | null) => (iso ? iso.slice(0, 10) : "")

/** "19:36", in the viewer's time zone. */
export function clockText(iso?: string | null) {
  const at = iso ? new Date(iso) : null
  if (!at || Number.isNaN(at.getTime())) return ""
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`
}

/** 1234 -> "1.2k" */
export const countText = (n?: number) => ((n ?? 0) >= 1000 ? `${((n ?? 0) / 1000).toFixed(1)}k` : String(n ?? 0))

const CODES: Record<string, string> = {
  OK: "허용",
  PARTIAL: "일부만 허용",
  UNAUTHORIZED: "권한 없음",
  NOT_OWNER: "주인이 아님",
  SAFETY_POLICY: "안전 정책으로 거절",
  FIELD_NOT_ALLOWED: "공개되지 않은 정보",
  STALE: "오래된 정보",
  PEER_UNREACHABLE: "상대가 응답 없음",
  UNKNOWN_PEER: "상대를 모름",
  EXECUTION_FAILED: "실행 실패",
  BAD_REQUEST: "잘못된 요청",
  DECLINED: "사람이 거절함",
  EXPIRED: "제안 만료",
}
export const codeText = (c?: string | null) => (c && CODES[c]) ?? c ?? ""

/** A2A message types (spec/home-a2a.md §3) in words. */
const TYPES: Record<string, string> = {
  "device.control": "기기 요청",
  "context.update": "상태 알림",
  "context.query": "상태 묻기",
  "context.subscribe": "상태 구독",
  "context.unsubscribe": "구독 해제",
  "user.proposal": "제안",
  "user.decision": "사람의 답",
}
export const typeText = (t?: string | null) => (t && TYPES[t]) ?? t ?? ""

export function timeAgo(iso?: string | null) {
  if (!iso) return ""
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000)
  if (s < 60) return "방금"
  if (s < 3600) return `${Math.floor(s / 60)}분 전`
  if (s < 86400) return `${Math.floor(s / 3600)}시간 전`
  return `${Math.floor(s / 86400)}일 전`
}

const COMMANDS: Record<string, string> = { TURN_ON: "켜기", TURN_OFF: "끄기", ENERGY_SAVING: "절전" }

/** What a request did, in words: "거실 조명 장면 → 밝게", "침실 에어컨 온도 → 26°C", "침실 조명 끄기". */
export function actionLine(action: any, devices?: Device[] | null) {
  if (!action) return "상태 공유"
  if (action.macro === "energy_saving" || (action.command === "ENERGY_SAVING" && !action.device)) return "집 전체 절전"
  const name = action.device ? deviceName(action.device, devices) : ""
  if (action.command === "SET") {
    const attributes = devices?.find((d) => d.entity === action.device)?.attributes
    return `${name} → ${stateOf(kindOf(action.device, devices), String(action.value), attributes).text}`
  }
  return `${name} ${COMMANDS[action.command] ?? action.command ?? ""}`.trim()
}
