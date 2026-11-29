"use client"

// Agent Studio inside the Hub: a sentence -> Studio fills its form and checks it -> the person reads
// what it will do and which permissions it will ask for, approves -> it is deployed with its own
// public Agent Card and is private to them until they add it to the home (or share it).
import { ArrowRight, Check, ChevronLeft, KeyRound, Loader2, ShieldCheck } from "lucide-react"
import { useEffect, useState } from "react"
import { toast } from "sonner"

import { api, useApi } from "@workspace/core/api"
import { GoogleSetupForm, useGoogleSetup } from "@workspace/core/components/google-setup"
import { permission, timeAgo } from "@workspace/core/labels"
import type { Device } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import { cn } from "@workspace/ui/lib/utils"

type Draft = {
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
  card_url?: string | null
  /** clarify: the choices Studio offers for its question */
  options?: string[] | null
  /** what the agent needs before it can work, e.g. a Google login with a read-only scope */
  needs?: Need[]
}

type Need = { kind: "login"; provider: string; service: string; scopes?: string[]; why: string }

const STEPS = ["요청", "질문", "로그인", "확인"]

/** Where a draft is in Studio's steps: 0 request, 1 question, 2 login, 3 review. */
function stepOf(draft: Draft, loginSeen: boolean) {
  if (draft.status === "clarify") return 1
  if ((draft.status === "ready" || draft.status === "registered") && draft.needs?.length && !loginSeen) return 2
  return 3
}

function Steps({ at, asked, login }: { at: number; asked: boolean; login: boolean }) {
  const steps = STEPS.filter((s) => (s !== "질문" || asked) && (s !== "로그인" || login))
  const current = Math.max(0, steps.indexOf(STEPS[at]!))
  return (
    <ol className="flex items-center gap-2 text-xs" aria-label="만드는 단계">
      {steps.map((s, i) => (
        <li key={s} className={cn("flex items-center gap-2", i <= current ? "text-primary" : "text-muted-foreground")}>
          <span className={cn("grid size-5 place-items-center rounded-full text-[11px] tabular-nums", i < current ? "bg-primary text-primary-foreground" : i === current ? "border border-primary" : "border")}>
            {i < current ? <Check className="size-3" strokeWidth={2.5} /> : i + 1}
          </span>
          {s}
          {i < steps.length - 1 && <span className="h-px w-3 bg-border" />}
        </li>
      ))}
    </ol>
  )
}

/** Plain words for a Google scope the agent asks for. */
const SCOPE_WORDS: Record<string, string> = {
  "https://www.googleapis.com/auth/gmail.readonly": "Gmail 메일 읽기 (보내기·지우기 없음)",
  "https://www.googleapis.com/auth/calendar.readonly": "Google 캘린더 일정 읽기 (바꾸기 없음)",
  "https://www.googleapis.com/auth/calendar.events": "Google 캘린더 일정 읽기·만들기 (만들기 전에 확인, 지우기 없음)",
}

function LoginStep({ needs, onNext }: { needs: Need[]; onNext: () => void }) {
  const google = needs.some((n) => n.provider === "google")
  const setup = useGoogleSetup(google)
  if (google && setup.data && !setup.data.configured) {
    return <GoogleSetupForm setup={setup.data} onDone={() => void setup.reload()} />
  }
  if (google && !setup.data && !setup.error) {
    return <div className="grid place-items-center py-8"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
  }
  return (
    <div className="grid gap-4">
      {needs.map((n) => (
        <div key={n.service} className="grid gap-3">
          <span className="grid size-11 place-items-center rounded-xl bg-primary/10 text-primary"><KeyRound className="size-5" strokeWidth={1.75} /></span>
          <div className="grid gap-1">
            <h3 className="text-lg font-medium">{n.service} 로그인이 필요해요</h3>
            <p className="text-sm text-muted-foreground">{n.why}</p>
          </div>
          {n.scopes && n.scopes.length > 0 && (
            <ul className="grid gap-1.5 rounded-lg bg-muted p-3 text-sm">
              {n.scopes.map((s) => (
                <li key={s} className="grid grid-cols-[16px_1fr] gap-2"><Check className="mt-0.5 size-4 text-primary" strokeWidth={2} />{SCOPE_WORDS[s] ?? s}</li>
              ))}
            </ul>
          )}
        </div>
      ))}
      <p className="flex gap-2 text-xs text-muted-foreground">
        <ShieldCheck className="mt-0.5 size-3.5 shrink-0" strokeWidth={1.75} />
        로그인은 우리 집에 추가할 때 해요. 로그인 정보는 허브에만 남고, 에이전트는 쓸 때마다 잠깐 쓰는 토큰만 받아요
      </p>
      <Button className="h-11" onClick={onNext}>계속<ArrowRight /></Button>
    </div>
  )
}

