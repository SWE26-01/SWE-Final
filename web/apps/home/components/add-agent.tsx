"use client"

// Adding an agent, three ways (the hub's 에이전트 추가): make one in Agent Studio, find one in the
// Agent Hub and connect it, or register one the person runs themselves (a desktop agent, their own
// A2A agent) by its address: the Hub reads its A2A Agent Card (POST /agents/discover), keeps it for
// this person only, and the person connects it with the permissions they approve.
import { Blocks, ChevronRight, Loader2, MonitorSmartphone, Search } from "lucide-react"
import { useState } from "react"

import { ApiError, api } from "@workspace/core/api"
import { motion, rise } from "@workspace/core/components/motion"
import { agentIcon } from "@workspace/core/icons"
import { displayName } from "@workspace/core/labels"
import { toneOf } from "@workspace/core/tones"
import type { Agent } from "@workspace/core/types"
import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@workspace/ui/components/drawer"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"
import { cn } from "@workspace/ui/lib/utils"

const WAYS = [
  { id: "studio", icon: Blocks, tone: "bg-primary/10 text-primary", title: "Agent Studio로 만들기", line: "말로 설명하면 Studio가 만들어 줘요" },
  { id: "hub", icon: Search, tone: "bg-sky-500/10 text-sky-600 dark:text-sky-400", title: "Agent Hub에서 찾아 추가", line: "인기·카테고리별로 둘러보고 연결해요" },
  { id: "custom", icon: MonitorSmartphone, tone: "bg-violet-500/10 text-violet-600 dark:text-violet-400", title: "커스텀 에이전트 등록", line: "직접 돌리는 A2A 에이전트를 주소로 등록해요 (예: 데스크톱 에이전트)" },
] as const

export type AddWay = (typeof WAYS)[number]["id"]

export function AddAgentSheet({ onPick, onClose }: { onPick: (way: AddWay) => void; onClose: () => void }) {
  return (
    <Drawer open onOpenChange={(open) => !open && onClose()}>
      <DrawerContent className="mx-auto max-w-lg">
        <DrawerHeader className="text-left">
          <DrawerTitle>에이전트 추가</DrawerTitle>
          <DrawerDescription>어떻게 추가할까요?</DrawerDescription>
        </DrawerHeader>
        <ul className="grid gap-2 px-4 pb-6">
          {WAYS.map((w, i) => (
            <motion.li key={w.id} {...rise(i)}>
              <button type="button" onClick={() => onPick(w.id)} className="flex w-full items-center gap-3 rounded-2xl border bg-card p-3.5 text-left transition-colors hover:bg-accent/40">
                <span className={cn("grid size-11 shrink-0 place-items-center rounded-xl", w.tone)}><w.icon className="size-5" strokeWidth={1.75} /></span>
                <span className="grid min-w-0 flex-1 gap-0.5">
                  <span className="text-[15px] font-medium">{w.title}</span>
                  <span className="text-xs break-keep text-muted-foreground">{w.line}</span>
                </span>
                <ChevronRight className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.75} />
              </button>
            </motion.li>
          ))}
        </ul>
      </DrawerContent>
    </Drawer>
  )
}

/** Why the Hub did not take the address, in words the person can act on. */
function refusal(err: unknown): string {
  if (!(err instanceof ApiError)) return (err as Error).message
  const why = typeof err.detail?.message === "string" ? err.detail.message : ""
  if (err.reasonCode === "HOST_NOT_ALLOWED") return "Agent Hub가 아직 이 주소를 받지 않아요. 지금은 허용된 주소의 에이전트만 등록할 수 있어요"
  if (err.reasonCode === "INVALID_CARD") return `이 주소에서 A2A Agent Card를 읽지 못했어요${why ? ` (${why})` : ""}. 주소와 에이전트가 켜져 있는지 확인해 주세요`
  if (err.reasonCode === "AGENT_EXISTS") return "같은 이름의 에이전트가 이미 등록돼 있어요. 에이전트 검색에서 찾아 연결해 주세요"
  return err.message
}

const STEPS = ["에이전트 주소 넣기", "Agent Card 읽고 등록", "권한 승인하고 연결"]

