"use client"

// Agent Studio as a conversation. The person says what they want; Studio answers in the thread:
// a question with choices to tap, or the agent it will make (what it does, what it uses, its
// schedule, the login or key it needs), then 만들기 and 우리 집에 추가. The thread lives in this screen only; Studio keeps the drafts
// (the history menu opens them again).
import { ArrowUp, Blocks, Bot, Check, ChevronDown, Clock, History, KeyRound, Loader2, ShieldCheck, SquarePen, X } from "lucide-react"
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { Button } from "@workspace/ui/components/button"
import { Dialog, DialogContent, DialogTitle } from "@workspace/ui/components/dialog"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@workspace/ui/components/dropdown-menu"
import { cn } from "@workspace/ui/lib/utils"

import { api, useApi } from "../api.ts"
import { permission, timeAgo } from "../labels.ts"
import type { Device } from "../types.ts"
import { GoogleSetupForm, useGoogleSetup } from "./google-setup.tsx"
import { NaverSetupForm, useNaverSetup } from "./naver-setup.tsx"

/** What has to be there first: the person's Google login, or the Hub's Naver Search key. */
type Need = { kind: string; provider: string; service: string; scopes?: string[]; why: string; sources?: string[] }
type Watch = { every_minutes?: number; at?: string }

export type Draft = {
  id: string
  request: string
  status: string
  question: string | null
  reason: string | null
  errors: string[]
  warnings: string[]
  summary: string[]
  permissions: string[]
  agent_id: string | null
  updated_at: string
  options?: string[] | null
  needs?: Need[]
  spec?: { display_name?: string; description?: string; tools?: string[]; sources?: string[]; watch?: Watch | null } | null
}

type Turn = { key: string; role: "me"; text: string } | { key: string; role: "studio"; draft: Draft }

const STATUS: Record<string, string> = {
  clarify: "질문이 있어요",
  ready: "만들 준비가 됐어요",
  registered: "만들었어요",
  blocked: "안전 검사에서 막혔어요",
  unsupported: "지금은 만들 수 없어요",
  invalid: "규칙을 만들지 못했어요",
  failed: "만들지 못했어요",
}
const FAILED = new Set(["blocked", "unsupported", "invalid", "failed"])
const SUGGESTIONS = [
  { title: "밤 11시에 침실 조명 끄기", text: "매일 밤 11시에 침실 조명을 꺼 줘" },
  { title: "Google 캘린더 비서", text: "구글 캘린더 일정을 확인하고 새 일정도 만들어 주는 비서" },
  { title: "최근 메일 요약", text: "최근 메일을 확인하고 질문에 답해 주는 에이전트" },
  { title: "최저가 알리미", text: "쿠팡에서 계란과 우유 최저가를 30분마다 확인해서 싸지면 알려 줘" },
]
const WORKING = ["요청을 안전하게 검사하는 중", "필요한 일과 권한을 정하는 중", "에이전트를 만드는 중", "권한을 잠그는 중"]
const SCOPE_WORDS: Record<string, string> = {
  "https://www.googleapis.com/auth/gmail.readonly": "Gmail 메일 읽기 (보내기·지우기 없음)",
  "https://www.googleapis.com/auth/calendar.readonly": "Google 캘린더 일정 읽기 (바꾸기 없음)",
  "https://www.googleapis.com/auth/calendar.events": "Google 캘린더 일정 읽기·만들기 (만들기 전에 확인, 지우기 없음)",
}
/** The tools Studio gives an assistant (templates.SOURCES), as the card's chips. */
const TOOL_WORDS: Record<string, string> = {
  google_calendar_events: "일정 읽기",
  google_calendar_create_event: "일정 만들기 (확인 후)",
  gmail_messages: "메일 찾기",
  gmail_read: "메일 읽기",
  shopping_search: "상품 가격 찾기",
  web_search: "웹·뉴스 찾기",
  web_page: "웹 페이지 읽기",
  notify_user: "채팅으로 알리기",
  save_note: "메모 남기기",
}

/** "10분마다 확인", "매일 08:00 확인". */
function watchText(watch?: Watch | null): string | null {
  if (!watch) return null
  if (watch.at) return `매일 ${watch.at} 확인`
  const n = watch.every_minutes ?? 0
  return n >= 60 && n % 60 === 0 ? `${n / 60}시간마다 확인` : `${n}분마다 확인`
}

