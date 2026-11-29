"use client"

// The evening scenario at a glance: the clock (moving between scenes at the scenario's speed), the
// current scene and one dot per scene. Data only; app/styles.css (.scene-strip …) gives the look.
import { useEffect, useState } from "react"

import { SCENE_STATUS, liveClock } from "@workspace/core/scenario"
import type { ScenarioState } from "@workspace/core/types"

export function SceneStrip({ state }: { state: ScenarioState }) {
  const running = state.status === "running"
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!running) return undefined
    const timer = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(timer)
  }, [running])
  const { clock, day } = liveClock(state, now)
  const scene = state.scenes.find((s) => s.id === state.current)
  return (
    <section className="scene-strip" aria-label="저녁 시나리오" data-status={state.status}>
      <time className="scene-strip__clock">{day === 2 ? "다음 날 " : ""}{clock}</time>
      <strong className="scene-strip__title" aria-live="polite">{scene?.title ?? "저녁 시나리오 시작 전"}</strong>
      <ol className="scene-strip__dots">
        {state.scenes.map((s) => (
          <li key={s.id} data-status={s.status} data-current={s.id === state.current ? "true" : undefined} title={`${s.at} ${s.title}`}>
            <span className="sr-only">{s.at} {s.title} · {SCENE_STATUS[s.status]}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}
