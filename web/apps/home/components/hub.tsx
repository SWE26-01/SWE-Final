"use client"

// The hub's first screen: two square tiles (agent search, devices) and the agents connected now,
// with 더보기 to all of them (the agents screen, agent-catalog.tsx).
import { ChevronRight, type LucideIcon } from "lucide-react"

import { motion, rise } from "@workspace/core/components/motion"
import { agentIcon } from "@workspace/core/icons"
import { displayName } from "@workspace/core/labels"
import { toneOf } from "@workspace/core/tones"
import type { Agent } from "@workspace/core/types"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

import { doesText } from "./agent-catalog"

export function HubTile({ icon: Icon, title, line, tint, onClick, index = 0 }: {
  icon: LucideIcon
  title: string
  line: string
  /** the icon's background and colour */
  tint: string
  onClick: () => void
  index?: number
}) {
  return (
    <motion.button
      type="button"
      onClick={onClick}
      {...rise(index)}
      whileTap={{ scale: 0.98 }}
      className="flex aspect-square min-w-0 flex-col justify-between rounded-2xl border bg-card p-4 text-left transition-colors hover:bg-accent/40 focus-visible:outline-2 focus-visible:outline-primary"
    >
      <span className="flex items-start justify-between">
        <span className={cn("grid size-11 place-items-center rounded-xl", tint)}><Icon className="size-[22px]" strokeWidth={1.75} /></span>
        <ChevronRight className="size-4 text-muted-foreground" strokeWidth={1.75} />
      </span>
      <span className="grid gap-0.5">
        <span className="text-base font-medium">{title}</span>
        <span className="truncate text-xs text-muted-foreground tabular-nums">{line}</span>
      </span>
    </motion.button>
  )
}

const SHOWN = 4

export function ConnectedAgents({ agents, onOpen, onMore }: { agents: Agent[] | null; onOpen: (agent: Agent) => void; onMore: () => void }) {
  const connected = (agents ?? [])
    .filter((a) => a.connected && !a.removed && a.id !== "root")
    .sort((a, b) => displayName(a).localeCompare(displayName(b), "ko"))
  return (
    <section className="grid gap-2" aria-labelledby="hub-connected">
      <div className="flex items-center justify-between px-1">
        <h2 id="hub-connected" className="text-[15px] font-medium">
          연결된 에이전트{agents && <span className="ml-1.5 text-muted-foreground tabular-nums">{connected.length}</span>}
        </h2>
        <button type="button" onClick={onMore} className="-mr-1 flex items-center rounded-md px-1 py-0.5 text-sm text-primary transition-colors hover:bg-primary/5">
          더보기<ChevronRight className="size-4" strokeWidth={1.75} />
        </button>
      </div>
      {!agents ? (
        <Skeleton className="h-48 rounded-2xl" />
      ) : connected.length === 0 ? (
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
        </ul>
      )}
    </section>
  )
}
