"use client"

// Before the scenario can run, the three cloud agents must be connected to the home and hold their
// Hub token (ScenarioState.agents). This says what is missing and where to fix it.
import { Check, ListChecks } from "lucide-react"
import Link from "next/link"

import type { AgentTab } from "@workspace/core/components/agent-sheet"
import { agentIconOf } from "@workspace/core/icons"
import { nameOf } from "@workspace/core/labels"
import type { Agent, ScenarioState } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@workspace/ui/components/card"

export function Checklist({ state, agents, online, openAgent }: {
  state: ScenarioState
  agents?: Agent[] | null
  online: Record<string, boolean>
  openAgent: (id: string, tab?: AgentTab) => void
}) {
  const rows = state.agents.map((s) => ({ ...s, known: Boolean(agents?.some((a) => a.id === s.id)) }))
  const rootDown = online.root === false
  const RootIcon = agentIconOf("root")
  if (rows.every((r) => r.connected && r.ready) && !rootDown) return null
  return (
    <Card className="border-amber-500/40">
      <CardHeader>
        <CardTitle className="flex items-center gap-2"><ListChecks className="size-5 text-amber-600" />시작하기 전에</CardTitle>
        <CardDescription>운동·식단·건강 에이전트가 우리 집에 연결되어 있어야 장면이 진행돼요.</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="divide-y rounded-xl border">
          {rows.map((r) => {
            const Icon = agentIconOf(r.id)
            const ok = r.connected && r.ready
            return (
              <li key={r.id} className="flex flex-wrap items-center gap-3 p-3">
                <span className="grid size-9 place-items-center rounded-lg bg-muted"><Icon className="size-4" /></span>
                <span className="grid min-w-48 flex-1 text-sm">
                  <strong>{nameOf(r.id, agents)}</strong>
                  <small className="text-muted-foreground">
                    {ok
                      ? "준비됐어요"
                      : !r.known
                        ? "Agent Cloud에 아직 없어요. 카탈로그에서 찾아 연결하세요"
                        : !r.connected
                          ? "아직 우리 집에 연결하지 않았어요"
                          : "연결했지만 에이전트가 토큰을 받지 못했어요. 연결을 해제하고 다시 연결하세요"}
                  </small>
                </span>
                {ok ? (
                  <Check className="size-5 text-primary" aria-label="준비됨" />
                ) : !r.known ? (
                  <Button size="sm" variant="outline" asChild><Link href={`/explore?q=${encodeURIComponent(r.id)}`}>둘러보기에서 찾기</Link></Button>
                ) : (
                  <Button size="sm" onClick={() => openAgent(r.id, "connect")}>{r.connected ? "연결 화면 열기" : "연결하기"}</Button>
                )}
              </li>
            )
          })}
          {rootDown && (
            <li className="flex items-center gap-3 p-3 text-sm">
              <span className="grid size-9 place-items-center rounded-lg bg-muted"><RootIcon className="size-4" /></span>
              <span className="grid flex-1"><strong>LG Home Agent</strong><small className="text-muted-foreground">응답하지 않아요. 집의 실행기(runner)가 켜져 있는지 확인하세요</small></span>
            </li>
          )}
        </ul>
      </CardContent>
    </Card>
  )
}
