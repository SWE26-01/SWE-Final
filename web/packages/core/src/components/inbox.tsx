"use client"

// The person's conversation with their agents (Hub GET /inbox, oldest first): what the agents tell
// them, and proposals they accept or decline (POST /inbox/{id}/accept|decline; the Hub then resumes
// the agent's waiting task). Only the agent's text and the proposal's own fields are shown, as text:
// the Markdown component renders no links and no HTML. The smart home app shows it as a phone chat,
// Agent Cloud as the scenario's transcript.
import { Check, CircleAlert, Hourglass, Loader2, MessageCircle, RefreshCw, ShieldCheck, X, type LucideIcon } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { Badge } from "@workspace/ui/components/badge"
import { Button } from "@workspace/ui/components/button"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

import { type ApiError, api, useApi } from "../api.ts"
import { agentIconOf } from "../icons.tsx"
import { MEDICAL_NOTE, clockText, codeText, nameOf } from "../labels.ts"
import type { Agent, InboxItem, Proposal } from "../types.ts"
import { Markdown } from "./markdown.tsx"

export const INBOX_POLL = 2000

/** Hub GET /inbox: the latest 50, of one scenario run when `run` is given. */
export const inboxPath = (run?: string | null) => `hub/inbox?limit=50${run ? `&run=${encodeURIComponent(run)}` : ""}`

/** Poll the inbox. The smart home app polls once (unread dot, toasts) and hands the result to <Inbox feed>. */
export function useInbox(run?: string | null, { enabled = true }: { enabled?: boolean } = {}) {
  return useApi<InboxItem[]>(enabled ? inboxPath(run) : null, { interval: INBOX_POLL })
}

export type InboxFeed = ReturnType<typeof useInbox>

const TONES: Record<string, string> = {
  workout: "bg-orange-500/15 text-orange-600 dark:text-orange-400",
  diet: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400",
  health: "bg-rose-500/15 text-rose-600 dark:text-rose-400",
}
/** Each agent keeps its colour, so a glance tells who is talking. */
export const agentTone = (id: string) => TONES[id] ?? "bg-primary/10 text-primary"

type Decision = "accept" | "decline"

function ResultLine({ result }: { result: NonNullable<Proposal["result"]> }) {
  const ok = result.accepted && result.reason_code === "OK"
  const declined = result.reason_code === "DECLINED"
  const head = ok
    ? "실행했어요"
    : declined
      ? "실행하지 않았어요"
      : result.accepted && result.reason_code === "PARTIAL"
        ? "일부만 실행했어요"
        : `실행하지 못했어요 · ${codeText(result.reason_code)}`
  return (
    <p className={cn("flex items-start gap-1.5 text-sm", ok ? "text-primary" : declined ? "text-muted-foreground" : "text-amber-700 dark:text-amber-400")}>
      {ok ? <Check className="mt-0.5 size-4 shrink-0" /> : <CircleAlert className="mt-0.5 size-4 shrink-0" />}
      <span>
        <strong className="font-semibold">{head}</strong>
        {result.message && <span className="text-foreground/80"> · {result.message}</span>}
      </span>
    </p>
  )
}

function Answered({ proposal }: { proposal: Proposal }) {
  if (proposal.status === "expired") {
    return <Badge variant="secondary"><Hourglass />만료됨 · 답하지 않은 제안</Badge>
  }
  const accepted = proposal.status === "accepted"
  const at = clockText(proposal.decided_at)
  return (
    <div className="grid gap-1.5">
      <Badge variant={accepted ? "default" : "secondary"}>
        {accepted ? <Check /> : <X />}
        {accepted ? "수락함" : "거절함"}
        {at && ` · ${at}`}
      </Badge>
      {accepted && !proposal.result && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" />에이전트가 이어서 실행하고 있어요…</p>
      )}
      {proposal.result && <ResultLine result={proposal.result} />}
    </div>
  )
}

