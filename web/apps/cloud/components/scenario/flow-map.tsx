"use client"

// One scene as a picture: the person's phone, the three cloud agents, the LG Home Agent and the two
// rooms. Lines light up for the messages the Collector recorded in the scene's flows (who to whom,
// which way, the message type, the first refusal), and rooms glow where devices ran. What a message
// said is never shown.
import type { LucideIcon } from "lucide-react"

import { SPACE_ICONS, agentIconOf } from "@workspace/core/icons"
import { codeText, nameOf, spaceName, spaceOf, typeText } from "@workspace/core/labels"
import { type FlowEdge, flowEdges } from "@workspace/core/scenario"
import type { Agent, Device, FlowEvent, ScenarioState, Scene } from "@workspace/core/types"
import { Badge } from "@workspace/ui/components/badge"
import { Card, CardContent, CardHeader, CardTitle } from "@workspace/ui/components/card"
import { cn } from "@workspace/ui/lib/utils"

type Point = { x: number; y: number }
type Box = Point & { w: number; h: number }

const BOX = {
  user: { x: 92, y: 200, w: 140, h: 56 },
  workout: { x: 335, y: 86, w: 176, h: 56 },
  diet: { x: 335, y: 200, w: 176, h: 56 },
  health: { x: 335, y: 314, w: 176, h: 56 },
  root: { x: 625, y: 200, w: 196, h: 72 },
  living_room: { x: 868, y: 132, w: 152, h: 60 },
  bedroom: { x: 868, y: 268, w: 152, h: 60 },
} satisfies Record<string, Box>
type NodeId = keyof typeof BOX
const NODES = Object.keys(BOX) as NodeId[]
const CLOUD: NodeId[] = ["workout", "diet", "health"]
const ROOMS: NodeId[] = ["living_room", "bedroom"]

const right = (b: Box, dy = 0): Point => ({ x: b.x + b.w / 2, y: b.y + dy })
const left = (b: Box, dy = 0): Point => ({ x: b.x - b.w / 2, y: b.y + dy })

type Line = { a: NodeId; b: NodeId; d: string; mid: Point }
const straight = (a: NodeId, b: NodeId, p: Point, q: Point, at = 0.5): Line => ({
  a, b, d: `M${p.x} ${p.y} L${q.x} ${q.y}`, mid: { x: p.x + (q.x - p.x) * at, y: p.y + (q.y - p.y) * at },
})
/** Between two cloud agents: a curve out to the right of their column. */
const curve = (a: NodeId, b: NodeId, p: Point, q: Point, bulge: number): Line => {
  const c = { x: Math.max(p.x, q.x) + bulge, y: (p.y + q.y) / 2 }
  return { a, b, d: `M${p.x} ${p.y} Q${c.x} ${c.y} ${q.x} ${q.y}`, mid: { x: (p.x + 2 * c.x + q.x) / 4, y: (p.y + 2 * c.y + q.y) / 4 } }
}

const LINES: Line[] = [
  ...CLOUD.map((id) => straight("user", id, right(BOX.user), left(BOX[id]))),
  curve("workout", "diet", right(BOX.workout, 14), right(BOX.diet, -14), 40),
  curve("diet", "health", right(BOX.diet, 14), right(BOX.health, -14), 40),
  curve("workout", "health", right(BOX.workout, -14), right(BOX.health, 14), 92),
  ...CLOUD.map((id, i) => straight(id, "root", right(BOX[id]), left(BOX.root, (i - 1) * 18), 0.6)),
  ...ROOMS.map((id) => straight("root", id, right(BOX.root), left(BOX[id]))),
]

const words = (types: string[]) => types.map((t) => (t === "exec" ? "실행" : typeText(t))).join(" · ")

