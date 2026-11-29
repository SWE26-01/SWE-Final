"use client"

// The agents screen (from the hub's 에이전트 검색 tile or 연결된 에이전트 더보기): every agent this
// person may see, searchable by name or what it does (the Hub also searches descriptions), all or
// only the connected ones, the connected first in their own colour. A tap opens the agent to
// connect or manage it.
import { Search } from "lucide-react"
import { useEffect, useState } from "react"

import { motion, rise } from "@workspace/core/components/motion"

import { useApi } from "@workspace/core/api"
import { agentIcon } from "@workspace/core/icons"
import { agentNote, displayName } from "@workspace/core/labels"
import { toneOf } from "@workspace/core/tones"
import type { Agent } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

type CatalogProps = {
  agents: Agent[] | null
  error: Error | null
  onRetry: () => void
  onSelect: (agent: Agent) => void
}

/** What it does, in a few words: the card's skills when they are in Korean, else its description.
 * A skill's own "·" (사진·대화로) is glued to its words, so lines break only between words. */
export function doesText(agent: Agent) {
  const skills = (agent.abilities ?? []).map((s) => s.name).filter((name) => /[가-힣]/.test(name))
  return skills.length
    ? skills.slice(0, 2).map((name) => name.replace(/·/g, "\u2060·\u2060")).join(" · ")
    : agent.description || agentNote(agent)
}

/** Connected first, then the person's own, then the rest by name. */
const order = (a: Agent) => (a.connected ? 0 : a.mine ? 1 : 2)

function AgentCard({ agent, onSelect, index = 0 }: { agent: Agent; onSelect: (a: Agent) => void; index?: number }) {
  const tone = toneOf(agent.id)
  const Icon = agentIcon(agent)
  return (
    <motion.button
      type="button"
      onClick={() => onSelect(agent)}
      {...rise(index)}
      whileTap={{ scale: 0.98 }}
      className="flex min-w-0 flex-col items-start gap-3 rounded-2xl border bg-card p-3.5 text-left transition-colors hover:bg-accent/40 focus-visible:outline-2 focus-visible:outline-primary"
    >
      <span className={cn("grid size-10 place-items-center rounded-xl", tone.icon)}><Icon className="size-5" strokeWidth={1.75} /></span>
      <span className="grid w-full gap-1">
        <span className="text-sm leading-snug font-medium break-words">{displayName(agent)}</span>
        <span className="line-clamp-2 text-xs leading-relaxed break-keep text-muted-foreground">{doesText(agent)}</span>
      </span>
      <span className="mt-auto flex items-center gap-1.5 text-xs">
        {agent.connected ? (
          <><i className="size-1.5 rounded-full bg-emerald-500" /><span className="text-muted-foreground">연결됨</span></>
        ) : agent.mine ? (
          <span className="text-muted-foreground">내가 만든 에이전트 · <span className="text-primary">추가</span></span>
        ) : (
          <span className="text-primary">연결하기</span>
        )}
      </span>
    </motion.button>
  )
}

function Results({ agents, error, onRetry, onSelect, term, connectedOnly }: CatalogProps & { term: string; connectedOnly: boolean }) {
  const search = useApi<Agent[]>(term ? `hub/agents?q=${encodeURIComponent(term)}` : null)
  const failure = term ? search.error : error
  const results = term ? search.data : agents
  if (failure) return (
    <div role="alert" className="grid justify-items-center gap-3 py-12 text-sm text-muted-foreground">
      {failure.message}
      <Button variant="outline" onClick={term ? search.reload : onRetry}>다시 시도</Button>
    </div>
  )
  if (!results) return (
    <div aria-label="에이전트 불러오는 중" className="grid grid-cols-2 gap-3">
      {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-36 rounded-2xl" />)}
    </div>
  )
  // The Hub searches what it stores; add the localized display names it doesn't.
  const localized = term ? (agents ?? []).filter((a) => displayName(a).toLowerCase().includes(term.toLowerCase()) && !results.some((r) => r.id === a.id)) : []
  const current = new Map(agents?.map((a) => [a.id, a]))
  const cards = [...results, ...localized]
    .map((a) => current.get(a.id) ?? a)
    .filter((a) => !a.removed && a.id !== "root" && (!connectedOnly || a.connected))
    .sort((a, b) => order(a) - order(b) || displayName(a).localeCompare(displayName(b), "ko"))
  const connected = cards.filter((a) => a.connected).length
  const empty = term ? "찾는 에이전트가 없어요. 하는 일로 찾아보세요" : connectedOnly ? "아직 연결된 에이전트가 없어요" : "등록된 에이전트가 없어요"
  return (
    <>
      <p role="status" className="px-1 text-xs text-muted-foreground tabular-nums">
        {term ? `검색 결과 ${cards.length}개` : connectedOnly ? `연결된 에이전트 ${cards.length}개` : `에이전트 ${cards.length}개 · 연결됨 ${connected}개`}
      </p>
      {cards.length === 0 && <p className="py-10 text-center text-sm text-muted-foreground">{empty}</p>}
      <div className="grid grid-cols-2 gap-3">
        {cards.map((agent, i) => <AgentCard key={agent.id} agent={agent} onSelect={onSelect} index={i} />)}
      </div>
    </>
  )
}

const FILTERS = [["all", "전체"], ["connected", "연결됨"]] as const

export function AgentCatalog({ query, onQuery, connectedOnly, onConnectedOnly, autoFocus = false, ...props }: CatalogProps & {
  query: string
  onQuery: (value: string) => void
  connectedOnly: boolean
  onConnectedOnly: (value: boolean) => void
  autoFocus?: boolean
}) {
  const [term, setTerm] = useState(query.trim())
  useEffect(() => {
    const timeout = window.setTimeout(() => setTerm(query.trim()), 220)
    return () => window.clearTimeout(timeout)
  }, [query])
  return (
    <section className="grid content-start gap-3" aria-label="허브의 에이전트">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.5} />
        <input type="search" value={query} onChange={(e) => onQuery(e.target.value)} autoFocus={autoFocus} placeholder="어떤 에이전트를 찾으세요?" aria-label="에이전트 검색" className="h-11 w-full rounded-xl border bg-card pr-3 pl-10 text-base outline-none placeholder:text-muted-foreground focus:border-primary/40" />
      </div>
      <div className="flex gap-1.5" role="group" aria-label="보기">
        {FILTERS.map(([id, label]) => {
          const on = (id === "connected") === connectedOnly
          return (
            <button key={id} type="button" aria-pressed={on} onClick={() => onConnectedOnly(id === "connected")} className={cn("rounded-full border px-3 py-1 text-[13px] transition-colors", on ? "border-primary/30 bg-primary/10 font-medium text-primary" : "bg-card text-muted-foreground hover:text-foreground")}>
              {label}
            </button>
          )
        })}
      </div>
      <Results key={term} term={term} connectedOnly={connectedOnly} {...props} />
    </section>
  )
}