function ProposalCard({ item, busy, onAnswer }: { item: InboxItem; busy?: Decision; onAnswer: (item: InboxItem, decision: Decision) => void }) {
  const p = item.proposal!
  const pending = p.status === "pending"
  return (
    <section
      aria-label={`제안: ${p.title}`}
      className={cn(
        "grid max-w-md gap-2 rounded-2xl border bg-card p-3",
        pending ? "border-primary/40 shadow-sm ring-4 ring-primary/5" : "border-border",
        p.status === "expired" && "opacity-60",
      )}
    >
      <span className="text-[11px] font-bold tracking-wide text-primary">제안</span>
      <strong className="text-[15px] leading-snug">{p.title}</strong>
      {p.steps.length > 0 && (
        <ol className="grid list-decimal gap-0.5 pl-5 text-sm text-foreground/80">
          {p.steps.map((step, i) => <li key={i}>{step}</li>)}
        </ol>
      )}
      {pending ? (
        <div className="flex gap-2 pt-1">
          <Button className="h-9 flex-1" disabled={Boolean(busy)} onClick={() => onAnswer(item, "accept")}>
            {busy === "accept" ? <Loader2 className="animate-spin" /> : <Check />}수락
          </Button>
          <Button variant="outline" className="h-9 flex-1" disabled={Boolean(busy)} onClick={() => onAnswer(item, "decline")}>
            {busy === "decline" ? <Loader2 className="animate-spin" /> : <X />}거절
          </Button>
        </div>
      ) : (
        <Answered proposal={p} />
      )}
    </section>
  )
}

function Message({ item, agents, compact, busy, onAnswer }: {
  item: InboxItem; agents?: Agent[] | null; compact: boolean; busy?: Decision; onAnswer: (item: InboxItem, decision: Decision) => void
}) {
  const Icon = agentIconOf(item.from)
  const time = item.clock ?? clockText(item.ts)
  return (
    <li className="flex items-start gap-2.5">
      <span className={cn("grid shrink-0 place-items-center rounded-xl", compact ? "size-8" : "size-9", agentTone(item.from))} aria-hidden="true">
        <Icon className="size-4" />
      </span>
      <div className="grid min-w-0 flex-1 gap-1.5">
        <p className="flex items-baseline gap-2">
          <strong className="truncate text-sm">{nameOf(item.from, agents)}</strong>
          {time && <time dateTime={item.ts} className="text-xs text-muted-foreground tabular-nums">{time}</time>}
        </p>
        {item.text && (
          <div className={cn("w-fit max-w-full rounded-2xl rounded-tl-md bg-muted/70 px-3 py-2", compact && "[&_.text-sm]:text-[13px]")}>
            <Markdown text={item.text} />
          </div>
        )}
        {item.proposal && <ProposalCard item={item} busy={busy} onAnswer={onAnswer} />}
      </div>
    </li>
  )
}

function Note({ icon: Icon, title, children, action }: { icon: LucideIcon; title: string; children?: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="grid h-full min-h-48 place-content-center justify-items-center gap-2 px-6 py-10 text-center">
      <span className="grid size-11 place-items-center rounded-2xl bg-primary/10 text-primary"><Icon className="size-5" /></span>
      <strong className="text-sm">{title}</strong>
      {children && <p className="max-w-64 text-xs text-muted-foreground">{children}</p>}
      {action}
    </div>
  )
}

/**
 * The conversation. `run` keeps one scenario run (Agent Cloud's transcript); without it, everything,
 * with a line where a new run starts. `feed` reuses a poll the page already makes (useInbox).
 */
