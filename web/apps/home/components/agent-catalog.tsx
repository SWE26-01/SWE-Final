"use client"

// The Hub catalog inside the app's 허브 tab: every agent this person may see, searchable by name or
// what it does (the Hub also searches descriptions). A tap opens the agent to connect or manage it.
import { Check, Search } from "lucide-react"
import { useEffect, useState } from "react"

import { useApi } from "@workspace/core/api"
import { AgentAvatar } from "@workspace/core/components/bits"
import { agentNote, displayName } from "@workspace/core/labels"
import type { Agent } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Skeleton } from "@workspace/ui/components/skeleton"

type CatalogProps = {
  agents: Agent[] | null
  error: Error | null
  onRetry: () => void
  onSelect: (agent: Agent) => void
}

function Results({ agents, error, onRetry, onSelect, term }: CatalogProps & { term: string }) {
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
      {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-36 rounded-xl" />)}
    </div>
  )
  // The Hub searches what it stores; add the localized display names it doesn't.
  const localized = term ? (agents ?? []).filter((a) => displayName(a).toLowerCase().includes(term.toLowerCase()) && !results.some((r) => r.id === a.id)) : []
  const current = new Map(agents?.map((a) => [a.id, a]))
  const cards = [...results, ...localized].map((a) => current.get(a.id) ?? a).filter((a) => !a.removed && a.id !== "root")
  return (
    <>
      <p role="status" className="px-1 text-xs text-muted-foreground tabular-nums">{term ? "검색 결과" : "허브의 에이전트"} {cards.length}개</p>
      {cards.length === 0 && <p className="py-10 text-center text-sm text-muted-foreground">{term ? "찾는 에이전트가 없어요. 하는 일로 찾아보세요" : "등록된 에이전트가 없어요"}</p>}
      <div className="grid grid-cols-2 gap-3">
        {cards.map((agent) => (
          <button key={agent.id} type="button" onClick={() => onSelect(agent)} className="flex min-w-0 flex-col items-start gap-3 rounded-xl border bg-card p-4 text-left transition-colors hover:bg-accent/40 focus-visible:outline-2 focus-visible:outline-primary">
            <AgentAvatar agent={agent} size="md" />
            <span className="grid w-full gap-1">
              <span className="text-sm leading-snug font-medium break-words">{displayName(agent)}</span>
              <span className="line-clamp-2 text-xs leading-relaxed text-muted-foreground">{agent.description || agentNote(agent)}</span>
            </span>
            <span className="mt-auto flex items-center gap-1 text-xs text-muted-foreground">
              {agent.connected ? <><Check className="size-3.5 text-primary" strokeWidth={2} />연결됨</> : "연결하기"}
            </span>
          </button>
        ))}
      </div>
    </>
  )
}

export function AgentCatalog({ query, onQuery, ...props }: CatalogProps & { query: string; onQuery: (value: string) => void }) {
  const [term, setTerm] = useState(query.trim())
  useEffect(() => {
    const timeout = window.setTimeout(() => setTerm(query.trim()), 220)
    return () => window.clearTimeout(timeout)
  }, [query])
  return (
    <section className="grid content-start gap-3">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.5} />
        <input type="search" value={query} onChange={(e) => onQuery(e.target.value)} placeholder="이름이나 하는 일" aria-label="에이전트 검색" className="h-11 w-full rounded-xl border bg-card pr-3 pl-10 text-base outline-none placeholder:text-muted-foreground focus:border-primary/40" />
      </div>
      <Results key={term} term={term} {...props} />
    </section>
  )
}