const newKey = () => (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`)

/** A thread from a saved draft: the request, the answers Studio appended to it, then Studio's reply. */
function threadOf(d: Draft): Turn[] {
  const lines = d.request.split("\n").filter((l) => l.trim())
  return [...lines.map((text) => ({ key: newKey(), role: "me" as const, text })), { key: newKey(), role: "studio" as const, draft: d }]
}

/** Studio's mark: building blocks (it puts an agent together), in the accent. */
function StudioMark({ className }: { className?: string }) {
  return (
    <span className={cn("grid size-7 shrink-0 place-items-center rounded-full border bg-card text-primary", className)} aria-hidden="true">
      <Blocks className="size-3.5" strokeWidth={1.75} />
    </span>
  )
}

function Working() {
  const [i, setI] = useState(0)
  useEffect(() => {
    const t = window.setInterval(() => setI((n) => Math.min(n + 1, WORKING.length - 1)), 2200)
    return () => window.clearInterval(t)
  }, [])
  return (
    <div className="flex items-center gap-3" aria-live="polite">
      <StudioMark />
      <span className="text-[15px] text-muted-foreground">{WORKING[i]}</span>
      <span className="inline-flex items-center gap-1" aria-hidden="true">
        {[0, 1, 2].map((n) => <span key={n} className="size-1.5 animate-bounce rounded-full bg-muted-foreground/60" style={{ animationDelay: `${n * 140}ms` }} />)}
      </span>
    </div>
  )
}

function Line({ children }: { children: ReactNode }) {
  return (
    <li className="grid grid-cols-[16px_minmax(0,1fr)] gap-2 leading-relaxed">
      <Check className="mt-1 size-3.5 text-muted-foreground" strokeWidth={2} />
      <span className="wrap-anywhere">{children}</span>
    </li>
  )
}

/** What the agent may use, as chips: its tools and the devices it asks LG Home Agent for. */
function chipsOf(draft: Draft, devices: Device[] | null) {
  const tools = (draft.spec?.tools ?? []).map((t) => ({ key: t, label: TOOL_WORDS[t] ?? t, title: t }))
  const asks = draft.permissions.map((p) => {
    const perm = permission(p, devices)
    return { key: p, label: perm.kind === "context" ? `${perm.label} 읽기` : `${perm.label} 제어 요청`, title: perm.detail }
  })
  return [...tools, ...asks]
}

/** What Studio will make (or made): its name, one line of what it does and chips of what it uses.
 * The rest of the summary (what it never does, the login's rights) opens under 자세히. */
function AgentCard({ draft, devices }: { draft: Draft; devices: Device[] | null }) {
  const [open, setOpen] = useState(false)
  const google = (draft.needs ?? []).filter((n) => n.provider === "google")
  const tools = draft.spec?.tools ?? []
  const lines = draft.summary
    .filter(
      (l) =>
        !l.startsWith("대화형 에이전트예요") &&
        !(google.length > 0 && l.startsWith("추가할 때 Google 계정으로 로그인해요")) &&
        !(tools.length > 0 && l.startsWith("쓸 수 있는 도구는")),
    )
    .map((l) => l.replace(/^지침:\s*/, ""))
  const about = draft.spec?.description || lines[0] || ""
  const more = draft.spec?.description ? lines : lines.slice(1)
  const rights = google.flatMap((n) => (n.scopes ?? []).map((s) => `Google 로그인 권한: ${SCOPE_WORDS[s] ?? s}`))
  const chips = chipsOf(draft, devices)
  const schedule = watchText(draft.spec?.watch)
  const details = more.length + rights.length + draft.warnings.length + (tools.length ? 1 : 0)
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-3 rounded-2xl border bg-card p-4">
      <div className="flex items-start gap-3">
        <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary" aria-hidden="true">
          <Bot className="size-5" strokeWidth={1.75} />
        </span>
        <div className="grid min-w-0 gap-0.5">
          <span className="text-[15px] font-medium">{draft.spec?.display_name || "새 에이전트"}</span>
          {about && <span className="text-sm text-muted-foreground wrap-anywhere">{about}</span>}
        </div>
      </div>
      {(chips.length > 0 || google.length > 0 || schedule) && (
        <div className="flex flex-wrap gap-1.5">
          {schedule && (
            <span className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-1 text-xs text-primary">
              <Clock className="size-3" strokeWidth={2} />{schedule}
            </span>
          )}
          {chips.map((c) => <span key={c.key} title={c.title} className="rounded-full border px-2.5 py-1 text-xs">{c.label}</span>)}
          {google.length > 0 && (
            <span className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-1 text-xs text-primary">
              <KeyRound className="size-3" strokeWidth={2} />Google 로그인 필요
            </span>
          )}
        </div>
      )}
      {details > 0 && (
        <>
          <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-fit items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
            {open ? "접기" : "자세히"}
            <ChevronDown className={cn("size-3.5 transition-transform", open && "rotate-180")} />
          </button>
          {open && (
            <ul className="grid gap-2 border-t pt-3 text-sm">
              {more.map((line) => <Line key={line}>{line}</Line>)}
              {rights.map((line) => <Line key={line}>{line}</Line>)}
              {tools.length > 0 && <Line>위의 도구만 써요. 셸이나 파일 도구는 없어요</Line>}
              {draft.warnings.map((w) => <Line key={w}>{w}</Line>)}
            </ul>
          )}
        </>
      )}
    </div>
  )
}

function StudioTurn({ draft, live, busy, devices, onOption, onApprove, onAdd }: {
  draft: Draft
  live: boolean
  busy: string | null
  devices: Device[] | null
  onOption: (option: string) => void
  onApprove: () => void
  onAdd: (agentId: string) => void
}) {
  const ready = live && draft.status === "ready"
  const google = ready && Boolean(draft.needs?.some((n) => n.provider === "google"))
  const naver = ready && Boolean(draft.needs?.some((n) => n.provider === "naver"))
  const googleSetup = useGoogleSetup(google)
  const naverSetup = useNaverSetup(naver)
  const missing = [
    ...(google && googleSetup.data && !googleSetup.data.configured ? (["google"] as const) : []),
    ...(naver && naverSetup.data && !naverSetup.data.configured ? (["naver"] as const) : []),
  ]
  // Until both answers are in, 만들기 waits (it would show, then vanish).
  const checking = (google && !googleSetup.data && !googleSetup.error) || (naver && !naverSetup.data && !naverSetup.error)
  const [setupOpen, setSetupOpen] = useState<"google" | "naver" | null>(null)
  const SETUP_LINE = { google: "Google 연결 정보가 아직 없어요", naver: "네이버 검색 키가 아직 없어요" }
  return (
    <div className="grid grid-cols-[28px_minmax(0,1fr)] gap-3">
      <StudioMark className="mt-0.5" />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
        {draft.status === "clarify" ? (
          <>
            <p className="text-[15px] leading-relaxed">{draft.question}</p>
            {draft.options && draft.options.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {draft.options.map((o) => (
                  <button key={o} type="button" disabled={!live || Boolean(busy)} onClick={() => onOption(o)} className="h-9 rounded-full border bg-card px-4 text-sm transition-colors enabled:hover:border-primary/40 enabled:hover:bg-primary/5 enabled:hover:text-primary disabled:opacity-60">
                    {o}
                  </button>
                ))}
              </div>
            )}
          </>
        ) : FAILED.has(draft.status) ? (
          <>
            <p className="text-[15px] leading-relaxed">{draft.reason || STATUS[draft.status]}</p>
            {draft.errors.map((e) => <p key={e} className="text-sm text-muted-foreground">{e}</p>)}
            {live && <p className="text-sm text-muted-foreground">다른 방법으로 적어 주시면 다시 만들어 볼게요</p>}
          </>
        ) : (
          <>
            <p className="text-[15px] leading-relaxed">{draft.status === "registered" ? "만들었어요. 우리 집에 추가하면 바로 일을 시작해요" : "이렇게 만들 수 있어요. 확인하고 만들어 주세요"}</p>
            <AgentCard draft={draft} devices={devices} />
            {missing.map((kind) => (
              <div key={kind} className="flex items-center gap-3 rounded-2xl border bg-card py-2.5 pr-2.5 pl-4">
                <span className="min-w-0 flex-1 text-sm">{SETUP_LINE[kind]}. 한 번만 넣으면 만들 수 있어요</span>
                <Button size="sm" className="h-8 shrink-0 rounded-full px-3.5" onClick={() => setSetupOpen(kind)}>넣기</Button>
              </div>
            ))}
            <Dialog open={setupOpen !== null} onOpenChange={(open) => { if (!open) setSetupOpen(null) }}>
              <DialogContent className="max-h-[90svh] overflow-y-auto break-keep sm:max-w-md" aria-describedby={undefined}>
                <DialogTitle className="sr-only">{setupOpen === "naver" ? "네이버 검색 키" : "Google 연결 정보"}</DialogTitle>
                {setupOpen === "google" && googleSetup.data && (
                  <GoogleSetupForm setup={googleSetup.data} onDone={() => { setSetupOpen(null); void googleSetup.reload() }} />
                )}
                {setupOpen === "naver" && <NaverSetupForm onDone={() => { setSetupOpen(null); void naverSetup.reload() }} />}
              </DialogContent>
            </Dialog>
            {ready && !checking && missing.length === 0 && (
              <div className="flex gap-2">
                <Button className="h-10 rounded-full px-5" disabled={Boolean(busy)} onClick={onApprove}>
                  {busy === "approve" ? <Loader2 className="animate-spin" /> : <Check />}만들기
                </Button>
              </div>
            )}
            {live && draft.status === "registered" && draft.agent_id && (
              <div className="grid gap-2">
                <Button className="h-10 w-fit rounded-full px-5" onClick={() => onAdd(draft.agent_id!)}>
                  {draft.needs?.some((n) => n.provider === "google") ? "로그인하고 우리 집에 추가" : "우리 집에 추가"}
                </Button>
                <span className="text-xs text-muted-foreground">지금은 나만 보여요. 에이전트 화면에서 허브에 공유할 수 있어요</span>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}

export function StudioChat({ devices, onAdd, onBack, initialPrompt = "", initialDraftId, className }: {
  devices: Device[] | null
  /** after 만들었어요: open the agent to add it to the home */
  onAdd: (agentId: string) => void
  onBack?: () => void
  initialPrompt?: string
  initialDraftId?: string | null
  className?: string
}) {
  const [turns, setTurns] = useState<Turn[]>([])
  const [text, setText] = useState(initialPrompt)
  const [busy, setBusy] = useState<string | null>(null)
  const recent = useApi<Draft[]>("studio/drafts?limit=12")
  const loaded = useApi<Draft>(initialDraftId ? `studio/drafts/${initialDraftId}` : null)
  const scroller = useRef<HTMLDivElement>(null)
  const field = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (loaded.data && turns.length === 0) setTurns(threadOf(loaded.data))
  }, [loaded.data]) // eslint-disable-line react-hooks/exhaustive-deps

  const live = useMemo(() => {
    const last = turns.at(-1)
    return last?.role === "studio" ? last.draft : null
  }, [turns])

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" })
  }, [turns, busy])

  const grow = () => {
    const el = field.current
    if (!el) return
    el.style.height = "auto"
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`
  }

  const run = async (label: string, said: string | null, call: () => Promise<Draft>) => {
    if (said) setTurns((t) => [...t, { key: newKey(), role: "me", text: said }])
    setBusy(label)
    try {
      const draft = await call()
      setTurns((t) => [...t, { key: newKey(), role: "studio", draft }])
      void recent.reload()
      return draft
    } catch (err) {
      toast.error((err as Error).message)
      return null
    } finally {
      setBusy(null)
    }
  }

  const send = async (raw = text) => {
    const said = raw.trim()
    if (!said || busy) return
    setText("")
    requestAnimationFrame(grow)
    if (live?.status === "clarify") {
      await run("answer", said, () => api<Draft>(`studio/drafts/${live.id}/answer`, { method: "POST", body: { answer: said } }))
    } else {
      await run("make", said, () => api<Draft>("studio/drafts", { method: "POST", body: { request: said } }))
    }
  }

  // The card turns into the made agent where it is (no second copy of it in the thread).
  const approve = async () => {
    if (!live || busy) return
    setBusy("approve")
    try {
      const draft = await api<Draft>(`studio/drafts/${live.id}/approve`, { method: "POST" })
      setTurns((t) => t.map((turn, i) => (i === t.length - 1 && turn.role === "studio" ? { ...turn, draft } : turn)))
      void recent.reload()
      if (draft.status === "registered") toast.success("허브에 등록했어요")
    } catch (err) {
      toast.error((err as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const empty = turns.length === 0 && !busy
  return (
    <section className={cn("flex min-h-0 flex-col break-keep", className)} aria-label="에이전트 만들기">
      <header className="flex shrink-0 items-center gap-1 px-2 py-2">
        {onBack && <Button variant="ghost" size="icon" className="size-9" onClick={onBack} aria-label="뒤로"><X /></Button>}
        <h1 className="min-w-0 flex-1 truncate px-2 text-base font-medium">에이전트 만들기</h1>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon" className="size-9 text-muted-foreground" aria-label="최근에 만든 것"><History strokeWidth={1.75} /></Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-72">
            <DropdownMenuLabel className="text-xs text-muted-foreground">최근에 만든 것</DropdownMenuLabel>
            <DropdownMenuSeparator />
            {(recent.data ?? []).length === 0 && <p className="px-2 py-3 text-sm text-muted-foreground">아직 없어요</p>}
            {(recent.data ?? []).map((d) => (
              <DropdownMenuItem key={d.id} className="grid gap-0.5" onClick={() => setTurns(threadOf(d))}>
                <span className="truncate text-sm">{d.request.split("\n")[0]}</span>
                <span className="text-xs text-muted-foreground">{STATUS[d.status] ?? d.status} · {timeAgo(d.updated_at)}</span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button variant="ghost" size="icon" className="size-9 text-muted-foreground" aria-label="새로 만들기" disabled={Boolean(busy)} onClick={() => { setTurns([]); setText("") }}><SquarePen strokeWidth={1.75} /></Button>
      </header>

      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto px-4">
        {empty ? (
          <div className="mx-auto grid h-full max-w-xl content-center gap-8 py-8">
            <div className="grid justify-items-center gap-3 text-center">
              <StudioMark className="size-11 [&_svg]:size-5" />
              <h2 className="text-2xl font-medium">어떤 에이전트를 만들까요?</h2>
              <p className="max-w-80 text-sm text-muted-foreground">원하는 일을 말로 적으면 Studio가 만들어요. 필요한 게 있으면 먼저 물어봐요</p>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {SUGGESTIONS.map((s) => (
                <button key={s.title} type="button" onClick={() => void send(s.text)} className="grid content-start gap-1 rounded-2xl border bg-card p-3 text-left transition-colors hover:bg-accent/50">
                  <span className="text-sm font-medium">{s.title}</span>
                  <span className="line-clamp-2 text-xs text-muted-foreground">{s.text}</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="mx-auto grid max-w-xl grid-cols-[minmax(0,1fr)] gap-6 py-4">
            {turns.map((t, i) =>
              t.role === "me" ? (
                <p key={t.key} className="ml-auto max-w-[85%] rounded-3xl bg-muted px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap wrap-anywhere">{t.text}</p>
              ) : (
                <StudioTurn
                  key={t.key}
                  draft={t.draft}
                  live={i === turns.length - 1}
                  busy={busy}
                  devices={devices}
                  onOption={(o) => void send(o)}
                  onApprove={() => void approve()}
                  onAdd={onAdd}
                />
              ),
            )}
            {busy && busy !== "approve" && <Working />}
          </div>
        )}
      </div>

      <div className="shrink-0 px-4 pt-2 pb-[max(12px,env(safe-area-inset-bottom))]">
        <form className="mx-auto flex max-w-xl items-end gap-2 rounded-[26px] border bg-card p-2 pl-4 shadow-[0_2px_12px_rgba(0,0,0,0.06)] focus-within:border-primary/40" onSubmit={(e) => { e.preventDefault(); void send() }}>
          <textarea
            ref={field}
            value={text}
            onChange={(e) => { setText(e.target.value); grow() }}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() } }}
            rows={1}
            maxLength={500}
            placeholder={live?.status === "clarify" ? "직접 답하기" : turns.length ? "다른 에이전트 만들기" : "만들고 싶은 에이전트를 적어 주세요"}
            aria-label="Studio에게 보낼 말"
            className="max-h-40 min-h-9 flex-1 resize-none bg-transparent py-2 text-base leading-snug outline-none placeholder:text-muted-foreground"
          />
          <button type="submit" disabled={Boolean(busy) || !text.trim()} aria-label="보내기" className="grid size-9 shrink-0 place-items-center rounded-full bg-foreground text-background transition-opacity disabled:opacity-25">
            {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" strokeWidth={2.25} />}
          </button>
        </form>
        <p className="mx-auto mt-2 flex max-w-xl items-center justify-center gap-1.5 text-[11px] text-muted-foreground">
          <ShieldCheck className="size-3" strokeWidth={1.75} />만든 에이전트는 기기를 직접 움직이지 않고 LG Home Agent에게 부탁해요
        </p>
      </div>
    </section>
  )
}
