"use client"

// Live data for the showcase, through its own read-only proxy (app/api): the evening scenario and the
// home's devices every 1.5 s, the agents every 5 s. Without a login session (401) the page keeps its
// static look and asks again every 10 s, so logging in on the phone frame (same host) turns it live.
// A Hub without the scenario yet (404) leaves the scene strip and the agent cards static.
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react"

import { useApi } from "@workspace/core/api"
import { deviceKind, nameOf, stateOf } from "@workspace/core/labels"
import type { Agent, AgentStatus, Device, ScenarioState } from "@workspace/core/types"

import { AgentHub, type LiveAgent } from "@/components/agent-hub"
import { FloorPlan, type RoomsLive } from "@/components/floor-plan"
import { SceneStrip } from "@/components/scene-strip"

type Live = { scenario: ScenarioState | null; rooms: RoomsLive | null; agents: LiveAgent[] | null }

const LiveContext = createContext<Live>({ scenario: null, rooms: null, agents: null })

const EVENING: { id: string; icon: LiveAgent["icon"] }[] = [
  { id: "workout", icon: "fitness" },
  { id: "diet", icon: "diet" },
  { id: "health", icon: "health" },
]

/** The living room's and bedroom's devices by kind, in words. */
function roomsOf(devices: Device[] | null): RoomsLive | null {
  if (!devices?.length) return null
  const rooms: RoomsLive = {}
  for (const d of devices) {
    if (d.space !== "living_room" && d.space !== "bedroom") continue
    const kind = deviceKind(d)
    const words = stateOf(kind, d.state, d.attributes)
    rooms[d.space] = { ...rooms[d.space], [kind]: { state: d.state, text: words.text, on: words.on } }
  }
  return rooms
}

export function LiveProvider({ children }: { children: ReactNode }) {
  // Signed out (401): every 10 s instead of every 1.5 s; a 401 never sends this page to a login page.
  const [out, setOut] = useState(false)
  const every = (ms: number) => ({ redirect: false, interval: out ? 10_000 : ms })
  const scenario = useApi<ScenarioState>("hub/scenarios/evening", every(1500))
  const devices = useApi<Device[]>("gateway/devices", every(1500))
  const agents = useApi<Agent[]>("hub/agents", every(5000))
  const statuses = useApi<AgentStatus[]>("collector/agents", every(5000))
  const signedOut = [scenario, devices, agents, statuses].some((q) => q.error?.status === 401)
  useEffect(() => setOut(signedOut), [signedOut])
  const state = scenario.data

  const value = useMemo<Live>(() => {
    const online = Object.fromEntries((statuses.data ?? []).map((s) => [s.id, s.online]))
    const scene = state?.scenes.find((s) => s.id === state.current)
    return {
      scenario: state ?? null,
      rooms: roomsOf(devices.data),
      agents: state
        ? EVENING.map(({ id, icon }) => ({
            id,
            icon,
            label: nameOf(id, agents.data).replace(/ /g, ""),
            online: online[id] ?? state.agents.find((a) => a.id === id)?.ready ?? false,
            active: Boolean(scene?.agents.includes(id)),
          }))
        : null,
    }
  }, [state, devices.data, agents.data, statuses.data])

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>
}

export const useLive = () => useContext(LiveContext)

export function LiveSceneStrip() {
  const { scenario } = useLive()
  return scenario ? <SceneStrip state={scenario} /> : null
}

export function LiveAgentHub() {
  const { agents } = useLive()
  return <AgentHub agents={agents ?? undefined} />
}

export function LiveFloorPlan() {
  const { rooms } = useLive()
  return <FloorPlan rooms={rooms ?? undefined} />
}
