"use client"

// The hub's first screen: two square tiles (agent search, devices) and the agents connected now,
// with 더보기 to all of them (the agents screen, agent-catalog.tsx).
import { ArrowUpRight, ChevronRight, type LucideIcon, MonitorSmartphone } from "lucide-react"

import { motion, rise } from "@workspace/core/components/motion"
import { agentIcon } from "@workspace/core/icons"
import { displayName } from "@workspace/core/labels"
import { toneOf } from "@workspace/core/tones"
import type { Agent, CustomAgent } from "@workspace/core/types"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

import { doesText } from "./agent-catalog"

/** A square tile in its own colour: a translucent wash, the icon on a glassy chip, the same icon faint
 * in the corner. */
const TILE_TONES = {
  blue: {
    tile: "border-blue-500/15 bg-linear-to-br from-blue-500/[0.11] via-blue-500/[0.05] to-transparent dark:border-blue-400/20 dark:from-blue-400/[0.16] dark:via-blue-400/[0.06]",
    icon: "text-primary",
    mark: "text-blue-500",
  },
  amber: {
    tile: "border-amber-500/20 bg-linear-to-br from-amber-400/[0.16] via-amber-400/[0.06] to-transparent dark:border-amber-300/20 dark:from-amber-300/[0.14] dark:via-amber-300/[0.05]",
    icon: "text-amber-600 dark:text-amber-400",
    mark: "text-amber-500",
  },
} as const

export function HubTile({ icon: Icon, title, line, tone, onClick, index = 0 }: {
  icon: LucideIcon
  title: string
  line: string
  tone: keyof typeof TILE_TONES
  onClick: () => void
  index?: number
}) {
  const t = TILE_TONES[tone]
  return (
    <motion.button
      type="button"
      onClick={onClick}
      {...rise(index)}
      whileTap={{ scale: 0.98 }}
      className={cn(
        "relative isolate flex aspect-square min-w-0 flex-col justify-between overflow-hidden rounded-2xl border bg-card/60 p-4 text-left backdrop-blur-sm transition-shadow hover:shadow-md focus-visible:outline-2 focus-visible:outline-primary",
        t.tile,
      )}
    >
      <Icon aria-hidden="true" className={cn("absolute -right-5 -bottom-5 -z-10 size-28 -rotate-12 opacity-[0.09]", t.mark)} strokeWidth={1.5} />
      <span className="flex items-start justify-between">
        <span className={cn("grid size-11 place-items-center rounded-xl bg-white/85 shadow-sm ring-1 ring-black/5 dark:bg-white/10 dark:ring-white/10", t.icon)}>
          <Icon className="size-[22px]" strokeWidth={1.75} />
        </span>
        <span className="grid size-7 place-items-center rounded-full bg-white/70 text-muted-foreground ring-1 ring-black/5 dark:bg-white/10 dark:ring-white/10">
          <ArrowUpRight className="size-3.5" strokeWidth={2} />
        </span>
      </span>
      <span className="grid gap-1">
        <span className="text-base leading-snug font-semibold break-keep">{title}</span>
        <span className="truncate text-xs text-muted-foreground tabular-nums">{line}</span>
      </span>
    </motion.button>
  )
}

const SHOWN = 4

export function ConnectedAgents({ agents, attached = [], onOpen, onAttached, onMore }: {
  agents: Agent[] | null
  /** agents attached to the home by their address (the home keeps them, not the Hub) */
  attached?: CustomAgent[]
  onOpen: (agent: Agent) => void
  onAttached: () => void
  onMore: () => void
}) {
  const connected = (agents ?? [])
    .filter((a) => a.connected && !a.removed && a.id !== "root")
    .sort((a, b) => displayName(a).localeCompare(displayName(b), "ko"))
  const homeShown = attached.slice(0, Math.max(0, SHOWN - Math.min(connected.length, SHOWN)) || 1)
  return (
    <section className="grid gap-2" aria-labelledby="hub-connected">
      <div className="flex items-center justify-between px-1">
        <h2 id="hub-connected" className="text-[15px] font-medium">
          연결된 에이전트{agents && <span className="ml-1.5 text-muted-foreground tabular-nums">{connected.length + attached.length}</span>}
        </h2>
        <button type="button" onClick={onMore} className="-mr-1 flex items-center rounded-md px-1 py-0.5 text-sm text-primary transition-colors hover:bg-primary/5">
          더보기<ChevronRight className="size-4" strokeWidth={1.75} />
        </button>
      </div>
      {!agents ? (
        <Skeleton className="h-48 rounded-2xl" />
      ) : connected.length + attached.length === 0 ? (
        <p className="rounded-2xl border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">아직 연결된 에이전트가 없어요. 에이전트 검색에서 찾아 연결해 보세요</p>
      ) : (
        <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
          {connected.slice(0, SHOWN).map((agent, i) => {
            const Icon = agentIcon(agent)
            return (
              <motion.li key={agent.id} {...rise(i + 2)}>
                <button type="button" onClick={() => onOpen(agent)} className="flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40">
                  <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl", toneOf(agent.id).icon)}><Icon className="size-5" strokeWidth={1.75} /></span>
                  <span className="grid min-w-0 flex-1">
                    <span className="truncate text-sm font-medium">{displayName(agent)}</span>
                    <span className="truncate text-xs text-muted-foreground">{doesText(agent)}</span>
                  </span>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.75} />
                </button>
              </motion.li>
            )
          })}
          {homeShown.map((a, i) => (
            <motion.li key={a.id} {...rise(SHOWN + i)}>
              <button type="button" onClick={onAttached} className="flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40">
                <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-violet-500/10 text-violet-600 dark:text-violet-400"><MonitorSmartphone className="size-5" strokeWidth={1.75} /></span>
                <span className="grid min-w-0 flex-1">
                  <span className="truncate text-sm font-medium">{a.name}</span>
                  <span className="truncate text-xs text-muted-foreground">우리 집에 바로 붙은 커스텀 에이전트</span>
                </span>
                <ChevronRight className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.75} />
              </button>
            </motion.li>
          ))}
        </ul>
      )}
    </section>
  )
}
