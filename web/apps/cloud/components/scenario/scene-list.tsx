"use client"

// The scenes as the Hub runs them (ScenarioState.scenes), as a timeline. Choosing one shows it in the
// flow map; a new scene is followed again. Before the Hub answers, only the scene titles show.
import { Check, Hourglass, Loader2, X } from "lucide-react"

import { agentIconOf } from "@workspace/core/icons"
import { nameOf } from "@workspace/core/labels"
import { SCENE_STATUS, SCENE_TITLES, sceneTime } from "@workspace/core/scenario"
import type { Agent, Scene } from "@workspace/core/types"
import { cn } from "@workspace/ui/lib/utils"

function StatusDot({ status }: { status: Scene["status"] }) {
  const base = "relative z-10 grid size-6 shrink-0 place-items-center rounded-full border-2 bg-background"
  if (status === "done") return <span className={cn(base, "border-primary bg-primary text-primary-foreground")}><Check className="size-3.5" /></span>
  if (status === "running") return <span className={cn(base, "border-primary text-primary")}><Loader2 className="size-3.5 animate-spin" /></span>
  if (status === "waiting") return <span className={cn(base, "border-amber-500 text-amber-600")}><Hourglass className="size-3" /></span>
  if (status === "failed") return <span className={cn(base, "border-destructive text-destructive")}><X className="size-3.5" /></span>
  return <span className={cn(base, "border-border")} />
}

export function SceneList({ scenes, selected, onSelect, agents }: {
  scenes: Scene[] | null
  selected: string | null
  onSelect: (id: string) => void
  agents?: Agent[] | null
}) {
  if (!scenes) {
    return (
      <ol className="grid gap-2 opacity-60" aria-label="장면 (준비 중)">
        {SCENE_TITLES.map((s) => (
          <li key={s.id} className="flex items-start gap-3 p-2">
            <StatusDot status="pending" />
            <span className="grid">
              <span className="text-xs font-semibold text-muted-foreground tabular-nums">{sceneTime(s.at, s.day)}</span>
              <span className="text-sm">{s.title}</span>
            </span>
          </li>
        ))}
      </ol>
    )
  }
  return (
    <ol className="relative grid gap-0.5 before:absolute before:top-5 before:bottom-5 before:left-[19px] before:w-0.5 before:bg-border" aria-label="장면">
      {scenes.map((s) => {
        const active = selected === s.id
        return (
          <li key={s.id}>
            <button
              type="button"
              onClick={() => onSelect(s.id)}
              aria-current={active ? "step" : undefined}
              className={cn("flex w-full items-start gap-3 rounded-xl p-2 text-left transition hover:bg-muted", active && "bg-primary/10 hover:bg-primary/10")}
            >
              <StatusDot status={s.status} />
              <span className="grid min-w-0 flex-1 gap-0.5">
                <span className="flex items-center gap-2 text-xs font-semibold text-muted-foreground tabular-nums">
                  {sceneTime(s.at, s.day)}
                  <span className="sr-only">{SCENE_STATUS[s.status]}</span>
                  <span className="flex gap-1" aria-label={s.agents.map((a) => nameOf(a, agents)).join(", ")}>
                    {s.agents.map((a) => {
                      const Icon = agentIconOf(a)
                      return <Icon key={a} className="size-3.5" aria-hidden="true" />
                    })}
                  </span>
                </span>
                <strong className={cn("text-sm leading-snug", s.status === "pending" && "font-medium text-foreground/70")}>{s.title}</strong>
                {active && s.summary && <small className="text-xs leading-relaxed text-muted-foreground">{s.summary}</small>}
              </span>
            </button>
          </li>
        )
      })}
    </ol>
  )
}