export function Inbox({ variant = "phone", run, feed, agents, className }: {
  variant?: "phone" | "panel"
  run?: string | null
  feed?: InboxFeed
  agents?: Agent[] | null
  className?: string
}) {
  const own = useInbox(run, { enabled: !feed })
  const { data, error, reload } = feed ?? own
  const [answers, setAnswers] = useState<Record<string, InboxItem>>({})
  const [busy, setBusy] = useState<Record<string, Decision>>({})
  const list = useRef<HTMLDivElement>(null)
  const stick = useRef(true) // follow new messages while the person is at the bottom
  const loaded = useRef(false)
  const compact = variant === "panel"

  // The Hub's answer to a click shows at once; a poll that has not caught up yet does not undo it.
  const items = useMemo(
    () =>
      [...(data ?? [])]
        .sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
        .map((it) => (answers[it.id] && it.proposal?.status === "pending" ? answers[it.id]! : it)),
    [data, answers],
  )

  useEffect(() => {
    const el = list.current
    if (!el || !stick.current || items.length === 0) return
    const smooth = loaded.current && !window.matchMedia("(prefers-reduced-motion: reduce)").matches
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" })
    loaded.current = true
  }, [items])

  const onScroll = () => {
    const el = list.current
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  const answer = async (item: InboxItem, decision: Decision) => {
    if (busy[item.id]) return
    setBusy((b) => ({ ...b, [item.id]: decision }))
    try {
      const next = await api<InboxItem>(`hub/inbox/${item.id}/${decision}`, { method: "POST" })
      setAnswers((a) => ({ ...a, [item.id]: next }))
      toast.success(decision === "accept" ? "수락했어요. 에이전트가 이어서 진행해요" : "거절했어요")
    } catch (err) {
      const e = err as ApiError
      // 409: answered on another screen, 410: expired. Either way, show it as it is now.
      if (e.status === 409 || e.status === 410) toast(e.message)
      else toast.error(e.message)
    } finally {
      setBusy((b) => {
        const rest = { ...b }
        delete rest[item.id]
        return rest
      })
      void reload()
    }
  }

  let body: React.ReactNode
  if (!data && !error) {
    body = (
      <div className="grid gap-4" aria-label="불러오는 중">
        {[0, 1, 2].map((i) => (
          <div key={i} className="flex items-start gap-2.5">
            <Skeleton className="size-9 rounded-xl" />
            <div className="grid flex-1 gap-1.5"><Skeleton className="h-3 w-24" /><Skeleton className={cn("h-12 rounded-2xl", i === 1 ? "w-3/5" : "w-4/5")} /></div>
          </div>
        ))}
      </div>
    )
  } else if (!data && error?.status === 404) {
    body = <Note icon={Hourglass} title="대화함은 아직 준비 중이에요">Agent Cloud가 대화함을 열면 에이전트의 알림과 제안이 여기에 보여요.</Note>
  } else if (!data && error) {
    body = (
      <Note icon={CircleAlert} title="대화를 불러오지 못했어요" action={<Button size="sm" variant="outline" onClick={() => void reload()}><RefreshCw />다시 시도</Button>}>
        {error.message}
      </Note>
    )
  } else if (items.length === 0) {
    body = <Note icon={MessageCircle} title="에이전트가 제안하면 여기에 보여요">운동·식단·건강 에이전트가 알려 줄 일이 생기면 이 대화에 남겨요.</Note>
  } else {
    body = (
      <ol className={cn("grid", compact ? "gap-3" : "gap-4")}>
        {items.map((item, i) => {
          const prev = items[i - 1]
          const newRun = !run && prev && item.run && prev.run !== item.run
          return [
            newRun ? (
              <li key={`run-${item.id}`} className="flex items-center gap-2 text-[11px] font-medium text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">
                새 저녁 시나리오
              </li>
            ) : null,
            <Message key={item.id} item={item} agents={agents} compact={compact} busy={busy[item.id]} onAnswer={answer} />,
          ]
        })}
      </ol>
    )
  }

  return (
    <div className={cn("flex min-h-0 flex-col overflow-hidden rounded-2xl border bg-card", className)} data-variant={variant}>
      <p className="flex items-start gap-2 border-b bg-muted/50 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
        <ShieldCheck className="mt-0.5 size-3.5 shrink-0" />
        {MEDICAL_NOTE}
      </p>
      <div ref={list} onScroll={onScroll} role="log" aria-live="polite" aria-label="에이전트와의 대화" className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-3">
        {body}
      </div>
      {data && error && (
        <div className="flex items-center justify-between gap-2 border-t bg-muted/50 px-3 py-1.5 text-xs text-muted-foreground" role="status">
          연결이 잠시 끊겼어요
          <Button size="xs" variant="ghost" onClick={() => void reload()}><RefreshCw />다시 시도</Button>
        </div>
      )}
    </div>
  )
}