const STATUS: Record<string, string> = {
  new: "만드는 중",
  blocked: "안전 검사에서 막힘",
  failed: "만들지 못함",
  clarify: "질문이 있어요",
  unsupported: "지원하지 않는 요청",
  invalid: "규칙을 만들지 못함",
  ready: "승인을 기다려요",
  registered: "허브에 등록됨",
}
const EXAMPLES = [
  "밤 10시 반에 침실 조명 끄고 수면 온도로 맞춰 줘",
  "저녁 식단을 함께 돌아봐 주는 코치",
  "잘 때는 침실 수면 모드를 지켜 줘",
]

function DraftCard({ draft, devices, onDraft, onAdd }: { draft: Draft; devices: Device[] | null; onDraft: (d: Draft) => void; onAdd: (agentId: string) => void }) {
  const [answer, setAnswer] = useState("")
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loginSeen, setLoginSeen] = useState(draft.status === "registered")
  const [asked, setAsked] = useState(draft.status === "clarify")
  useEffect(() => {
    if (draft.status === "clarify") setAsked(true)
  }, [draft.status])
  const act = async (path: string, body?: unknown, label = "go") => {
    setBusy(label)
    setError(null)
    try {
      const next = await api<Draft>(path, { method: "POST", body })
      onDraft(next)
      setAnswer("")
      return next
    } catch (err) {
      setError((err as Error).message)
      return null
    } finally {
      setBusy(null)
    }
  }
  const step = stepOf(draft, loginSeen)
  const failed = ["blocked", "unsupported", "invalid", "failed"].includes(draft.status)
  const done = draft.status === "registered"
  return (
    <section className="grid gap-5 rounded-xl border bg-card p-4">
      {!failed && <Steps at={step} asked={asked} login={Boolean(draft.needs?.length)} />}
      <div className="grid gap-1">
        <span className={cn("text-xs", failed ? "text-destructive" : done ? "text-primary" : "text-muted-foreground")}>{STATUS[draft.status] ?? draft.status} · {timeAgo(draft.updated_at)}</span>
        <p className="text-[15px] leading-relaxed whitespace-pre-line">{draft.request}</p>
      </div>

      {draft.status === "clarify" && (
        <div className="grid gap-3">
          <h3 className="text-lg font-medium">{draft.question}</h3>
          {draft.options && draft.options.length > 0 && (
            <div className="grid gap-2">
              {draft.options.map((o) => (
                <Button key={o} variant="outline" className="h-12 justify-between text-base" disabled={Boolean(busy)} onClick={() => void act(`studio/drafts/${draft.id}/answer`, { answer: o }, o)}>
                  {o}{busy === o ? <Loader2 className="animate-spin" /> : <ArrowRight className="text-muted-foreground" />}
                </Button>
              ))}
            </div>
          )}
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void act(`studio/drafts/${draft.id}/answer`, { answer }, "typed") }}>
            <Input id="studio-answer" aria-label="직접 답하기" placeholder={draft.options?.length ? "다른 답 직접 입력" : "답"} value={answer} onChange={(e) => setAnswer(e.target.value)} maxLength={200} required className="h-10" />
            <Button type="submit" variant={draft.options?.length ? "secondary" : "default"} className="h-10" disabled={Boolean(busy) || !answer.trim()}>{busy === "typed" ? <Loader2 className="animate-spin" /> : "답하기"}</Button>
          </form>
        </div>
      )}

      {step === 2 && draft.needs && <LoginStep needs={draft.needs} onNext={() => setLoginSeen(true)} />}

      {failed && (
        <div className="grid gap-1 text-sm">
          <p className="text-destructive">{draft.reason || "이 요청으로는 에이전트를 만들 수 없어요"}</p>
          {draft.errors.map((e) => <p key={e} className="text-muted-foreground">{e}</p>)}
        </div>
      )}

      {step === 3 && (draft.status === "ready" || done) && (
        <>
          <div className="grid gap-2">
            <h3 className="text-xs text-muted-foreground">하는 일</h3>
            <ul className="grid gap-1.5 text-sm">
              {draft.summary.map((line) => (
                <li key={line} className="grid grid-cols-[16px_1fr] gap-2"><Check className="mt-0.5 size-4 text-muted-foreground" strokeWidth={1.5} />{line}</li>
              ))}
            </ul>
          </div>
          <div className="grid gap-2">
            <h3 className="text-xs text-muted-foreground">연결할 때 묻는 권한</h3>
            {draft.permissions.length === 0 ? (
              <p className="text-sm text-muted-foreground">없어요. 기기를 맡지 않는 대화형 에이전트예요</p>
            ) : (
              <ul className="divide-y rounded-lg border">
                {draft.permissions.map((p) => {
                  const perm = permission(p, devices)
                  return (
                    <li key={p} className="grid gap-0.5 px-3 py-2.5 text-sm">
                      <span>{perm.label}</span>
                      <span className="text-xs text-muted-foreground">{perm.detail}</span>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
          {draft.warnings.length > 0 && <p className="text-sm text-muted-foreground">{draft.warnings.join(" · ")}</p>}
        </>
      )}

      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {step === 3 && draft.status === "ready" && (
        <Button className="h-11" disabled={Boolean(busy)} onClick={async () => { if (await act(`studio/drafts/${draft.id}/approve`, undefined, "approve")) toast.success("허브에 등록했어요") }}>
          {busy === "approve" ? <Loader2 className="animate-spin" /> : null}승인하고 등록<ArrowRight />
        </Button>
      )}
      {done && draft.agent_id && (
        <div className="grid gap-2">
          <Button className="h-11" onClick={() => onAdd(draft.agent_id!)}>{draft.needs?.length ? "로그인하고 우리 집에 추가" : "우리 집에 추가"}<ArrowRight /></Button>
          <p className="text-xs text-muted-foreground">지금은 나만 보여요. 에이전트 화면에서 허브에 공유할 수 있어요</p>
        </div>
      )}
    </section>
  )
}

export function StudioScreen({ devices, onBack, onAdd }: { devices: Device[] | null; onBack: () => void; onAdd: (agentId: string) => void }) {
  const [request, setRequest] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const recent = useApi<Draft[]>("studio/drafts?limit=5", { interval: 15000 })

  const make = async (text = request) => {
    if (!text.trim() || busy) return
    setBusy(true)
    setError(null)
    setDraft(null)
    try {
      setDraft(await api<Draft>("studio/drafts", { method: "POST", body: { request: text.trim() } }))
      void recent.reload()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid content-start gap-6 px-4 pt-2 pb-8">
      <header className="flex items-center gap-2">
        <Button variant="ghost" size="icon" className="-ml-2 size-9" onClick={onBack} aria-label="허브로 돌아가기"><ChevronLeft /></Button>
        <h1 className="text-xl font-medium">에이전트 만들기</h1>
      </header>

      <form className="grid gap-3" onSubmit={(e) => { e.preventDefault(); void make() }}>
        <label htmlFor="studio-request" className="text-sm text-muted-foreground">원하는 일을 한 문장으로 적으면 Studio가 에이전트로 만들어요</label>
        <textarea
          id="studio-request"
          value={request}
          onChange={(e) => setRequest(e.target.value)}
          rows={3}
          maxLength={500}
          placeholder="예: 밤 11시에 침실 조명을 꺼 줘"
          className="min-h-24 resize-none rounded-xl border bg-card px-3.5 py-3 text-base leading-relaxed outline-none placeholder:text-muted-foreground focus:border-primary/40"
        />
        <div className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1">
          {EXAMPLES.map((x) => (
            <button key={x} type="button" onClick={() => setRequest(x)} className="h-8 shrink-0 rounded-lg border bg-card px-3 text-sm text-foreground/80 transition-colors hover:bg-accent">{x}</button>
          ))}
        </div>
        <Button type="submit" className="h-11" disabled={busy || !request.trim()}>
          {busy ? <><Loader2 className="animate-spin" />만드는 중</> : "만들기"}
        </Button>
        {busy && <p className="text-sm text-muted-foreground">입력을 검사하고, 양식을 채우고, 권한을 잠그는 중이에요. 10초쯤 걸려요</p>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </form>

      {draft && <DraftCard draft={draft} devices={devices} onDraft={setDraft} onAdd={onAdd} />}

      {(recent.data?.length ?? 0) > 0 && (
        <section className="grid gap-2">
          <h2 className="text-sm text-muted-foreground">최근에 만든 것</h2>
          <ul className="divide-y rounded-xl border bg-card">
            {recent.data!.filter((d) => d.id !== draft?.id).map((d) => (
              <li key={d.id}>
                <button type="button" onClick={() => setDraft(d)} className="grid w-full gap-0.5 px-4 py-3 text-left transition-colors hover:bg-accent">
                  <span className="truncate text-sm">{d.request.split("\n")[0]}</span>
                  <span className="text-xs text-muted-foreground">{STATUS[d.status] ?? d.status} · {timeAgo(d.updated_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}
