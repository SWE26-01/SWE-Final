"use client"

// The home's one conversation, in time order: what the person says to LG Home Agent and who answered
// (the Hub may hand a message to the agent that fits, connecting it first without device permissions),
// and what the agents tell and propose on their own (Hub inbox; 수락 runs it right away). The person's
// own lines and the replies stay only in this browser; the inbox comes from the Hub. Photos go with the
// words to the agent that answers (shrunk here first, @workspace/core/photos); this browser keeps only a
// small thumbnail of each in its history.
import { ArrowRight, ArrowUp, ChevronDown, ImagePlus, Link2, Loader2, ShieldCheck, X } from "lucide-react"
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react"

import { api } from "@workspace/core/api"
import { ProposalCard, agentTone, useProposalAnswers, type InboxFeed } from "@workspace/core/components/inbox"
import { Markdown } from "@workspace/core/components/markdown"
import { agentIconOf } from "@workspace/core/icons"
import { MEDICAL_NOTE, clockText, nameOf } from "@workspace/core/labels"
import { AnimatePresence, motion, rise, swap, unfold } from "@workspace/core/components/motion"
import { MAX_PHOTOS, type Photo, preparePhoto } from "@workspace/core/photos"
import type { Agent, ChatReply, InboxItem, TraceStep } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { cn } from "@workspace/ui/lib/utils"

type Line = {
  id: string
  ts: number
  from: "me" | "agent"
  text: string
  /** the person's photos, as small thumbnails (the photos themselves were sent, not kept) */
  photos?: string[]
  /** who answered (root unless the Hub handed the message on) */
  agent?: string | null
  agentName?: string | null
  routed?: boolean
  connected?: ChatReply["connected"]
  trace?: TraceStep[]
  /** the agents LG Home Agent asked: their answers, shown before LG Home Agent's own (`text`) */
  consulted?: { id: string; name: string; text: string }[]
}
type Entry = { key: string; ts: number; line?: Line; item?: InboxItem }

const KEY = "conversation:v1"
const KEEP = 60
const SUGGESTIONS = ["저녁 뭐 먹으면 좋을까", "오늘 운동 뭐 할까", "거실 조명 은은하게 해 줘", "내 혈당 기록 보여줘"]
const PHOTO_ONLY = "이 사진을 봐 줘" // what the agent reads when the person sends photos without words

function load(): Line[] {
  try {
    const lines = JSON.parse(window.localStorage.getItem(KEY) || "[]")
    return Array.isArray(lines) ? lines : []
  } catch {
    return []
  }
}

function save(lines: Line[]) {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(lines.slice(-KEEP)))
  } catch {
    // a private window keeps the conversation only until reload
  }
}