/** The messages of a line, both ways. */
function onLine(line: Line, edges: FlowEdge[]) {
  const fwd = edges.filter((e) => e.from === line.a && e.to === line.b)
  const back = edges.filter((e) => e.from === line.b && e.to === line.a)
  const all = [...fwd, ...back]
  if (all.length === 0) return null
  const types = [...new Set(all.flatMap((e) => e.types))]
  const count = all.reduce((n, e) => n + e.count, 0)
  return {
    fwd: fwd.length > 0,
    back: back.length > 0,
    refused: all.find((e) => e.refused)?.refused ?? null,
    label: `${words(types)}${types.length === 1 && count > 1 ? ` ×${count}` : ""}`,
  }
}

function NodeView({ id, active, glow, sub, dot }: { id: NodeId; active: boolean; glow: boolean; sub: string; dot?: "on" | "off" }) {
  const box = BOX[id]
  const Icon: LucideIcon = (ROOMS.includes(id) ? SPACE_ICONS[id] : null) ?? agentIconOf(id)
  const title = id === "user" ? "나 (폰)" : ROOMS.includes(id) ? spaceName(id) : nameOf(id)
  return (
    <g transform={`translate(${box.x - box.w / 2} ${box.y - box.h / 2})`} className={cn(glow && "fm-glow")}>
      <rect width={box.w} height={box.h} rx={16} className={cn("fill-card stroke-[1.5] transition-colors", active ? "stroke-primary" : "stroke-border")} />
      <rect x={10} y={box.h / 2 - 17} width={34} height={34} rx={10} className={cn("transition-colors", active ? "fill-primary" : "fill-muted")} />
      <Icon x={19} y={box.h / 2 - 8} size={16} className={active ? "text-primary-foreground" : "text-muted-foreground"} aria-hidden="true" />
      <text x={54} y={box.h / 2 - 3} className="fill-foreground text-[13px] font-semibold">{title}</text>
      <text x={54} y={box.h / 2 + 14} className="fill-muted-foreground text-[11px]">{sub}</text>
      {dot && <circle cx={box.w - 12} cy={12} r={4} className={dot === "on" ? "fill-emerald-500" : "fill-muted-foreground/40"} />}
    </g>
  )
}