export function CustomAgent({ onConnect }: { onConnect: (agent: Agent) => void }) {
  const [url, setUrl] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [added, setAdded] = useState<Agent | null>(null)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!url.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      setAdded(await api<Agent>("hub/agents/discover", { method: "POST", body: { card_url: url.trim() } }))
    } catch (err) {
      setError(refusal(err))
    } finally {
      setBusy(false)
    }
  }
  const step = added ? 2 : 0
  return (
    <div className="grid gap-5 break-keep">
      <motion.section {...rise(0)} className="flex gap-3 rounded-2xl border bg-card p-4">
        <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-violet-500/10 text-violet-600 dark:text-violet-400"><MonitorSmartphone className="size-5" strokeWidth={1.75} /></span>
        <div className="grid gap-1.5 text-sm">
          <p className="font-medium">내 컴퓨터나 서버에서 돌리는 에이전트를 등록해요</p>
          <ul className="grid list-disc gap-1 pl-4 text-xs leading-relaxed text-muted-foreground">
            <li>A2A v1.0 Agent Card를 보여 주는 에이전트면 돼요. 예: 데스크톱 에이전트, 직접 만든 에이전트</li>
            <li>Agent Hub가 들어갈 수 있는 주소여야 해요. 내 컴퓨터라면 터널(예: cloudflared)로 공개 주소를 만들어요</li>
            <li>등록하면 나에게만 보이고, 기기나 다른 에이전트의 정보는 연결할 때 승인한 것만 써요</li>
          </ul>
        </div>
      </motion.section>

      <ol className="grid grid-cols-3 gap-2" aria-label="등록 순서">
        {STEPS.map((s, i) => (
          <li key={s} className={cn("grid justify-items-center gap-1.5 rounded-xl border px-2 py-2.5 text-center text-xs", i <= step ? "border-primary/30 bg-primary/5 text-foreground" : "bg-card text-muted-foreground")}>
            <span className={cn("grid size-5 place-items-center rounded-full text-[11px] font-semibold tabular-nums", i <= step ? "bg-primary text-primary-foreground" : "bg-muted")}>{i + 1}</span>
            {s}
          </li>
        ))}
      </ol>

      {added ? (
        <motion.section {...rise(0)} className="grid gap-3 rounded-2xl border bg-card p-4">
          <p className="text-sm font-medium text-emerald-600 dark:text-emerald-400">등록했어요. 이제 연결하면 써요</p>
          <AddedAgent agent={added} />
          <div className="flex gap-2">
            <Button className="flex-1" onClick={() => onConnect(added)}>권한 확인하고 연결하기</Button>
            <Button variant="outline" onClick={() => { setAdded(null); setUrl("") }}>다른 에이전트</Button>
          </div>
        </motion.section>
      ) : (
        <form onSubmit={submit} className="grid gap-2">
          <Label htmlFor="custom-agent-url">에이전트 주소</Label>
          <Input id="custom-agent-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://my-agent.example.com" inputMode="url" autoComplete="off" spellCheck={false} className="h-11 bg-card text-base" />
          <p className="text-xs text-muted-foreground">Agent Card 주소(…/.well-known/agent-card.json)를 넣어도 돼요</p>
          {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
          <Button type="submit" className="mt-1 h-11" disabled={busy || !url.trim()}>
            {busy ? <><Loader2 className="animate-spin" />Agent Card 읽는 중</> : "Agent Card 읽고 등록"}
          </Button>
        </form>
      )}
    </div>
  )
}

function AddedAgent({ agent }: { agent: Agent }) {
  const Icon = agentIcon(agent)
  const skills = agent.abilities ?? []
  return (
    <div className="flex gap-3 rounded-xl bg-muted/50 p-3">
      <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl", toneOf(agent.id).icon)}><Icon className="size-5" strokeWidth={1.75} /></span>
      <div className="grid min-w-0 gap-0.5 text-sm">
        <span className="truncate font-medium">{displayName(agent)}</span>
        {agent.description && <span className="line-clamp-2 text-xs text-muted-foreground">{agent.description}</span>}
        <span className="text-xs text-muted-foreground">카드에 적힌 기능 {skills.length}가지{skills.length ? ` · ${skills.slice(0, 2).map((s) => s.name).join(", ")}` : ""}</span>
      </div>
    </div>
  )
}