const newId = () => (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`)

/** "식단 에이전트와", "건강 에이전트와": the particle after the name's last syllable. */
function withParticle(name: string) {
  const last = name.charCodeAt(name.length - 1)
  const batchim = last >= 0xac00 && last <= 0xd7a3 && (last - 0xac00) % 28 !== 0
  return `${name}${batchim ? "과" : "와"}`
}

/** The app's Korean name for an agent (partner cards are named by id), else what the Hub said. */
const nameFor = (id: string, given: string | null | undefined, agents: Agent[]) => {
  const known = nameOf(id, agents)
  return known !== id ? known : given || id
}

const dayText = (ts: number) => new Date(ts).toLocaleDateString("ko-KR", { month: "long", day: "numeric", weekday: "short" })

/** The agent's tile: its own colour for the cloud agents, the accent for the home. */
function Tile({ id, small = false }: { id: string; small?: boolean }) {
  const Icon = agentIconOf(id)
  return (
    <span className={cn("grid shrink-0 place-items-center", small ? "size-6 rounded-md" : "size-8 rounded-lg", id === "root" ? "bg-primary/10 text-primary" : agentTone(id))} aria-hidden="true">
      <Icon className={small ? "size-3.5" : "size-4"} strokeWidth={1.5} />
    </span>
  )
}

const OUTSIDE = new Set(["hub", "user"])

/** The A2A messages behind one asked agent's answer, in order, from the turn's trace: LG Home Agent's
 * request, what the agent asked other agents (context.query) and their answers, the device changes
 * it asked LG Home Agent for and their result. Its own steps (records, LLM) and its final answer (the
 * bubble below) are left out. */
function hopsOf(trace: TraceStep[] | undefined, agent: string): TraceStep[] {
  const start = trace?.findIndex((t) => t.from === "root" && t.to === agent && t.kind === "a2a") ?? -1
  if (!trace || start < 0) return []
  const hops: TraceStep[] = []
  for (const t of trace.slice(start)) {
    if (t.from === agent && t.to === "root" && t.label.startsWith("답")) break
    if (t.from !== t.to && (t.kind === "a2a" || t.kind === "context") && !OUTSIDE.has(t.from) && !OUTSIDE.has(t.to)) hops.push(t)
  }
  return hops
}

/** Who said what to whom on the way to an answer: each message with its sender's tile on one rail
 * (홈 → 운동 → 건강 → 운동 → 홈). */
function Hops({ hops, agents }: { hops: TraceStep[]; agents: Agent[] }) {
  return (
    <li>
      <ol aria-label="에이전트끼리 주고받은 A2A 메시지" className="grid">
        {hops.map((h, i) => (
          <motion.li key={i} {...rise(i)} className="grid grid-cols-[32px_1fr] gap-x-3">
            <span className="flex flex-col items-center">
              <Tile id={h.from} small />
              {i < hops.length - 1 && <span className="w-px flex-1 bg-border" />}
            </span>
            <span className="grid min-w-0 content-start gap-0.5 pt-0.5 pb-3 text-xs">
              <span className="flex min-w-0 items-center gap-1">
                <span className="truncate font-medium">{nameOf(h.from, agents)}</span>
                <ArrowRight className="size-3 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-label="에게" />
                <span className="truncate font-medium">{nameOf(h.to, agents)}</span>
              </span>
              {/* the arrow already says to whom: "LG Home Agent에게 기기 6개 변경 요청" reads "기기 6개 변경 요청" */}
              <span className="break-keep text-muted-foreground">{h.label.replace(`${nameOf(h.to, agents)}에게 `, "")}</span>
            </span>
          </motion.li>
        ))}
      </ol>
    </li>
  )
}

/** Who spoke, and the route the message took when LG Home Agent handed it on (the app's signature). */
function Speaker({ id, name, ts, via }: { id: string; name: string; ts: number; via?: boolean }) {
  return (
    <p className="flex min-w-0 items-baseline gap-2">
      {via ? (
        <span className="flex min-w-0 items-center gap-1.5 text-sm">
          <span className="truncate text-muted-foreground">{nameOf("root")}</span>
          <ArrowRight className="size-3 shrink-0 text-muted-foreground" strokeWidth={1.5} aria-label="에게 물어" />
          <span className="truncate font-medium">{name}</span>
        </span>
      ) : (
        <span className="truncate text-sm font-medium">{name}</span>
      )}
      {ts > 0 && <time className="shrink-0 text-xs text-muted-foreground tabular-nums">{clockText(new Date(ts).toISOString())}</time>}
    </p>
  )
}

function AgentLine({ line, agents, onOpenAgent }: { line: Line; agents: Agent[]; onOpenAgent: (id: string) => void }) {
  const id = line.agent || "root"
  const name = nameFor(id, line.agentName, agents)
  // An older line kept in this browser may hold one answer instead of a list.
  const asked = Array.isArray(line.consulted) ? line.consulted : line.consulted ? [line.consulted as { id: string; name: string; text: string }] : []
  return (
    <>
      {asked.map((a, i) => {
        // The agents LG Home Agent asked answer first, after the A2A messages that led to their
        // answer; LG Home Agent's own word closes the turn below.
        const hops = hopsOf(line.trace, a.id)
        return (
          <Fragment key={`${a.id}-${i}`}>
            {hops.length > 0 && <Hops hops={hops} agents={agents} />}
            <motion.li {...rise(i)} className="grid grid-cols-[32px_1fr] gap-x-3">
              <Tile id={a.id} />
              <div className="grid min-w-0 gap-1.5">
                <Speaker id={a.id} name={nameFor(a.id, a.name, agents)} ts={line.ts} via={hops.length === 0} />
                <div className="w-fit max-w-full rounded-2xl rounded-tl-md bg-muted px-3.5 py-2.5"><Markdown text={a.text} /></div>
              </div>
            </motion.li>
          </Fragment>
        )
      })}
      <AgentReply id={id} name={name} line={line} agents={agents} onOpenAgent={onOpenAgent} via={asked.length === 0 && Boolean(line.routed && id !== "root")} />
    </>
  )
}

function AgentReply({ id, name, line, agents, onOpenAgent, via }: { id: string; name: string; line: Line; agents: Agent[]; onOpenAgent: (id: string) => void; via: boolean }) {
  return (
    <motion.li {...rise(0)} className="grid grid-cols-[32px_1fr] gap-x-3">
      <Tile id={id} />
      <div className="grid min-w-0 gap-1.5">
        <Speaker id={id} name={name} ts={line.ts} via={via} />
        <div className="w-fit max-w-full rounded-2xl rounded-tl-md bg-muted px-3.5 py-2.5"><Markdown text={line.text} /></div>
        {line.trace && line.trace.length > 0 && <Trace steps={line.trace} agents={agents} />}
        {line.connected?.map((c) => (
          <p key={c.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            <Link2 className="size-3.5" strokeWidth={1.5} />
            {nameFor(c.id, c.name, agents)}를 우리 집에 연결했어요{c.permissions.length === 0 ? " · 기기 권한 없음" : ""}
            <Button variant="link" size="xs" className="h-auto p-0 text-xs" onClick={() => onOpenAgent(c.id)}>관리</Button>
          </p>
        ))}
      </div>
    </motion.li>
  )
}

/** The A2A path an answer took, step by step (labels only, never a value): folded until the person opens it. */
function Trace({ steps, agents }: { steps: TraceStep[]; agents: Agent[] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="grid gap-1.5">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-fit items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
        이 답이 나온 통신 과정 · {steps.length}단계
        <ChevronDown className={cn("size-3.5 transition-transform", open && "rotate-180")} strokeWidth={1.75} />
      </button>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div key="steps" {...unfold} className="overflow-hidden">
            <TraceSteps steps={steps} agents={agents} />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

function TraceSteps({ steps, agents }: { steps: TraceStep[]; agents: Agent[] }) {
  return (
    <ol aria-label="통신 과정" className="grid gap-1.5 rounded-lg border px-3 py-2.5 text-xs text-muted-foreground">
      {steps.map((t, i) => (
        <li key={i} className="grid grid-cols-[14px_1fr] gap-2">
          <span className="tabular-nums">{i + 1}</span>
          <span>
            <span className="text-foreground/80">{nameOf(t.from, agents)}</span>
            {t.to && t.to !== t.from && <> → <span className="text-foreground/80">{nameOf(t.to, agents)}</span></>}
            {" · "}{t.label}
          </span>
        </li>
      ))}
    </ol>
  )
}

/** Three dots that bounce while an agent is answering. */
function Typing() {
  return (
    <span className="inline-flex items-center gap-1" aria-hidden="true">
      {[0, 1, 2].map((i) => <span key={i} className="size-1.5 animate-bounce rounded-full bg-muted-foreground/70" style={{ animationDelay: `${i * 140}ms` }} />)}
    </span>
  )
}

function InboxLine({ item, agents, busy, onAnswer }: { item: InboxItem; agents: Agent[]; busy?: "accept" | "decline"; onAnswer: (item: InboxItem, d: "accept" | "decline") => void }) {
  return (
    <li className="grid grid-cols-[32px_1fr] gap-x-3">
      <Tile id={item.from} />
      <div className="grid min-w-0 gap-1.5">
        <p className="flex items-baseline gap-2">
          <span className="truncate text-sm font-medium">{nameOf(item.from, agents)}</span>
          <time dateTime={item.ts} className="text-xs text-muted-foreground tabular-nums">{item.clock ?? clockText(item.ts)}</time>
        </p>
        {item.text && <div className="w-fit max-w-full rounded-2xl rounded-tl-md bg-muted px-3.5 py-2.5"><Markdown text={item.text} /></div>}
        {item.proposal && <ProposalCard item={item} busy={busy} onAnswer={onAnswer} />}
      </div>
    </li>
  )
}

export function Conversation({ inbox, agents, onOpenAgent, onConnected }: {
  inbox: InboxFeed
  agents: Agent[]
  onOpenAgent: (id: string) => void
  /** the Hub connected an agent while answering: reload the agent list */
  onConnected: () => void
}) {
  const [lines, setLines] = useState<Line[]>([])
  const [text, setText] = useState("")
  const [photos, setPhotos] = useState<Photo[]>([])
  const [preparing, setPreparing] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const [talking, setTalking] = useState<{ id: string; text: string } | null>(null)
  const asking = talking !== null
  const [error, setError] = useState<string | null>(null)
  const { busy, answer, merge } = useProposalAnswers(inbox.reload)
  const scroller = useRef<HTMLDivElement>(null)
  const field = useRef<HTMLTextAreaElement>(null)
  const stick = useRef(true)

  useEffect(() => setLines(load()), [])

  const write = useCallback((next: (lines: Line[]) => Line[]) => {
    setLines((now) => {
      const lines = next(now)
      save(lines)
      return lines
    })
  }, [])

  const entries = useMemo<Entry[]>(() => {
    const mine = lines.map((line) => ({ key: line.id, ts: line.ts || 0, line }))
    const theirs = (inbox.data ?? []).map((it) => ({ key: it.id, ts: Date.parse(it.ts) || 0, item: merge(it) }))
    return [...mine, ...theirs].sort((a, b) => a.ts - b.ts)
  }, [lines, inbox.data, merge])

  useEffect(() => {
    const el = scroller.current
    if (el && stick.current) el.scrollTo({ top: el.scrollHeight })
  }, [entries, asking])

  const onScroll = () => {
    const el = scroller.current
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96
  }

  const grow = () => {
    const el = field.current
    if (!el) return
    el.style.height = "auto"
    el.style.height = `${Math.min(el.scrollHeight, 128)}px`
  }

  const addPhotos = async (files: FileList | null) => {
    const room = MAX_PHOTOS - photos.length
    const picked = Array.from(files ?? []).slice(0, Math.max(0, room))
    if (files && files.length > room) setError(`사진은 한 번에 ${MAX_PHOTOS}장까지 보낼 수 있어요`)
    if (!picked.length) return
    setPreparing(true)
    try {
      for (const file of picked) {
        const photo = await preparePhoto(file)
        setPhotos((now) => (now.length < MAX_PHOTOS ? [...now, photo] : now))
      }
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setPreparing(false)
      if (picker.current) picker.current.value = "" // the same photo can be picked again
    }
  }

  const send = async (said = text) => {
    const words = said.trim()
    const attached = said === text ? photos : [] // a suggestion chip sends only its words
    const message = words || (attached.length ? PHOTO_ONLY : "")
    if (!message || asking || preparing) return
    stick.current = true
    write((now) => [...now, { id: newId(), ts: Date.now(), from: "me", text: words, ...(attached.length ? { photos: attached.map((p) => p.thumb) } : {}) }])
    setText("")
    if (attached.length) setPhotos([])
    requestAnimationFrame(grow)
    const home = nameOf("root")
    setTalking({ id: "root", text: `${home}가 메시지를 확인하는 중` })
    setError(null)
    // Every message goes to LG Home Agent; while it reads the A2A cards and asks an agent, the screen
    // asks the Hub who is talking now in this message's turn.
    const turn = newId()
    const watch = window.setInterval(async () => {
      try {
        const now = await api<{ stage: string; agent_id?: string; agent_name?: string }>(`hub/turns/${turn}`, { redirect: false })
        if (now.stage === "cards") setTalking({ id: "root", text: `${home}가 A2A 카드를 확인하는 중` })
        else if (now.stage === "asking" && now.agent_id)
          setTalking({ id: now.agent_id, text: `${home} → ${withParticle(nameFor(now.agent_id, now.agent_name, agents))} A2A로 대화 중` })
        else if (now.stage === "closing") setTalking({ id: "root", text: `${home}가 집 상태를 확인하고 마무리하는 중` })
      } catch {
        // not open yet, or over: the answer is on its way
      }
    }, 1000)
    try {
      const images = attached.length ? { images: attached.map((p) => p.url) } : {}
      const r = await api<ChatReply>("hub/agents/root/chat", { method: "POST", body: { message, turn, ...images } })
      write((now) => [
        ...now,
        {
          id: newId(),
          ts: Date.now(),
          from: "agent",
          text: r.reply || "답이 비어 있어요. 다시 보내 주세요",
          agent: r.agent_id ?? "root",
          agentName: r.agent_name ?? null,
          ...(r.consulted?.length ? { consulted: r.consulted.map((c) => ({ id: c.agent_id, name: c.agent_name, text: c.reply })) } : {}),
          routed: r.routed ?? false,
          connected: r.connected ?? [],
          trace: r.trace ?? [],
        },
      ])
      if (r.connected?.length) onConnected()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      window.clearInterval(watch)
      setTalking(null)
    }
  }

  const empty = lines.length === 0 && (inbox.data?.length ?? 0) === 0
  let lastDay = ""
  return (
    <motion.section initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.2 }} className="flex min-h-0 flex-1 flex-col break-keep" aria-label="LG Home Agent와 대화">
      <div ref={scroller} onScroll={onScroll} role="log" aria-live="polite" className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pt-2 pb-4">
        {(inbox.data ?? []).some((i) => i.run) && (
          <p className="mb-5 flex items-start gap-2 text-xs leading-relaxed text-muted-foreground">
            <ShieldCheck className="mt-px size-3.5 shrink-0" strokeWidth={1.5} />
            {MEDICAL_NOTE}
          </p>
        )}
        {empty ? (
          <div className="grid gap-2 pt-12 pb-6 text-center">
            <p className="text-base font-medium">{nameOf("root")}에게 말해 보세요</p>
            <p className="mx-auto max-w-72 text-sm text-muted-foreground">집 기기는 직접 맡고, 식단·운동·건강처럼 다른 에이전트가 잘 아는 일은 허브에서 찾아 연결해 물어봐요</p>
          </div>
        ) : (
          <ol className="grid gap-5">
            {entries.map((e, i) => {
              const day = e.ts > 0 ? dayText(e.ts) : ""
              const divider = day && day !== lastDay && i > 0
              if (day) lastDay = day
              const prev = entries[i - 1]?.item
              const newRun = e.item?.run && prev?.run && prev.run !== e.item.run
              return [
                divider || newRun ? (
                  <li key={`sep-${e.key}`} className="text-center text-xs text-muted-foreground">{newRun ? "새 저녁 시나리오" : day}</li>
                ) : null,
                e.line?.from === "me" ? (
                  <motion.li key={e.key} {...rise(0)} className="ml-auto grid max-w-[80%] justify-items-end gap-1.5">
                    {e.line.photos && e.line.photos.length > 0 && (
                      <span className="flex flex-wrap justify-end gap-1.5">
                        {e.line.photos.map((src, i) => (
                          // eslint-disable-next-line @next/next/no-img-element -- a data: URL thumbnail kept in this browser
                          <img key={i} src={src} alt={`보낸 사진 ${i + 1}`} className="size-28 rounded-2xl border object-cover" />
                        ))}
                      </span>
                    )}
                    {e.line.text && <span className="rounded-2xl rounded-br-md bg-primary px-3.5 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap text-primary-foreground">{e.line.text}</span>}
                  </motion.li>
                ) : e.line ? (
                  <AgentLine key={e.key} line={e.line} agents={agents} onOpenAgent={onOpenAgent} />
                ) : (
                  <InboxLine key={e.key} item={e.item!} agents={agents} busy={busy[e.item!.id]} onAnswer={answer} />
                ),
              ]
            })}
            {talking && (
              <motion.li {...rise(0)} className="grid grid-cols-[32px_1fr] items-center gap-x-3" aria-live="polite">
                <Tile id={talking.id} />
                <p className="flex items-center gap-2 text-sm text-muted-foreground">
                  <AnimatePresence mode="wait" initial={false}>
                    <motion.span key={talking.text} {...swap}>{talking.text}</motion.span>
                  </AnimatePresence>
                  <Typing />
                </p>
              </motion.li>
            )}
          </ol>
        )}
      </div>

      <div className="border-t bg-background px-4 pt-3 pb-3">
        {error && <p role="alert" className="mb-2 text-sm text-destructive">{error}</p>}
        {lines.length === 0 && (
          <div className="-mx-4 mb-3 flex gap-2 overflow-x-auto px-4 pb-1">
            {SUGGESTIONS.map((s) => (
              <button key={s} type="button" onClick={() => void send(s)} disabled={asking} className="h-8 shrink-0 rounded-lg border bg-card px-3 text-sm text-foreground/80 transition-colors hover:bg-accent disabled:opacity-50">
                {s}
              </button>
            ))}
          </div>
        )}
        <input ref={picker} type="file" accept="image/*" multiple hidden onChange={(e) => void addPhotos(e.target.files)} />
        {(photos.length > 0 || preparing) && (
          <div className="mb-2 flex gap-2" aria-label="보낼 사진">
            {photos.map((p, i) => (
              <motion.span key={p.thumb.slice(-24)} initial={{ opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }} transition={{ duration: 0.18 }} className="relative">
                {/* eslint-disable-next-line @next/next/no-img-element -- a data: URL preview */}
                <img src={p.thumb} alt={`보낼 사진 ${i + 1}`} className="size-16 rounded-xl border object-cover" />
                <button type="button" onClick={() => setPhotos((now) => now.filter((_, j) => j !== i))} aria-label={`사진 ${i + 1} 빼기`} className="absolute -top-1.5 -right-1.5 grid size-5 place-items-center rounded-full bg-foreground text-background">
                  <X className="size-3" strokeWidth={2.5} />
                </button>
              </motion.span>
            ))}
            {preparing && <span className="grid size-16 place-items-center rounded-xl border text-muted-foreground"><Loader2 className="size-4 animate-spin" /></span>}
          </div>
        )}
        <form className="flex items-end gap-1.5 rounded-xl border bg-card p-1.5 focus-within:border-primary/40" onSubmit={(e) => { e.preventDefault(); void send() }}>
          <Button type="button" variant="ghost" size="icon" className="size-9 shrink-0 rounded-lg text-muted-foreground" onClick={() => picker.current?.click()} disabled={asking || photos.length >= MAX_PHOTOS} aria-label="사진 넣기">
            <ImagePlus strokeWidth={1.75} />
          </Button>
          <textarea
            ref={field}
            value={text}
            onChange={(e) => { setText(e.target.value); grow() }}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() } }}
            rows={1}
            maxLength={2000}
            placeholder={photos.length ? "사진에 대해 물어보세요" : "메시지"}
            aria-label="LG Home Agent에게 보낼 메시지"
            className="max-h-32 min-h-9 flex-1 resize-none bg-transparent px-1 py-2 text-base leading-snug outline-none placeholder:text-muted-foreground"
          />
          <Button type="submit" size="icon" className="size-9 shrink-0 rounded-lg" disabled={asking || preparing || (!text.trim() && photos.length === 0)} aria-label="보내기">
            <ArrowUp strokeWidth={2} />
          </Button>
        </form>
      </div>
    </motion.section>
  )
}

/** Forget this browser's side of the conversation (the agents' inbox stays in the Hub). */
export function clearConversation() {
  try {
    window.localStorage.removeItem(KEY)
  } catch {
    // nothing kept
  }
}
