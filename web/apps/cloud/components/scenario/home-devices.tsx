"use client"

// The home's devices as the Gateway has them (every 1.5 s while the scenario runs), the scene's own
// devices marked. If the Gateway cannot be read (it lives in the home), the scene's execution records
// from the Event Collector stand in.
import { Home as HomeIcon } from "lucide-react"

import { useApi } from "@workspace/core/api"
import { SPACE_ICONS, kindIcon } from "@workspace/core/icons"
import { actionLine, codeText, deviceKind, spaceName, stateOf } from "@workspace/core/labels"
import type { Device, FlowEvent, Scene } from "@workspace/core/types"
import { Badge } from "@workspace/ui/components/badge"
import { Card, CardContent, CardHeader, CardTitle } from "@workspace/ui/components/card"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

import { useNow } from "./use-scenario"

const ORDER = ["living_room", "bedroom"]
/** Living room, bedroom, then any other space. */
const rank = (space: string) => (ORDER.includes(space) ? ORDER.indexOf(space) : ORDER.length)

export function HomeDevices({ scene, live, events }: { scene: Scene | null; live: boolean; events: FlowEvent[] | null }) {
  const { data, error } = useApi<Device[]>("gateway/devices", { interval: live ? 1500 : 5000 })
  const now = useNow(live ? 1000 : 15000)
  const mine = new Set(scene?.devices ?? [])
  const spaces = [...new Set((data ?? []).map((d) => d.space))].sort((a, b) => rank(a) - rank(b))

  let body: React.ReactNode
  if (!data && !error) {
    body = <div className="grid gap-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-10 rounded-lg" />)}</div>
  } else if (!data) {
    const ran = (events ?? []).filter((e) => e.dir === "exec" && e.action?.device)
    body = (
      <div className="grid gap-3">
        <p className="text-sm text-muted-foreground">Gateway에서 기기 상태를 읽지 못했어요 ({error?.message}). 대신 이 장면에서 LG Home Agent가 실행한 기록이에요.</p>
        {ran.length === 0 && <p className="text-sm text-muted-foreground">이 장면에서 실행한 기기가 아직 없어요.</p>}
        <ul className="divide-y rounded-xl border">
          {ran.map((e, i) => (
            <li key={`${e.ts}-${i}`} className="flex items-center justify-between gap-3 p-2.5 text-sm">
              <span>{actionLine(e.action)}</span>
              <Badge variant={e.accepted === false ? "destructive" : "secondary"}>{e.accepted === false ? codeText(e.reason_code) : "실행됨"}</Badge>
            </li>
          ))}
        </ul>
      </div>
    )
  } else {
    body = (
      <div className="grid gap-4">
        {spaces.map((space) => {
          const Icon = SPACE_ICONS[space] ?? HomeIcon
          return (
            <section key={space} className="grid gap-1.5">
              <h4 className="flex items-center gap-1.5 text-xs font-semibold text-muted-foreground"><Icon className="size-3.5" />{spaceName(space)}</h4>
              <ul className="grid gap-1.5 sm:grid-cols-2">
                {data.filter((d) => d.space === space).map((d) => {
                  const kind = deviceKind(d)
                  const s = stateOf(kind, d.state, d.attributes)
                  const KindIcon = kindIcon(kind)
                  const fresh = d.last_changed && now - Date.parse(d.last_changed) < 15_000
                  return (
                    <li
                      key={d.entity}
                      className={cn("flex items-center gap-2.5 rounded-xl border p-2 transition-colors", mine.has(d.entity) && "border-primary/50 bg-primary/5", fresh && "sc-rise")}
                    >
                      <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", s.on ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground")}><KindIcon className="size-4" /></span>
                      <span className="grid min-w-0 flex-1">
                        <strong className="truncate text-[13px]">{d.attributes.friendly_name ?? d.entity}</strong>
                        <small className={cn("truncate text-xs", s.on ? "font-semibold text-primary" : "text-muted-foreground")}>{s.text}</small>
                      </span>
                      {fresh && <Badge variant="secondary" className="shrink-0">방금</Badge>}
                    </li>
                  )
                })}
              </ul>
            </section>
          )
        })}
      </div>
    )
  }

  return (
    <Card className="gap-3">
      <CardHeader className="flex flex-row items-center justify-between gap-2">
        <CardTitle className="text-sm text-muted-foreground">집의 기기</CardTitle>
        {mine.size > 0 && <span className="flex items-center gap-1.5 text-xs text-muted-foreground"><i className="size-2.5 rounded-sm border border-primary/50 bg-primary/10" />이 장면의 기기</span>}
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}
