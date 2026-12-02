// What the services return, as the screens use it (services/agenthub/main.py AgentOut, ...).

export type Agent = {
  id: string
  name: string
  description: string
  origin: "platform" | "studio" | "external"
  role: "home" | "room" | "external" | null
  space: string | null
  url: string | null
  skills: string[]
  owned_devices: string[]
  provided_fields: string[]
  permissions: string[]
  removed: boolean
  connected: boolean
  connection_id: string | null
  created_at: string
  created_by: string | null
  creator_name: string | null
  shared: boolean
  mine: boolean
  stars: number
  starred: boolean
  installs: number
  /** where it answers, when the Hub stores them apart from `url` (docs/evening-scenario.md §6) */
  card_url?: string | null
  /** what it can do: the skills of its A2A Agent Card (the 기능 tab) */
  abilities?: { name: string; description: string; examples: string[]; photos: boolean }[]
  a2a_url?: string | null
  /** values the agent needs per install, asked when connecting */
  settings_schema?: SettingField[] | null
  /** before a connection exists: what the person already gave (a Google account connected first) */
  settings_status?: SettingsStatus | null
}

/** An agent the person attached to the home by its address (Hub GET /home/custom-agents): the home keeps it. */
export type CustomAgent = {
  id: string
  name: string
  description: string
  skills: { name: string; description: string; examples: string[] }[]
  card_url: string
  a2a_url: string
  attached_at: string
}

/** A value an agent needs per install (Hub agent `settings_schema`): typed in, or a Google account by OAuth. */
export type SettingField = {
  name: string
  label: string
  type: "text" | "secret" | "oauth"
  provider?: "google"
  required: boolean
  help?: string
}

/** What the Hub reports of saved settings, per field: saved or not, the Google account. Secrets never come back. */
export type SettingsStatus = Record<string, { saved?: boolean; email?: string | null } | boolean | string | null>

/** Hub GET /connections */
export type Connection = {
  id: string
  agent_id: string
  space: string | null
  permissions: string[]
  active: boolean
  created_at: string
  settings_status?: SettingsStatus | null
}

export type Device = {
  entity: string
  space: string
  owner: string
  /** devices.yaml `kind` (light, light_scene, ac_temperature ...), when the Gateway gives it. */
  kind?: string | null
  state: string
  attributes: {
    friendly_name?: string
    /** input_select: the option names */
    options?: string[]
    /** input_number: the range, step and unit */
    min?: number
    max?: number
    step?: number
    unit_of_measurement?: string
  }
  last_changed?: string
}

export type Space = { id: string; devices: { entity: string; kind: string | null; owner: string | null }[] }

export type Me = { id: string; name: string; role: string; member: boolean }

export type AgentStatus = { id: string; online: boolean }

export type FlowEvent = {
  ts: string
  agent: string
  dir: "in" | "out" | "out-result" | "out-error" | "exec" | "rule"
  /** the peer; "user" is the person (proposals and their answers) */
  to?: string
  from?: string
  type?: string
  request_id?: string
  on_behalf_of?: string
  action?: { device?: string | null; command?: string | null; value?: unknown; macro?: string | null }
  /** names of the context fields it carried (never their values) */
  fields?: string[]
  accepted?: boolean
  reason_code?: string
  message?: string
}

export type Flow = {
  flow: string
  requester: string | null
  entry: string | null
  action: FlowEvent["action"] | null
  accepted: boolean | null
  reason_code: string | null
  ended_at: string
  agents: string[]
}

// The evening scenario and the person's conversation with the agents (docs/evening-scenario.md §5.1).

/** Hub GET /scenarios/evening, and the answer to POST /scenarios/evening/(next|play|reset). */
export type ScenarioState = {
  id: "evening"
  run: string | null
  status: "idle" | "running" | "waiting" | "done" | "failed"
  /** the scenario's clock, "19:35" */
  clock: string
  day: 1 | 2
  speed: number
  updated_at: string
  /** scene id */
  current: string | null
  waiting: { inbox_id: string; agent: string; title: string } | null
  /** workout, diet, health */
  agents: { id: string; connected: boolean; ready: boolean }[]
  scenes: Scene[]
}

export type Scene = {
  id: string
  at: string
  day: 1 | 2
  title: string
  summary: string
  status: "pending" | "running" | "waiting" | "done" | "failed"
  /** Collector flow ids */
  flows: string[]
  agents: string[]
  /** entity ids */
  devices: string[]
}

/** Hub GET /inbox (oldest first), and the answer to POST /inbox/{id}/(accept|decline). */
export type InboxItem = {
  id: string
  ts: string
  run: string | null
  clock: string | null
  /** agent id */
  from: string
  text: string
  request_id: string | null
  proposal?: Proposal
}

export type Proposal = {
  proposal_id: string
  title: string
  steps: string[]
  status: "pending" | "accepted" | "declined" | "expired"
  decided_by: string | null
  decided_at: string | null
  result: { accepted: boolean; reason_code: string; message: string } | null
}

/** Hub POST /agents/{id}/chat. For root the Hub may route the message to another agent it finds in
 * the catalog (connecting it first, without device permissions) and says who answered. */
export type ChatReply = {
  reply: string
  state?: string | null
  agent_id?: string | null
  agent_name?: string | null
  routed?: boolean
  reason?: string | null
  connected?: { id: string; name: string; permissions: string[] }[]
  /** the A2A path the answer took: Hub catalog, connect, SendMessage, the agent's own queries */
  trace?: TraceStep[]
  /** the agents LG Home Agent asked over A2A: their answers come first, then LG Home Agent's own (`reply`) */
  consulted?: { agent_id: string; agent_name: string; reply: string; state?: string | null }[]
}

/** One step of a routed chat (labels only, never a value). */
export type TraceStep = { from: string; to: string; kind: string; label: string }

/** Hub POST /agents/root/route: who LG Home Agent will ask, before anything is sent. */
export type ChatRoute = { agent_id: string; agent_name?: string | null; reason?: string | null; will_connect?: boolean }
