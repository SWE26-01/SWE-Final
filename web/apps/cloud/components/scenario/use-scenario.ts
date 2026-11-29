"use client"

// The evening scenario's data: the Hub's ScenarioState (and its three buttons), a ticking clock, and
// the Collector's events of one scene's flows.
import { useEffect, useState } from "react"
import { toast } from "sonner"

import { type ApiError, api, useApi } from "@workspace/core/api"
import type { FlowEvent, ScenarioState, Scene } from "@workspace/core/types"

export type ScenarioAction = "next" | "play" | "reset"

/** Whichever answer the Hub gave last (a button's answer can be newer than the last poll). */
const newer = (a: ScenarioState | null, b: ScenarioState | null) =>
  !a ? b : !b ? a : Date.parse(b.updated_at) > Date.parse(a.updated_at) ? b : a

/** Hub GET /scenarios/evening, every 1.5 s while a scene runs or waits, and POST next|play|reset. */
export function useScenario() {
  const [fast, setFast] = useState(false)
  const polled = useApi<ScenarioState>("hub/scenarios/evening", { interval: fast ? 1500 : 4000 })
  const [posted, setPosted] = useState<ScenarioState | null>(null)
  const [busy, setBusy] = useState<ScenarioAction | null>(null)
  const state = newer(polled.data, posted)
  const live = state?.status === "running" || state?.status === "waiting"
  useEffect(() => setFast(live), [live])

  const act = async (action: ScenarioAction) => {
    setBusy(action)
    try {
      // the Hub answers at once and runs the scene in the background
      setPosted(await api<ScenarioState>(`hub/scenarios/evening/${action}`, { method: "POST" }))
    } catch (err) {
      toast.error((err as ApiError).message) // 409 SCENARIO_BUSY / WAITING_FOR_USER say what to do
    } finally {
      setBusy(null)
      void polled.reload()
    }
  }
  return { state, error: state ? null : polled.error, busy, act }
}

/** Date.now(), again every `every` ms (null: stop). */
export function useNow(every: number | null) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!every) return undefined
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), every)
    return () => window.clearInterval(timer)
  }, [every])
  return now
}

/** The Collector's events of a scene's flows (GET collector/flows/{id}), again every 2 s while it runs. */
export function useSceneFlows(scene: Scene | null, live: boolean) {
  const key = (scene?.flows ?? []).join(",")
  const [result, setResult] = useState<{ key: string; events: FlowEvent[]; failed: boolean } | null>(null)
  useEffect(() => {
    if (!key) {
      setResult({ key, events: [], failed: false })
      return undefined
    }
    let stopped = false
    const load = async () => {
      const answers = await Promise.all(
        key.split(",").map((id) =>
          api<{ events: FlowEvent[] }>(`collector/flows/${encodeURIComponent(id)}`).then(
            (r) => r.events ?? [],
            (e: ApiError) => (e.status === 404 ? [] : null), // 404: nothing logged yet
          ),
        ),
      )
      if (stopped) return
      const events = answers.flatMap((a) => a ?? []).sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
      setResult({ key, events, failed: answers.some((a) => a === null) })
    }
    void load()
    const timer = live ? window.setInterval(load, 2000) : undefined
    return () => {
      stopped = true
      if (timer) window.clearInterval(timer)
    }
  }, [key, live])
  return result?.key === key ? result : null
}
