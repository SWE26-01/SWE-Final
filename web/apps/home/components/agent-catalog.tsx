"use client"

// The agents screen (from the hub's 에이전트 검색 tile, 연결된 에이전트 더보기 or 에이전트 추가):
// every agent this person may see, as tiles on one page. Without a search: the most popular, then
// every agent under its group's heading (@workspace/core/categories); a search finds them by name or
// what they do (the Hub also searches descriptions); 연결됨 shows only the connected ones. A tap
// opens the agent to connect or manage it.
import { Search } from "lucide-react"
import { useEffect, useState } from "react"

import { motion, rise } from "@workspace/core/components/motion"

import { useApi } from "@workspace/core/api"
import { CATEGORIES, OTHER, byPopularity, categoryOf } from "@workspace/core/categories"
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

/** What the screen lists: the app's current copy of each agent, without LG Home Agent or removed ones. */
function visible(found: Agent[], agents: Agent[] | null) {
  const current = new Map(agents?.map((a) => [a.id, a]))
  return found.map((a) => current.get(a.id) ?? a).filter((a) => !a.removed && a.id !== "root")
}

const byOrder = (a: Agent, b: Agent) => order(a) - order(b) || displayName(a).localeCompare(displayName(b), "ko")

function Grid({ cards, onSelect }: { cards: Agent[]; onSelect: (a: Agent) => void }) {
  return (
    <div className="grid grid-cols-2 gap-3">
      {cards.map((agent, i) => <AgentCard key={agent.id} agent={agent} onSelect={onSelect} index={i} />)}
    </div>
  )
}

function Status({ children }: { children: React.ReactNode }) {
  return <p role="status" className="px-1 text-xs text-muted-foreground tabular-nums">{children}</p>
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="py-10 text-center text-sm text-muted-foreground">{children}</p>
}

function Section({ title, children }: { title: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="grid gap-2.5">
      <h2 className="px-1 text-[15px] font-medium">{title}</h2>
      {children}
    </section>
  )
}

function SearchResults({ term, agents, onSelect }: { term: string; agents: Agent[] | null; onSelect: (a: Agent) => void }) {
  const search = useApi<Agent[]>(`hub/agents?q=${encodeURIComponent(term)}`)
  if (search.error) return (
    <div role="alert" className="grid justify-items-center gap-3 py-12 text-sm text-muted-foreground">
      {search.error.message}
      <Button variant="outline" onClick={search.reload}>다시 시도</Button>
    </div>
  )
  if (!search.data) return <Loading />
  // The Hub searches what it stores; add the localized display names it doesn't.
  const found = search.data
  const localized = (agents ?? []).filter((a) => displayName(a).toLowerCase().includes(term.toLowerCase()) && !found.some((r) => r.id === a.id))
  const cards = visible([...found, ...localized], agents).sort(byOrder)
  return (
    <>
      <Status>검색 결과 {cards.length}개</Status>
      {cards.length === 0 && <Empty>찾는 에이전트가 없어요. 하는 일로 찾아보세요</Empty>}
      <Grid cards={cards} onSelect={onSelect} />
    </>
  )
}

function Loading() {
  return (
    <div aria-label="에이전트 불러오는 중" className="grid grid-cols-2 gap-3">
      {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-36 rounded-2xl" />)}
    </div>
  )
}

/** Without a search: the most popular, then every agent under its group's heading. */
function Overview({ all, onSelect }: { all: Agent[]; onSelect: (a: Agent) => void }) {
  const popular = [...all].sort(byPopularity).slice(0, 4)
  const groups = [...CATEGORIES, OTHER]
    .map((c) => ({ c, cards: all.filter((a) => categoryOf(a).id === c.id).sort(byPopularity) }))
    .filter(({ cards }) => cards.length > 0)
  return (
    <div className="grid gap-7">
      <Section title="인기 에이전트"><Grid cards={popular} onSelect={onSelect} /></Section>
      {groups.map(({ c, cards }) => (
        <Section
          key={c.id}
          title={
            <span className="flex items-center gap-2">
              <span className={cn("grid size-6 place-items-center rounded-md", c.tone)}><c.icon className="size-3.5" strokeWidth={2} /></span>
              {c.label}
              <span className="text-muted-foreground tabular-nums">{cards.length}</span>
            </span>
          }
        >
          <Grid cards={cards} onSelect={onSelect} />
        </Section>
      ))}
    </div>
  )
}

const FILTERS = [["all", "전체"], ["connected", "연결됨"]] as const

export function AgentCatalog({ agents, error, onRetry, onSelect, query, onQuery, connectedOnly, onConnectedOnly, autoFocus = false }: CatalogProps & {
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
  const all = agents ? visible(agents, agents) : null
  let content: React.ReactNode
  if (term) content = <SearchResults key={term} term={term} agents={agents} onSelect={onSelect} />
  else if (error && !agents) content = (
    <div role="alert" className="grid justify-items-center gap-3 py-12 text-sm text-muted-foreground">
      {error.message}
      <Button variant="outline" onClick={onRetry}>다시 시도</Button>
    </div>
  )
  else if (!all) content = <Loading />
  else if (connectedOnly) {
    const cards = all.filter((a) => a.connected).sort(byOrder)
    content = (
      <>
        <Status>연결된 에이전트 {cards.length}개</Status>
        {cards.length === 0 && <Empty>아직 연결된 에이전트가 없어요</Empty>}
        <Grid cards={cards} onSelect={onSelect} />
      </>
    )
  } else content = <Overview all={all} onSelect={onSelect} />
  return (
    <section className="grid content-start gap-3" aria-label="허브의 에이전트">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.5} />
        <input type="search" value={query} onChange={(e) => onQuery(e.target.value)} autoFocus={autoFocus} placeholder="어떤 에이전트를 찾으세요?" aria-label="에이전트 검색" className="h-11 w-full rounded-xl border bg-card pr-3 pl-10 text-base outline-none placeholder:text-muted-foreground focus:border-primary/40" />
      </div>
      {!term && (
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
      )}
      {content}
    </section>
  )
}
