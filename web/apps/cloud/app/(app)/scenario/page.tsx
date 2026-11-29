"use client"

// The evening scenario (docs/evening-scenario.md), run by the Hub's scenario runner: diet, workout and
// health agents in the cloud share conclusions and ask the LG Home Agent for the home's devices, and
// the person answers their proposals on the phone. This page steps through it (다음 장면, 전체 재생,
// 처음으로) and shows each scene from what really happened: the Collector's flows, the Gateway's
// devices and the conversation in the Hub inbox.
import { Hourglass } from "lucide-react"
import { useEffect, useState } from "react"

import type { ScenarioState } from "@workspace/core/types"
import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Card, CardContent, CardHeader, CardTitle } from "@workspace/ui/components/card"
import { Skeleton } from "@workspace/ui/components/skeleton"

import { useData } from "@/components/data"
import { PageHead } from "@/components/page-head"
import { Checklist } from "@/components/scenario/checklist"
import { ClockBar } from "@/components/scenario/clock-bar"
import { FlowMap } from "@/components/scenario/flow-map"
import { HomeDevices } from "@/components/scenario/home-devices"
import { SceneList } from "@/components/scenario/scene-list"
import { Transcript } from "@/components/scenario/transcript"
import { useScenario, useSceneFlows } from "@/components/scenario/use-scenario"

/** The scene to show when the person has not picked one: the current one, else the last that ran. */
const shown = (state: ScenarioState | null) =>
  state?.current ?? [...(state?.scenes ?? [])].reverse().find((s) => s.status !== "pending")?.id ?? null

export default function Scenario() {
  const { agents, devices, online, openAgent } = useData()
  const { state, error, busy, act } = useScenario()
  const [picked, setPicked] = useState<string | null>(null)
  const current = state?.current ?? null
  useEffect(() => setPicked(null), [current]) // a new scene starts: follow it again
  const selected = picked ?? shown(state)
  const scene = state?.scenes.find((s) => s.id === selected) ?? null
  const live = state?.status === "running" || state?.status === "waiting"
  const flows = useSceneFlows(scene, scene?.status === "running" || scene?.status === "waiting")
  const notReady = !state && error?.status === 404

  return (
    <>
      <PageHead eyebrow="SCENARIO · EVENING" title="저녁 7시 반, 세 에이전트의 협업">
        식단·운동·건강 에이전트가 원본 기록 대신 결론만 주고받고, 기기는 LG Home Agent에게 부탁해요. 추천을 받을지는 폰에서 사람이 골라요.
      </PageHead>

      <div className="grid gap-4">
        {notReady ? (
          <Card className="border-dashed">
            <CardContent className="flex items-center gap-3 py-2 text-sm text-muted-foreground">
              <Hourglass className="size-5 shrink-0" />
              저녁 시나리오 실행기는 아직 준비 중이에요. Agent Hub가 시나리오를 열면 여기서 장면을 넘길 수 있어요.
            </CardContent>
          </Card>
        ) : !state ? (
          error ? <Alert variant="destructive"><AlertDescription>{error.message}</AlertDescription></Alert> : <Skeleton className="h-32 rounded-xl" />
        ) : (
          <>
            <ClockBar state={state} busy={busy} act={act} blocked={state.agents.some((a) => !a.connected)} agents={agents} />
            <Checklist state={state} agents={agents} online={online} openAgent={openAgent} />
          </>
        )}

        <div className="grid items-start gap-4 lg:grid-cols-[300px_minmax(0,1fr)]">
          <Card className="gap-3">
            <CardHeader><CardTitle className="text-sm text-muted-foreground">장면</CardTitle></CardHeader>
            <CardContent><SceneList scenes={state?.scenes ?? null} selected={selected} onSelect={setPicked} agents={agents} /></CardContent>
          </Card>
          <div className="grid min-w-0 gap-4">
            <FlowMap scene={scene} events={flows?.events ?? null} failed={flows?.failed ?? false} state={state} agents={agents} devices={devices} online={online} />
            <div className="grid items-start gap-4 xl:grid-cols-2">
              <HomeDevices scene={scene} live={live} events={flows?.events ?? null} />
              <Transcript run={state?.run ?? null} agents={agents} />
            </div>
          </div>
        </div>
      </div>
    </>
  )
}
