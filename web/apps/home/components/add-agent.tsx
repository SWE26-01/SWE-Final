"use client"

// Adding an agent, three ways (the hub's 에이전트 추가): make one in Agent Studio, find one in the
// Agent Hub and connect it, or attach one the person runs themselves (a desktop agent, their own A2A
// agent) straight to the home by its address: LG Home Agent's runner reads its A2A Agent Card there
// and keeps it (Hub /home/custom-agents only passes the request on); LG Home Agent then asks it in
// the chat. The home reads the address from where it runs: the agent must be on the home's network.
import { Blocks, ChevronRight, Loader2, MonitorSmartphone, Search, Unplug } from "lucide-react"
import { useState } from "react"

import { ApiError, api, useApi } from "@workspace/core/api"
import { motion, rise } from "@workspace/core/components/motion"
import type { CustomAgent as Attached } from "@workspace/core/types"
import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@workspace/ui/components/drawer"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"
import { cn } from "@workspace/ui/lib/utils"

const WAYS = [
  { id: "studio", icon: Blocks, tone: "bg-primary/10 text-primary", title: "Agent Studio로 만들기", line: "말로 설명하면 Studio가 만들어 줘요" },
  { id: "hub", icon: Search, tone: "bg-sky-500/10 text-sky-600 dark:text-sky-400", title: "Agent Hub에서 찾아 추가", line: "인기·카테고리별로 둘러보고 연결해요" },
  { id: "custom", icon: MonitorSmartphone, tone: "bg-violet-500/10 text-violet-600 dark:text-violet-400", title: "커스텀 에이전트 등록", line: "직접 돌리는 A2A 에이전트를 주소로 우리 집에 바로 붙여요 (예: 데스크톱 에이전트)" },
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

/** Why the home did not take the address, in words the person can act on (the home's reasons are short English lines). */
function refusal(err: unknown): string {
  if (!(err instanceof ApiError)) return (err as Error).message
  const why = typeof err.detail?.message === "string" ? err.detail.message : ""
  if (err.reasonCode === "HOME_UNREACHABLE" || err.reasonCode === "HOME_UNAVAILABLE") return "우리 집(LG Home Agent)이 지금 답하지 않아요. 잠시 뒤 다시 해 주세요"
  if (err.reasonCode === "CUSTOM_AGENTS_FULL") return "우리 집에 붙일 수 있는 커스텀 에이전트가 가득 찼어요. 쓰지 않는 것을 먼저 떼어 주세요"
  if (/does not read/.test(why)) return "우리 집이 읽지 않는 주소예요 (클라우드 내부용 주소)"
  if (/cannot find/.test(why)) return "우리 집이 이 주소를 찾지 못했어요. 주소를 확인해 주세요"
  if (/cannot reach/.test(why)) return "우리 집이 이 주소에 닿지 못했어요. 에이전트가 켜져 있고 집과 같은 네트워크에 있는지 확인해 주세요"
  const answered = why.match(/answered (\d+)/)
  if (answered) return `이 주소가 ${answered[1]}(으)로 답했어요. Agent Card 주소가 맞는지 확인해 주세요`
  if (/A2A 1\.0/.test(why)) return "A2A v1.0 에이전트가 아니에요. 카드에 A2A 1.0 JSON-RPC 주소가 있어야 해요"
  if (/too large/.test(why)) return "Agent Card가 너무 커요"
  if (/must start with http/.test(why)) return "주소는 http:// 또는 https://로 시작해야 해요"
  if (/JSON|no name/.test(why)) return "이 주소에서 A2A Agent Card를 읽지 못했어요"
  return err.message
}

const STEPS = ["에이전트 주소 넣기", "LG Home Agent가 카드 읽기", "우리 집에 붙음"]

export function CustomAgent({ onChanged }: { onChanged?: () => void }) {
  const kept = useApi<{ agents: Attached[] }>("hub/home/custom-agents")
  const [url, setUrl] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [added, setAdded] = useState<Attached | null>(null)
  const [detaching, setDetaching] = useState<string | null>(null)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!url.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      setAdded(await api<Attached>("hub/home/custom-agents", { method: "POST", body: { url: url.trim() } }))
      setUrl("")
      void kept.reload()
      onChanged?.()
    } catch (err) {
      setError(refusal(err))
    } finally {
      setBusy(false)
    }
  }
  const detach = async (id: string) => {
    setDetaching(id)
    try {
      await api(`hub/home/custom-agents/${id}`, { method: "DELETE" })
      if (added?.id === id) setAdded(null)
      void kept.reload()
      onChanged?.()
    } catch (err) {
      setError(refusal(err))
    } finally {
      setDetaching(null)
    }
  }
  const step = added ? 2 : busy ? 1 : 0
  const list = kept.data?.agents ?? []
  return (
    <div className="grid gap-5 break-keep">
      <motion.section {...rise(0)} className="flex gap-3 rounded-2xl border bg-card p-4">
        <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-violet-500/10 text-violet-600 dark:text-violet-400"><MonitorSmartphone className="size-5" strokeWidth={1.75} /></span>
        <div className="grid gap-1.5 text-sm">
          <p className="font-medium">직접 돌리는 에이전트를 우리 집에 바로 붙여요</p>
          <ul className="grid list-disc gap-1 pl-4 text-xs leading-relaxed text-muted-foreground">
            <li>LG Home Agent가 이 주소에서 에이전트의 A2A Agent Card를 직접 읽어 우리 집에 붙여요. Agent Hub에는 올라가지 않아요</li>
            <li>우리 집이 들어갈 수 있는 주소여야 해요. 집과 같은 네트워크의 주소예요 (예: http://192.168.0.12:9200)</li>
            <li>붙이면 채팅에서 LG Home Agent가 이 에이전트에게 물어보고 답을 전해 줘요. 기기는 바꾸지 않아요</li>
          </ul>
        </div>
      </motion.section>

      <ol className="grid grid-cols-3 gap-2" aria-label="붙이는 순서">
        {STEPS.map((s, i) => (
          <li key={s} className={cn("grid justify-items-center gap-1.5 rounded-xl border px-2 py-2.5 text-center text-xs", i <= step ? "border-primary/30 bg-primary/5 text-foreground" : "bg-card text-muted-foreground")}>
            <span className={cn("grid size-5 place-items-center rounded-full text-[11px] font-semibold tabular-nums", i <= step ? "bg-primary text-primary-foreground" : "bg-muted")}>{i + 1}</span>
            {s}
          </li>
        ))}
      </ol>

      <form onSubmit={submit} className="grid gap-2">
        <Label htmlFor="custom-agent-url">에이전트 주소</Label>
        <Input id="custom-agent-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://192.168.0.12:9200" inputMode="url" autoComplete="off" spellCheck={false} className="h-11 bg-card text-base" />
        <p className="text-xs text-muted-foreground">Agent Card 주소(…/.well-known/agent-card.json)를 넣어도 돼요</p>
        {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
        {added && !error && <p className="text-sm font-medium text-emerald-600 dark:text-emerald-400">{added.name}을(를) 우리 집에 붙였어요. 채팅에서 LG Home Agent에게 물어보세요</p>}
        <Button type="submit" className="mt-1 h-11" disabled={busy || !url.trim()}>
          {busy ? <><Loader2 className="animate-spin" />LG Home Agent가 카드를 읽는 중</> : "우리 집에 붙이기"}
        </Button>
      </form>

      <section className="grid gap-2" aria-label="우리 집에 붙은 커스텀 에이전트">
        <h2 className="px-1 text-[15px] font-medium">우리 집에 붙은 에이전트 <span className="ml-1 text-muted-foreground tabular-nums">{list.length}</span></h2>
        {kept.error && !kept.data && <p className="rounded-2xl border border-dashed px-4 py-5 text-center text-sm text-muted-foreground">{refusal(kept.error)}</p>}
        {kept.data && list.length === 0 && <p className="rounded-2xl border border-dashed px-4 py-5 text-center text-sm text-muted-foreground">아직 없어요</p>}
        {list.length > 0 && (
          <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
            {list.map((a, i) => (
              <motion.li key={a.id} {...rise(i)} className="flex items-center gap-3 px-3.5 py-3">
                <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-violet-500/10 text-violet-600 dark:text-violet-400"><MonitorSmartphone className="size-5" strokeWidth={1.75} /></span>
                <span className="grid min-w-0 flex-1">
                  <span className="truncate text-sm font-medium">{a.name}</span>
                  <span className="truncate text-xs text-muted-foreground">{a.skills.length ? a.skills.slice(0, 2).map((s) => s.name).join(" · ") : a.description || a.card_url}</span>
                </span>
                <Button variant="ghost" size="sm" className="text-muted-foreground" disabled={detaching === a.id} onClick={() => void detach(a.id)} aria-label={`${a.name} 떼기`}>
                  {detaching === a.id ? <Loader2 className="animate-spin" /> : <Unplug />}떼기
                </Button>
              </motion.li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