export function FlowMap({ scene, events, failed, state, agents, devices, online }: {
  scene: Scene | null
  events: FlowEvent[] | null
  failed: boolean
  state: ScenarioState | null
  agents?: Agent[] | null
  devices?: Device[] | null
  online: Record<string, boolean>
}) {
  const edges = flowEdges(events ?? [], (entity) => spaceOf(entity, devices))
  const touched = new Set(edges.flatMap((e) => [e.from, e.to]))
  const ran = new Map<string, number>()
  for (const e of edges) if (e.types.includes("exec") && !e.refused) ran.set(e.to, (ran.get(e.to) ?? 0) + e.count)
  const waiting = scene?.status === "waiting"
  const label = (id: string) => (id === "user" ? "나" : ROOMS.includes(id as NodeId) ? spaceName(id) : nameOf(id, agents))
  const ready = (id: string) => state?.agents.find((a) => a.id === id)
  const sub = (id: NodeId): string => {
    if (id === "user") return waiting ? "수락을 기다려요" : "대화 · 수락"
    if (id === "root") return `집의 기기 ${devices?.length ?? 11}개의 주인`
    if (ROOMS.includes(id)) return ran.get(id) ? `기기 ${ran.get(id)}번 실행` : `기기 ${devices?.filter((d) => d.space === id).length ?? "–"}개`
    const r = ready(id)
    return !r ? "클라우드 에이전트" : !r.connected ? "연결 안 됨" : r.ready ? "연결됨" : "토큰 대기"
  }
  const lit = LINES.map((line) => ({ line, on: onLine(line, edges) }))
  const note = !scene
    ? "장면을 고르면 이 장면에서 메시지가 지나간 길이 보여요."
    : scene.status === "pending"
      ? "아직 실행하지 않은 장면이에요."
      : failed
        ? "Event Collector에서 이 장면의 기록을 가져오지 못했어요."
        : events && edges.length === 0
          ? scene.status === "running" ? "에이전트들이 메시지를 주고받는 중이에요…" : "이 장면에 기록된 메시지가 없어요."
          : null

  return (
    <Card className="gap-3">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle className="text-sm text-muted-foreground">{scene ? `${scene.title} · 메시지 흐름` : "메시지 흐름"}</CardTitle>
        <span className="flex items-center gap-3 text-xs text-muted-foreground">
          <span className="flex items-center gap-1.5"><i className="h-0.5 w-5 rounded bg-primary" />주고받음</span>
          <span className="flex items-center gap-1.5"><i className="h-0.5 w-5 rounded bg-destructive" />거절</span>
        </span>
      </CardHeader>
      <CardContent className="grid gap-4">
        <div className="overflow-x-auto">
          <svg viewBox="0 0 960 400" className="h-auto w-full min-w-[640px]" role="img" aria-labelledby="flow-map-title flow-map-desc">
            <title id="flow-map-title">{scene ? `${scene.title}의 메시지 흐름` : "저녁 시나리오의 메시지 흐름"}</title>
            <desc id="flow-map-desc">
              {edges.length ? edges.map((e) => `${label(e.from)}에서 ${label(e.to)}로 ${words(e.types)}${e.refused ? `, ${codeText(e.refused)}` : ""}`).join(". ") : note ?? ""}
            </desc>
            <text x={BOX.diet.x} y={30} textAnchor="middle" className="fill-muted-foreground text-[11px] font-bold tracking-[0.2em]">CLOUD</text>
            <text x={(BOX.root.x + BOX.living_room.x) / 2} y={30} textAnchor="middle" className="fill-muted-foreground text-[11px] font-bold tracking-[0.2em]">HOME</text>
            {lit.map(({ line, on }) => {
              const tone = on?.refused ? "stroke-destructive" : "stroke-primary"
              return (
                <g key={`${line.a}-${line.b}`}>
                  <path d={line.d} className={cn("fill-none", on ? cn(tone, "stroke-2 opacity-30") : "stroke-border stroke-[1.5]")} strokeDasharray={on ? undefined : "4 6"} />
                  {on?.fwd && <path d={line.d} className={cn("fm-flow fill-none stroke-[3]", tone)} />}
                  {on?.back && <path d={line.d} className={cn("fm-flow is-back fill-none stroke-[3]", tone)} />}
                </g>
              )
            })}
            {NODES.map((id) => (
              <NodeView
                key={id}
                id={id}
                active={touched.has(id) || (id === "user" && waiting)}
                glow={Boolean(ran.get(id)) || (id === "user" && waiting)}
                sub={sub(id)}
                dot={CLOUD.includes(id) ? (ready(id)?.ready ? "on" : "off") : id === "root" && online.root !== undefined ? (online.root ? "on" : "off") : undefined}
              />
            ))}
            {lit.map(({ line, on }) =>
              on ? (
                <text key={`label-${line.a}-${line.b}`} x={line.mid.x} y={line.mid.y - 7} textAnchor="middle" className={cn("fm-label text-[11px] font-semibold", on.refused ? "fill-destructive" : "fill-primary")}>
                  <tspan x={line.mid.x}>{on.label}</tspan>
                  {on.refused && <tspan x={line.mid.x} dy={14}>{codeText(on.refused)}</tspan>}
                </text>
              ) : null,
            )}
          </svg>
        </div>
        {note && <p className="text-sm text-muted-foreground">{note}</p>}
        {edges.length > 0 && (
          <ol className="grid gap-1.5 text-sm" aria-label="이 장면의 메시지">
            {edges.map((e) => (
              <li key={`${e.from}>${e.to}`} className="flex flex-wrap items-center gap-2">
                <span className={cn("size-2 shrink-0 rounded-full", e.refused ? "bg-destructive" : "bg-primary")} />
                <span className="font-medium">{label(e.from)} → {label(e.to)}</span>
                <span className="text-muted-foreground">{words(e.types)}{e.count > 1 ? ` ×${e.count}` : ""}</span>
                {e.refused && <Badge variant="destructive">{codeText(e.refused)}</Badge>}
              </li>
            ))}
          </ol>
        )}
      </CardContent>
    </Card>
  )
}
