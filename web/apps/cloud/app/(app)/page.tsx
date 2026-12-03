"use client"

// Agent Cloud home: search, then a way into Agent Studio, then the most-starred shared agents and the
// agents running this home.
import { ArrowRight, Search, Share2 } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useState } from "react"

import { AgentCard } from "@workspace/core/components/agent-card"
import { AgentAvatar, Status } from "@workspace/core/components/bits"
import { LogoMark } from "@workspace/core/components/logo"
import { MakeAgentCard } from "@workspace/core/components/make-agent-card"
import { agentNote, displayName } from "@workspace/core/labels"
import { Button } from "@workspace/ui/components/button"
import { Card, CardContent } from "@workspace/ui/components/card"
import { Input } from "@workspace/ui/components/input"
import { Skeleton } from "@workspace/ui/components/skeleton"

import { useData } from "@/components/data"

const QUICK = ["운동", "식단", "건강", "수면", "거실"]

export default function Home() {
  const { agents, popular, devices, online, openAgent, reload } = useData()
  const router = useRouter()
  const [q, setQ] = useState("")
  const running = (agents ?? []).filter((a) => a.connected)
  // What this account made, newest first: a Studio agent shows here as soon as it is approved,
  // before anyone installs or shares it.
  const made = (agents ?? []).filter((a) => a.mine).sort((a, b) => b.created_at.localeCompare(a.created_at))
  const search =(term: string) => router.push(term ? `/explore?q=${encodeURIComponent(term)}` : "/explore")

  return (
    <div className="grid gap-10">
      <Card className="overflow-hidden py-10">
        <CardContent className="grid justify-items-center gap-5 text-center">
          <div className="grid justify-items-center gap-2">
            <LogoMark className="mb-2 size-14" />
            <h1 className="text-4xl font-medium sm:text-5xl">Agent Cloud</h1>
            <p className="text-muted-foreground">LG Home Agent와 함께 일할 에이전트를 찾고, 만들고, 우리 집에 연결해요</p>
          </div>
          <form className="flex w-full max-w-xl gap-2" role="search" onSubmit={(e) => { e.preventDefault(); search(q.trim()) }}>
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="어떤 에이전트를 찾으세요?" className="h-11 rounded-xl pl-10 text-base" aria-label="에이전트 검색" />
            </div>
            <Button type="submit" className="h-11 rounded-xl px-5">검색</Button>
          </form>
          <div className="flex flex-wrap justify-center gap-2">
            {QUICK.map((w) => <Button key={w} variant="outline" size="sm" className="rounded-full" onClick={() => search(w)}>{w}</Button>)}
            <Button variant="secondary" size="sm" className="rounded-full text-primary" onClick={() => search("")}>전체 카탈로그 <ArrowRight /></Button>
          </div>
          <dl className="grid w-full max-w-xl grid-cols-3 gap-2">
            {[
              ["연결된 에이전트", running.length],
              ["공유된 에이전트", popular?.length ?? 0],
              ["집의 기기", devices?.length ?? 0],
            ].map(([k, v]) => (
              <div key={k as string} className="rounded-xl bg-muted p-3">
                <dt className="text-xs text-muted-foreground">{k}</dt>
                <dd className="text-2xl font-medium tabular-nums">{agents ? v : "–"}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>

      <MakeAgentCard className="py-8" onOpen={() => router.push("/studio")} />

      {made.length > 0 && (
        <section className="grid gap-4">
          <div className="flex items-center justify-between">
            <h2 className="text-xl font-medium">내가 만든 에이전트 <span className="ml-1 text-sm font-medium text-muted-foreground">{made.length}</span></h2>
            <Button variant="ghost" size="sm" asChild><Link href="/my">전체 보기 <ArrowRight /></Link></Button>
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {made.slice(0, 6).map((a) => <AgentCard key={a.id} agent={a} onOpen={(x) => openAgent(x.id)} onChanged={reload} />)}
          </div>
        </section>
      )}

      <section className="grid gap-4">
        <div className="flex items-center justify-between">
          <h2 className="text-xl font-medium">인기 에이전트</h2>
          <Button variant="ghost" size="sm" asChild><Link href="/explore">전체 보기 <ArrowRight /></Link></Button>
        </div>
        {popular && popular.length === 0 && (
          <Card className="border-dashed">
            <CardContent className="grid justify-items-center gap-3 py-6 text-center text-sm text-muted-foreground">
              <Share2 className="size-6" />
              아직 공유된 에이전트가 없어요. Studio에서 만들고 카탈로그에 공유해 보세요.
              <Button asChild size="sm"><Link href="/studio">Agent Studio 열기</Link></Button>
            </CardContent>
          </Card>
        )}
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {!popular && [0, 1, 2].map((i) => <Skeleton key={i} className="h-56 rounded-xl" />)}
          {(popular ?? []).slice(0, 6).map((a) => <AgentCard key={a.id} agent={a} onOpen={(x) => openAgent(x.id)} onChanged={reload} />)}
        </div>
      </section>

      <section className="grid gap-4">
        <h2 className="text-xl font-medium">우리 집 에이전트 <span className="ml-1 text-sm font-medium text-muted-foreground">{running.length}</span></h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {!agents && [0, 1, 2].map((i) => <Skeleton key={i} className="h-16 rounded-xl" />)}
          {running.map((a) => (
            <button key={a.id} type="button" onClick={() => openAgent(a.id)} className="flex items-center gap-3 rounded-xl border bg-card p-3 text-left transition hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-md">
              <AgentAvatar agent={a} />
              <span className="grid min-w-0 flex-1">
                <strong className="truncate text-sm">{displayName(a)}</strong>
                <small className="truncate text-xs text-muted-foreground">{agentNote(a) || "에이전트"}</small>
              </span>
              <Status online={online[a.id]} />
            </button>
          ))}
        </div>
      </section>
    </div>
  )
}
