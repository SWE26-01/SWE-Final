"use client"

import { useState } from "react"

const agents = [
  { id: "coffee", label: "커피에이전트", icon: "coffee" },
  { id: "fitness", label: "운동에이전트", icon: "fitness" },
  { id: "schedule", label: "일정관리에이전트", icon: "calendar" },
] as const

const tools = ["layers", "energy", "security", "people"] as const
type IconName = (typeof agents)[number]["icon"] | (typeof tools)[number] | "diet" | "health" | "home" | "left" | "right"

/** With live data (components/live.tsx): the evening's cloud agents, whether they answer and whether the current scene is theirs. */
export type LiveAgent = { id: string; label: string; icon: "fitness" | "diet" | "health"; online: boolean; active: boolean }

function DiagramIcon({ name }: { name: IconName }) {
  const common = { fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round" as const, strokeLinejoin: "round" as const }
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" {...common}>
      {name === "coffee" && <><path d="M5 9h11v5a5 5 0 0 1-5 5h-1a5 5 0 0 1-5-5z" /><path d="M16 11h2a3 3 0 0 1 0 6h-3M8 5c-1 1-.8 2 0 3M12 4c-1 1-.8 2 0 3" /></>}
      {name === "fitness" && <><path d="M6 8v8M18 8v8M3 10v4M21 10v4M6 12h12" /><path d="M8 7v10M16 7v10" /></>}
      {name === "calendar" && <><rect x="4" y="5" width="16" height="15" rx="2" /><path d="M8 3v4M16 3v4M4 10h16" /></>}
      {name === "diet" && <><path d="M3 11h18a9 9 0 0 1-18 0Z" /><path d="M12 11V8m0 0c0-2 2-3.5 4.5-3.5 0 2-2 3.5-4.5 3.5Zm0 0c0-1.7-1.6-3-3.6-3 0 1.7 1.6 3 3.6 3Z" /></>}
      {name === "health" && <><path d="M19.5 12.6 12 20l-7.5-7.4A5 5 0 0 1 12 6a5 5 0 0 1 7.5 6.6Z" /><path d="M3.5 12.5h4l2-3 3 6 2-3h6" /></>}
      {name === "home" && <><path d="m4 11 8-7 8 7" /><path d="M6 10v10h12V10M10 20v-6h4v6" /></>}
      {name === "layers" && <><path d="m12 4 8 4-8 4-8-4z" /><path d="m4 12 8 4 8-4M4 16l8 4 8-4" /></>}
      {name === "energy" && <path d="m13 2-8 12h6l-1 8 9-13h-6z" />}
      {name === "security" && <><path d="M12 3 5 6v5c0 5 3 8 7 10 4-2 7-5 7-10V6z" /><path d="m9 12 2 2 4-4" /></>}
      {name === "people" && <><circle cx="9" cy="8" r="3" /><path d="M3 20v-2a5 5 0 0 1 10 0v2M16 11a3 3 0 0 0 0-6M15 15a5 5 0 0 1 6 5" /></>}
      {name === "left" && <path d="m15 5-7 7 7 7" />}
      {name === "right" && <path d="m9 5 7 7-7 7" />}
    </svg>
  )
}

export function AgentHub({ agents: live }: { agents?: LiveAgent[] }) {
  const cards: readonly { id: string; label: string; icon: IconName }[] = live ?? agents
  const [selectedAgent, setSelectedAgent] = useState(0)
  const move = (direction: number) => setSelectedAgent((current) => (current + direction + cards.length) % cards.length)

  return (
    <section className="agent-diagram" aria-label="에이전트와 스마트홈 Hub 연결" data-live={live ? "true" : undefined}>
      <div className="agent-carousel">
        <button className="carousel-arrow" type="button" onClick={() => move(-1)} aria-label="이전 에이전트"><DiagramIcon name="left" /></button>
        <div className="agent-cards">
          {cards.map((agent, index) => {
            const state = live?.find((a) => a.id === agent.id)
            return (
              <button
                key={agent.id}
                type="button"
                className={`agent-card${selectedAgent === index ? " agent-card--active" : ""}`}
                onClick={() => setSelectedAgent(index)}
                aria-pressed={selectedAgent === index}
                data-agent={agent.id}
                data-online={state ? String(state.online) : undefined}
                data-current={state?.active ? "true" : undefined}
              >
                <span className="agent-card__icon"><DiagramIcon name={agent.icon} /></span>
                <span>{agent.label}</span>
                {state && <i className="agent-card__status" aria-label={state.online ? "온라인" : "오프라인"} />}
              </button>
            )
          })}
        </div>
        <button className="carousel-arrow" type="button" onClick={() => move(1)} aria-label="다음 에이전트"><DiagramIcon name="right" /></button>
      </div>

      <div className="agent-dots" aria-hidden="true">
        {cards.map((agent, index) => <i key={agent.id} className={selectedAgent === index ? "is-active" : ""} />)}
      </div>

      <div className="hub-connector hub-connector--top" aria-hidden="true" />
      <div className="hub-core">
        <div className="hub-panel">
          <div className="hub-title"><strong>Cloud</strong></div>
        </div>
        <div className="hub-connector hub-connector--bottom" aria-hidden="true" />
      </div>
    </section>
  )
}
