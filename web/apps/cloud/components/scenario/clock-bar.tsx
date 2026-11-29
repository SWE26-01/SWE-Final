"use client"

// The scenario's clock and its three buttons. Between scenes the clock moves at the scenario's speed
// and stops at the next scene (the Hub moves it there itself); while an agent waits for the person,
// it says so.
import { Hourglass, Loader2, Play, RotateCcw, SkipForward, Smartphone } from "lucide-react"

import { useLinks } from "@workspace/core/components/links"
import { nameOf } from "@workspace/core/labels"
import { appUrl } from "@workspace/core/links"
import { SCENARIO_STATUS, liveClock } from "@workspace/core/scenario"
import type { Agent, ScenarioState } from "@workspace/core/types"
import { Badge } from "@workspace/ui/components/badge"
import { Button } from "@workspace/ui/components/button"
import { Card } from "@workspace/ui/components/card"
import { cn } from "@workspace/ui/lib/utils"

import { type ScenarioAction, useNow } from "./use-scenario"

const TONE: Record<ScenarioState["status"], string> = {
  idle: "bg-secondary text-secondary-foreground",
  running: "bg-primary text-primary-foreground",
  waiting: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  done: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  failed: "bg-destructive/10 text-destructive",
}

export function ClockBar({ state, busy, act, blocked, agents }: {
  state: ScenarioState
  busy: ScenarioAction | null
  act: (action: ScenarioAction) => void
  /** the cloud agents are not all connected yet */
  blocked: boolean
  agents?: Agent[] | null
}) {
  const links = useLinks()
  const running = state.status === "running"
  const now = useNow(running ? 500 : null)
  const { clock, day } = liveClock(state, now)
  const scene = state.scenes.find((s) => s.id === state.current)
  const finished = state.scenes.length > 0 && state.scenes.every((s) => s.status === "done")
  const canStep = (state.status === "idle" || state.status === "failed") && !blocked && !busy && !finished
  return (
    <Card className="gap-0 overflow-hidden py-0">
      <div className="flex flex-wrap items-center gap-x-8 gap-y-4 p-5">
        <div className="grid">
          <span className="text-xs font-semibold text-muted-foreground">{day === 2 ? "다음 날" : "오늘 저녁"}</span>
          <time className={cn("text-5xl font-medium tracking-[-0.02em] tabular-nums", running && "text-primary")}>{clock}</time>
        </div>
        <div className="grid min-w-56 flex-1 gap-1.5" aria-live="polite">
          <Badge className={cn("border-transparent", TONE[state.status])}>
            {running && <Loader2 className="animate-spin" />}
            {SCENARIO_STATUS[state.status]}
          </Badge>
          <strong className="text-lg leading-snug">{scene ? scene.title : finished ? "저녁 시나리오를 마쳤어요" : "아직 시작하지 않았어요"}</strong>
          {scene?.summary && <p className="text-sm text-muted-foreground">{scene.summary}</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="lg" onClick={() => act("next")} disabled={!canStep}>
            {busy === "next" ? <Loader2 className="animate-spin" /> : <SkipForward />}다음 장면
          </Button>
          <Button size="lg" variant="secondary" onClick={() => act("play")} disabled={!canStep}>
            {busy === "play" ? <Loader2 className="animate-spin" /> : <Play />}전체 재생
          </Button>
          <Button size="lg" variant="outline" onClick={() => act("reset")} disabled={running || Boolean(busy)}>
            {busy === "reset" ? <Loader2 className="animate-spin" /> : <RotateCcw />}처음으로
          </Button>
        </div>
      </div>
      {state.status === "waiting" && (
        <div className="flex flex-wrap items-center gap-3 border-t bg-amber-500/10 px-5 py-3 text-sm" role="status">
          <Hourglass className="size-4 shrink-0 text-amber-600" />
          <span className="min-w-48 flex-1">
            <strong>폰에서 수락을 기다려요</strong>
            {state.waiting && <> · {nameOf(state.waiting.agent, agents)}: {state.waiting.title}</>}
          </span>
          <Button variant="outline" size="sm" asChild>
            <a href={appUrl(links.home, "?screen=chat")} target="_blank" rel="noreferrer"><Smartphone />폰 화면 열기</a>
          </Button>
        </div>
      )}
    </Card>
  )
}
