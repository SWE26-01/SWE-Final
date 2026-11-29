"use client"

// One agent, in a sheet over whatever the person was looking at (a bottom drawer on phones):
// what it can do (the skills of its A2A Agent Card; first when it has any), overview (devices,
// shared state, who made it, routine), chat, connection (approve permissions,
// give the settings it needs, connect, hand devices over, disconnect), settings and activity (Hub
// record + Collector request flows). Both apps use it: Agent Cloud and the smart home app.
import { BadgeCheck, Camera, Check, Clock, Loader2, Lock, LogIn, Share2, Trash2 } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { toast } from "sonner"

import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Badge } from "@workspace/ui/components/badge"
import { Button } from "@workspace/ui/components/button"
import { Checkbox } from "@workspace/ui/components/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@workspace/ui/components/dialog"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@workspace/ui/components/drawer"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@workspace/ui/components/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@workspace/ui/components/tabs"
import { Textarea } from "@workspace/ui/components/textarea"
import { cn } from "@workspace/ui/lib/utils"

import { ApiError, BASE_PATH, api, useApi } from "../api.ts"
import { useIsMobile } from "../hooks/use-mobile.ts"
import { kindIcon } from "../icons.tsx"
import {
  FIELDS, ORIGINS, ROLES, SKILLS, actionLine, actionText, agentNote, codeText, countText, dateText, deviceName, displayName, isRoutine,
  kindOf, makerText, nameOf, permission, spaceName, stateOf, stateText, timeAgo,
} from "../labels.ts"
import { fieldStatus, isGoogleSignIn, missingSettings, typedSettings } from "../settings.ts"
import { GoogleSetupForm, useGoogleSetup } from "./google-setup.tsx"
import type { Agent, Connection, Device, Flow, SettingField, SettingsStatus } from "../types.ts"
import { AgentAvatar, Status, StarButton } from "./bits.tsx"
import { motion, rise } from "./motion.tsx"
import { useConfirm } from "./confirm.tsx"
import { Markdown } from "./markdown.tsx"

/** Off to Google's sign-in page (the Hub makes the address); Google comes back to Agent Cloud's callback route. */
async function connectGoogle(body: { agent_id: string } | { connection_id: string }) {
  const return_to = BASE_PATH === "/home" ? "home" : "cloud" // the smart home app or Agent Cloud
  // origin: Google comes back to this same site (the Hub picks its registered address for it)
  const { url } = await api<{ url?: string }>("hub/oauth/google/start", { method: "POST", body: { ...body, return_to, origin: window.location.origin } })
  if (!isGoogleSignIn(url)) throw new Error("Google 로그인 주소를 받지 못했어요")
  window.location.assign(url)
}

/** The settings an agent asks for: text, secret (never shown back, only 저장됨) and a Google account. */
function SettingsFields({ schema, values, status, disabled, onChange, onGoogle }: {
  schema: SettingField[]
  values: Record<string, string>
  status?: SettingsStatus | null
  disabled?: boolean
  onChange: (name: string, value: string) => void
  onGoogle: () => Promise<void>
}) {
  const [google, setGoogle] = useState(false)
  const [setupNeeded, setSetupNeeded] = useState(false)
  const setup = useGoogleSetup(setupNeeded)
  const signIn = async () => {
    setGoogle(true)
    try {
      await onGoogle() // leaves the page on success
    } catch (err) {
      const e = err as ApiError
      // The Hub has no Google client yet: ask for it here, then sign in.
      if (e.status === 409 && e.reasonCode === "GOOGLE_NOT_SET_UP") setSetupNeeded(true)
      else toast.error(e.message)
      setGoogle(false)
    }
  }
  return (
    <div className="grid gap-3">
      {schema.map((f) => {
        const saved = fieldStatus(status, f.name)
        if (f.type === "oauth") {
          return (
            <div key={f.name} className="grid gap-2 rounded-xl border bg-card p-3">
              <span className="flex items-center gap-2 text-sm font-medium">
                {f.label}
                {f.required && <Badge variant="outline">필수</Badge>}
              </span>
              {saved.saved && (
                <p className="flex items-center gap-1.5 text-sm font-medium text-primary">
                  <Check className="size-4" />Google 계정 연결됨{saved.email ? ` (${saved.email})` : ""}
                </p>
              )}
              {setupNeeded && setup.data && !setup.data.configured ? (
                <GoogleSetupForm setup={setup.data} onDone={() => { setSetupNeeded(false); void signIn() }} />
              ) : (
                <Button type="button" variant={saved.saved ? "outline" : "default"} size="sm" className="w-fit" disabled={disabled || google} onClick={() => void signIn()}>
                  {google ? <Loader2 className="animate-spin" /> : <LogIn />}
                  {saved.saved ? "다른 Google 계정 연결" : "Google 계정 연결"}
                </Button>
              )}
              {f.help && <small className="text-xs text-muted-foreground">{f.help}</small>}
            </div>
          )
        }
        return (
          <div key={f.name} className="grid gap-1.5">
            <Label htmlFor={`setting-${f.name}`}>
              {f.label}
              {f.required && <span className="text-destructive" aria-hidden="true">*</span>}
              {saved.saved && <Badge variant="secondary">저장됨</Badge>}
            </Label>
            <Input
              id={`setting-${f.name}`}
              type={f.type === "secret" ? "password" : "text"}
              autoComplete={f.type === "secret" ? "new-password" : "off"}
              required={f.required && !saved.saved}
              value={values[f.name] ?? ""}
              placeholder={saved.saved ? "바꾸려면 새로 입력하세요" : undefined}
              onChange={(e) => onChange(f.name, e.target.value)}
              disabled={disabled}
            />
            {f.help && <small className="text-xs text-muted-foreground">{f.help}</small>}
          </div>
        )
      })}
    </div>
  )
}

function TokenDialog({ result, agent, onClose }: { result: any; agent: Agent; onClose: () => void }) {
  // Agents on the Hub's partner hosts get their token from the Hub itself (spec 6): it never reaches the screen.
  const launch = typeof result.launch === "string" ? result.launch : ""
  const handedOver = !result.token && launch === "handed_over"
  const handoverFailed = !result.token && launch.startsWith("handover_failed")
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{displayName(agent)} 연결됨</DialogTitle>
          <DialogDescription>
            {handedOver
              ? "에이전트에게 전달했어요. Agent Cloud가 토큰을 에이전트에게 바로 넘겨서 화면에는 나타나지 않아요."
              : handoverFailed
                ? "에이전트에게 토큰을 전달하지 못했어요. 연결은 유지돼요."
                : result.token
                  ? "이 에이전트의 토큰은 지금 한 번만 보여 드려요. Agent Cloud에는 해시만 남아요."
                  : `기본 에이전트는 .env에 있는 자기 토큰(${result.token_env})을 그대로 써요.`}
          </DialogDescription>
        </DialogHeader>
        {handedOver && (
          <p className="flex items-center gap-2.5 rounded-xl bg-primary/10 p-3 text-sm font-semibold text-primary">
            <Check className="size-5 shrink-0" />에이전트에게 전달했어요
          </p>
        )}
        {handoverFailed && (
          <Alert variant="destructive">
            <AlertDescription>
              {launch.replace(/^handover_failed:?\s*/, "") || "에이전트가 답하지 않았어요"}. 에이전트가 켜져 있는지 확인하고, 연결을 해제한 뒤 다시 연결하세요.
            </AlertDescription>
          </Alert>
        )}
        {result.token && (
          <>
            <code className="block rounded-lg border border-dashed border-primary/40 bg-muted/50 p-3 font-mono text-xs break-all select-all">{result.token}</code>
            <p className="text-sm text-muted-foreground">
              {agent.origin === "studio"
                ? result.launch === "started"
                  ? "Studio 에이전트는 이 토큰으로 바로 실행됐어요. 따로 할 일은 없어요."
                  : `실행기에 전달하지 못했어요 (${result.launch ?? "실행기 없음"}). 연결은 유지돼요.`
                : "외부 에이전트 운영자에게 전달하세요. 이 토큰으로 Gateway와 다른 에이전트에 요청해요."}
            </p>
          </>
        )}
        <DialogFooter>
          <Button onClick={onClose}>확인</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

const PERMISSION_GROUPS = [
  { kind: "request", title: "LG Home Agent에게 부탁할 기기" },
  { kind: "context", title: "읽을 다른 에이전트의 상태" },
  { kind: "device", title: "맡을 기기" },
]

/** Approve permissions and connect (install), or disconnect. */
export function ConnectPanel({ agent, devices, agents, onChanged }: { agent: Agent; devices?: Device[] | null; agents?: Agent[] | null; onChanged: () => void }) {
  const [picked, setPicked] = useState(() => new Set(agent.permissions))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [result, setResult] = useState<any>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [dialog, ask] = useConfirm()
  const permsKey = agent.permissions.join("|")
  useEffect(() => {
    setPicked(new Set(agent.permissions))
  }, [agent.id, permsKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const schema = agent.settings_schema ?? []
  // Required settings block connecting until given (a Google account: until the Hub reports it).
  const missing = agent.connected ? [] : missingSettings(schema, values, agent.settings_status)

  const step = async (fn: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
    } catch (err) {
      setError(err as Error)
    } finally {
      setBusy(false)
      onChanged()
    }
  }
  const connectNow = () =>
    api("hub/connections", {
      method: "POST",
      body: { agent_id: agent.id, permissions: [...picked], ...(schema.length ? { settings: typedSettings(values) } : {}) },
    })
  const connected = (r: any) => {
    setResult(r)
    toast.success(`${displayName(agent)}을(를) 우리 집에 연결했어요`)
  }

  const connect = () =>
    step(async () => {
      try {
        connected(await connectNow())
      } catch (err) {
        const e = err as ApiError
        if (e.reasonCode !== "OWNERSHIP_CONFLICT" || !e.detail?.owners) throw err
        // Each device has one owner: offer to release the current owners first.
        const owners = e.detail.owners as Record<string, string>
        const holders = [...new Set(Object.values(owners))]
        const names = holders.map((id) => nameOf(id, agents)).join(", ")
        const owned = Object.keys(owners).map((d) => deviceName(d, devices)).join(", ")
        const ok = await ask({
          title: "이미 주인이 있는 기기예요",
          body: (
            <p>
              <strong>{owned}</strong>의 주인은 지금 <strong>{names}</strong>예요. 기기마다 주인은 하나라서, {names} 연결을 해제해야 {displayName(agent)}을(를) 연결할 수 있어요.
            </p>
          ),
          confirm: `${names} 해제하고 연결`,
        })
        if (!ok) return
        for (const holder of holders) {
          const [conn] = await api<any[]>(`hub/connections?agent_id=${encodeURIComponent(holder)}&active=true`)
          if (conn) await api(`hub/connections/${conn.id}`, { method: "DELETE" })
        }
        connected(await connectNow())
      }
    })

  const disconnect = () =>
    step(async () => {
      const ok = await ask({
        title: `${displayName(agent)} 연결을 해제할까요?`,
        body: "허용한 권한과 기기 주인이 바로 풀리고, Studio 에이전트는 멈춰요. 언제든 다시 연결할 수 있어요.",
        confirm: "연결 해제",
        danger: true,
      })
      if (!ok) return
      await api(`hub/connections/${agent.connection_id}`, { method: "DELETE" })
      toast("연결을 해제했어요")
    })

  const remove = () =>
    step(async () => {
      const ok = await ask({ title: `${displayName(agent)}을(를) 삭제할까요?`, body: "Agent Cloud와 카탈로그에서 사라지고, 연결도 함께 끊겨요. 되돌릴 수 없어요.", confirm: "삭제", danger: true })
      if (!ok) return
      await api(`hub/agents/${agent.id}`, { method: "DELETE" })
      toast("삭제했어요")
    })

  const refresh = () =>
    step(async () => {
      await api(`hub/agents/${agent.id}/refresh`, { method: "POST" })
      toast("Agent Card를 새로 읽었어요")
    })

  const toggle = (p: string) =>
    setPicked((s) => {
      const n = new Set(s)
      if (n.has(p)) n.delete(p)
      else n.add(p)
      return n
    })

  const perms = agent.permissions.map((p) => ({ p, ...permission(p, devices) }))
  return (
    <section className="grid gap-3" aria-label="Connection">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-muted-foreground">{agent.connected ? "허용한 권한" : "연결하면 허용할 권한"}</h3>
        <Badge variant="secondary">{agent.permissions.length}개</Badge>
      </div>
      {agent.permissions.length === 0 && <p className="text-sm text-muted-foreground">요청한 권한이 없어요.</p>}
      {PERMISSION_GROUPS.map(({ kind, title }) => {
        const group = perms.filter((x) => x.kind === kind)
        if (group.length === 0) return null
        return (
          <div key={kind} className="grid gap-2">
            <h4 className="text-xs font-semibold text-muted-foreground">{title}</h4>
            <ul className="grid gap-2">
              {group.map((perm) => {
                const Icon = perm.kind === "context" ? Share2 : kindIcon(kindOf(perm.id, devices))
                return (
                  <li key={perm.p}>
                    <label className="flex cursor-pointer items-center gap-3 rounded-xl border bg-card p-3 has-disabled:cursor-default">
                      <Checkbox checked={agent.connected || picked.has(perm.p)} disabled={agent.connected || busy} onCheckedChange={() => toggle(perm.p)} />
                      <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary"><Icon className="size-4" /></span>
                      <span className="grid min-w-0">
                        <strong className="text-sm">{perm.label}</strong>
                        <small className="text-xs text-muted-foreground">{perm.detail}</small>
                      </span>
                    </label>
                  </li>
                )
              })}
            </ul>
          </div>
        )
      })}
      {!agent.connected && schema.length > 0 && (
        <div className="grid gap-2">
          <h4 className="text-xs font-semibold text-muted-foreground">연결할 때 필요한 설정</h4>
          <SettingsFields
            schema={schema}
            values={values}
            status={agent.settings_status}
            disabled={busy}
            onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
            onGoogle={() => connectGoogle({ agent_id: agent.id })}
          />
        </div>
      )}
      {error && (
        <Alert variant="destructive">
          <AlertDescription>{error.message}</AlertDescription>
        </Alert>
      )}
      {/* stays in reach at the bottom of a phone's drawer, however long the list */}
      <div className="sticky bottom-0 -mx-1 flex flex-wrap items-center gap-2 bg-background/95 px-1 py-2 backdrop-blur">
        {agent.connected ? (
          <Button variant="outline" disabled={busy} onClick={disconnect}>연결 해제</Button>
        ) : (
          <Button disabled={busy || missing.length > 0} onClick={connect}>{busy ? "처리 중…" : "우리 집에 연결"}</Button>
        )}
        {missing.length > 0 && (
          <span className="w-full text-xs text-muted-foreground">
            먼저 {missing.map((f) => f.label).join(", ")}{missing.some((f) => f.type === "oauth") ? "을(를) 연결하거나 입력해 주세요" : "을(를) 입력해 주세요"}
          </span>
        )}
        {agent.url && <Button variant="ghost" disabled={busy} onClick={refresh}>카드 새로 읽기</Button>}
        {agent.origin !== "platform" && agent.mine && (
          <Button variant="ghost" className="text-destructive" disabled={busy} onClick={remove}><Trash2 />삭제</Button>
        )}
      </div>
      {dialog}
      {result && <TokenDialog result={result} agent={agent} onClose={() => setResult(null)} />}
    </section>
  )
}

/** A connected agent's settings, changed later (PUT /connections/{id}/settings). Secrets show only as 저장됨. */
function SettingsPanel({ agent, onChanged }: { agent: Agent; onChanged: () => void }) {
  const id = agent.connection_id
  const conns = useApi<Connection[]>(id ? `hub/connections?agent_id=${encodeURIComponent(agent.id)}&active=true` : null)
  const status = conns.data?.find((c) => c.id === id)?.settings_status ?? null
  const [values, setValues] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const schema = agent.settings_schema ?? []
  const changed = typedSettings(values)
  if (!agent.connected || !id) return <p className="text-sm text-muted-foreground">우리 집에 연결하면 설정을 바꿀 수 있어요.</p>
  const save = async () => {
    setBusy(true)
    try {
      await api(`hub/connections/${id}/settings`, { method: "PUT", body: { settings: changed } })
      setValues({})
      toast.success("설정을 저장했어요")
      void conns.reload()
      onChanged()
    } catch (err) {
      toast.error((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="grid gap-4" aria-label="설정">
      <SettingsFields
        schema={schema}
        values={values}
        status={status}
        disabled={busy}
        onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
        onGoogle={() => connectGoogle({ connection_id: id })}
      />
      {schema.some((f) => f.type !== "oauth") && (
        <div className="flex flex-wrap items-center gap-3">
          <Button disabled={busy || Object.keys(changed).length === 0} onClick={() => void save()}>{busy ? "저장하는 중…" : "저장"}</Button>
          <small className="text-xs text-muted-foreground">비밀 값은 다시 보여 주지 않아요. 바꿀 값만 새로 입력하세요.</small>
        </div>
      )}
      {conns.error && <Alert variant="destructive"><AlertDescription>{conns.error.message}</AlertDescription></Alert>}
    </section>
  )
}

/** Its maker lists it in the catalog for everyone, or takes it back. */
export function ShareToggle({ agent, onChanged }: { agent: Agent; onChanged: (a?: Agent) => void }) {
  const [busy, setBusy] = useState(false)
  if (!agent.mine || agent.origin === "platform") return null
  const flip = async () => {
    setBusy(true)
    try {
      onChanged(await api<Agent>(`hub/agents/${agent.id}/share`, { method: "POST", body: { shared: !agent.shared } }))
      toast.success(agent.shared ? "공유를 멈췄어요" : "카탈로그에 공유했어요")
    } catch (err) {
      toast.error((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={cn("flex flex-wrap items-center gap-3 rounded-xl border p-3", agent.shared && "border-primary/30 bg-primary/5")}>
      <span className={cn("grid size-9 place-items-center rounded-lg", agent.shared ? "bg-primary text-primary-foreground" : "bg-primary/10 text-primary")}><Share2 className="size-4" /></span>
      <p className="grid min-w-40 flex-1 text-sm">
        <strong>{agent.shared ? "카탈로그에 공유 중" : "나만 보이는 에이전트"}</strong>
        <small className="text-muted-foreground">{agent.shared ? "누구나 찾아서 설치할 수 있어요." : "공유하면 다른 사람도 찾아 설치할 수 있어요."}</small>
      </p>
      <Button size="sm" variant={agent.shared ? "outline" : "default"} disabled={busy} onClick={flip}>{agent.shared ? "공유 중지" : "공유하기"}</Button>
    </div>
  )
}

/** A routine agent (asks the LG Home Agent at a time of day): run it now. */
export function RoutineRun({ agent, onChanged }: { agent: Agent; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  if (!isRoutine(agent)) return null
  const run = async () => {
    setBusy(true)
    try {
      const { results } = await api<{ results: any[] }>(`hub/agents/${agent.id}/run`, { method: "POST" })
      const r = results[0] ?? {}
      if (r.accepted) toast.success(`실행했어요${r.delegated_to ? ` · ${nameOf(r.delegated_to)}에게 위임됨` : ""}`)
      else toast.error(`거절됐어요: ${r.message || codeText(r.reason_code)}`)
      onChanged()
    } catch (err) {
      toast.error((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border p-3">
      <span className="grid size-9 place-items-center rounded-lg bg-primary/10 text-primary"><Clock className="size-4" /></span>
      <p className="grid min-w-40 flex-1 text-sm">
        <strong>정해진 시각에 LG Home Agent에게 부탁해요</strong>
        <small className="text-muted-foreground">{agent.connected ? agent.description : "연결해야 실행할 수 있어요."}</small>
      </p>
      <Button size="sm" disabled={busy || !agent.connected} onClick={run}>{busy ? "실행 중…" : "지금 실행"}</Button>
    </div>
  )
}

/** What the agent can do, as its A2A Agent Card says: one numbered card per skill, its example
 * requests (a tap tries one in the 대화 tab) and whether it takes photos. */
function Abilities({ agent, onTry }: { agent: Agent; onTry?: (example: string) => void }) {
  const skills = agent.abilities ?? []
  if (skills.length === 0) return <p className="text-sm text-muted-foreground">이 에이전트의 Agent Card에는 기능 설명이 없어요.</p>
  return (
    <div className="grid gap-3">
      <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <BadgeCheck className="size-3.5 text-primary" strokeWidth={1.75} />
        A2A Agent Card에 적힌 기능 {skills.length}가지
      </p>
      <ol className="grid gap-2">
        {skills.map((s, i) => (
          <motion.li key={`${s.name}-${i}`} {...rise(i)} className="grid grid-cols-[28px_minmax(0,1fr)] gap-3 rounded-2xl border bg-card p-4">
            <span className="grid size-7 place-items-center rounded-full bg-primary/10 text-sm font-medium text-primary tabular-nums">{i + 1}</span>
            <div className="grid min-w-0 gap-1.5 break-keep">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[15px] font-medium">{s.name}</span>
                {s.photos && (
                  <Badge variant="secondary" className="gap-1 font-normal"><Camera className="size-3" />사진</Badge>
                )}
              </div>
              {s.description && <p className="text-sm leading-relaxed text-muted-foreground">{s.description}</p>}
              {s.examples.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {s.examples.map((e) =>
                    onTry ? (
                      <button key={e} type="button" onClick={() => onTry(e)} className="rounded-full border bg-background px-3 py-1 text-xs transition-colors hover:border-primary/40 hover:text-primary">
                        “{e}”
                      </button>
                    ) : (
                      <span key={e} className="rounded-full border px-3 py-1 text-xs text-muted-foreground">“{e}”</span>
                    ),
                  )}
                </div>
              )}
            </div>
          </motion.li>
        ))}
      </ol>
      {agent.card_url && <p className="truncate font-mono text-[11px] text-muted-foreground" title={agent.card_url}>{agent.card_url}</p>}
    </div>
  )
}

function Overview({ agent, devices, onChanged }: { agent: Agent; devices?: Device[] | null; onChanged: () => void }) {
  const reads = agent.permissions.filter((p) => p.startsWith("context:")).map((p) => permission(p, devices))
  return (
    <div className="grid gap-4">
      {agent.description && <p className="text-sm leading-relaxed text-foreground/80">{agent.description}</p>}
      <RoutineRun agent={agent} onChanged={onChanged} />
      <ShareToggle agent={agent} onChanged={onChanged} />
      {agent.owned_devices.length > 0 && (
        <section className="grid gap-2">
          <h3 className="text-sm font-semibold text-muted-foreground">맡는 기기</h3>
          <ul className="divide-y rounded-xl border bg-card">
            {agent.owned_devices.map((id) => {
              const dev = devices?.find((d) => d.entity === id)
              const kind = kindOf(id, devices)
              const Icon = kindIcon(kind)
              const on = Boolean(dev && stateOf(kind, dev.state, dev.attributes).on)
              return (
                <li key={id} className="flex items-center gap-3 p-3">
                  <span className={cn("grid size-9 place-items-center rounded-lg", on ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground")}><Icon className="size-4" /></span>
                  <span className="grid flex-1 text-sm">
                    <strong>{deviceName(id, devices)}</strong>
                    <small className="text-muted-foreground">{spaceName(dev?.space)}</small>
                  </span>
                  <Badge variant={on ? "default" : "secondary"}>{stateText(dev) || "—"}</Badge>
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {(agent.provided_fields.length > 0 || reads.length > 0) && (
        <section className="grid gap-2">
          <h3 className="text-sm font-semibold text-muted-foreground">주고받는 상태</h3>
          <div className="flex flex-wrap gap-1.5">
            {agent.provided_fields.map((f) => <Badge key={f} variant="outline">공유: {FIELDS[f] ?? f}</Badge>)}
            {reads.map((r) => <Badge key={r.id} variant="outline">읽기: {r.label}</Badge>)}
          </div>
        </section>
      )}
      <section className="grid gap-2">
        <h3 className="text-sm font-semibold text-muted-foreground">정보</h3>
        <dl className="divide-y rounded-xl border bg-card px-3 text-sm">
          {[
            ["종류", ORIGINS[agent.origin]],
            ["역할", agent.role && (ROLES[agent.role] ?? agent.role)],
            ["공간", agent.space && spaceName(agent.space)],
            ["스킬", agent.skills.length > 0 && agent.skills.map((s) => SKILLS[s] ?? s).join(", ")],
            ["만든 사람", makerText(agent)],
            ["등록일", `${dateText(agent.created_at)} · 설치 ${countText(agent.installs)}`],
            ["Agent Card", agent.url],
          ]
            .filter(([, v]) => v)
            .map(([k, v]) => (
              <div key={k as string} className="flex justify-between gap-4 py-2.5">
                <dt className="shrink-0 text-muted-foreground">{k}</dt>
                <dd className={cn("text-right font-medium break-all", k === "Agent Card" && "font-mono text-xs")}>{v}</dd>
              </div>
            ))}
        </dl>
      </section>
    </div>
  )
}

const KEEP = 40 // messages kept per agent in this browser

function loadChat(id: string): { from: "me" | "agent"; text: string }[] {
  try {
    return JSON.parse(window.localStorage.getItem(`chat:${id}`) || "[]")
  } catch {
    return []
  }
}

function saveChat(id: string, messages: unknown[]) {
  try {
    window.localStorage.setItem(`chat:${id}`, JSON.stringify(messages.slice(-KEEP)))
  } catch {
    // private window: the conversation just isn't kept
  }
}

/** Talk with a connected agent (Hub POST /agents/{id}/chat). Kept only in this browser. */
export function AgentChat({ agent, fullHeight = false, activity, draft }: { agent: Agent; fullHeight?: boolean; activity?: string[]; draft?: string }) {
  const [messages, setMessages] = useState<{ from: "me" | "agent"; text: string }[]>([])
  const [text, setText] = useState(draft ?? "")
  useEffect(() => {
    if (draft) setText(draft) // an example tapped on the 기능 tab
  }, [draft])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    setMessages(loadChat(agent.id))
  }, [agent.id])
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" })
  }, [messages, busy, activity])

  const update = (next: typeof messages) => {
    setMessages(next)
    saveChat(agent.id, next)
  }
  const send = async () => {
    const message = text.trim()
    if (!message || busy) return
    const mine = [...messages, { from: "me" as const, text: message }]
    update(mine)
    setText("")
    setBusy(true)
    setError(null)
    try {
      const { reply } = await api<{ reply: string }>(`hub/agents/${agent.id}/chat`, { method: "POST", body: { message } })
      update([...mine, { from: "agent", text: reply || "(빈 답)" }])
    } catch (err) {
      setError(err as Error)
    } finally {
      setBusy(false)
    }
  }

  if (!agent.connected) {
    return (
      <div className="grid place-items-center gap-2 rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">
        <Lock className="size-5" />
        우리 집에 연결하면 대화할 수 있어요. 연결 탭에서 연결하세요.
      </div>
    )
  }
  return (
    <section className={cn("gap-3", fullHeight ? "flex min-h-0 flex-1 flex-col" : "grid")} aria-label={`${displayName(agent)}와 대화`}>
      <div role="log" aria-label="대화 내용" className={cn("grid content-start gap-2 overflow-y-auto rounded-xl border bg-card p-3", fullHeight ? "min-h-0 flex-1" : "max-h-[52svh] min-h-56")}>
        {messages.length === 0 && <p className="m-auto py-10 text-center text-sm text-muted-foreground">{displayName(agent)}에게 무엇이든 물어보세요. 대화는 이 브라우저에만 남아요.</p>}
        {messages.map((m, i) =>
          m.from === "me" ? (
            <div key={i} className="max-w-[86%] justify-self-end rounded-2xl rounded-br-md bg-primary px-3 py-2 text-sm whitespace-pre-wrap text-primary-foreground">{m.text}</div>
          ) : (
            <div key={i} className="max-w-[92%] rounded-2xl rounded-bl-md border bg-muted/40 px-3 py-2"><Markdown text={m.text} /></div>
          ),
        )}
        {busy && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-label="답을 쓰는 중"><Loader2 className="size-3.5 animate-spin" />답을 쓰는 중</p>
        )}
        {activity?.map((line) => <p key={line} className="text-xs text-muted-foreground">{line}</p>)}
        <div ref={end} />
      </div>
      {error && <Alert variant="destructive"><AlertDescription>{error.message}</AlertDescription></Alert>}
      <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); void send() }}>
        <Textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() } }}
          aria-label="메시지"
          placeholder={fullHeight ? "Home Agent에게 메시지 보내기" : "메시지 보내기 (Enter 전송, Shift+Enter 줄바꿈)"}
          rows={2}
          maxLength={2000}
          className="max-h-32 min-h-14 resize-none bg-card"
        />
        <Button type="submit" className={fullHeight ? "h-14 px-4" : undefined} disabled={busy || !text.trim()}>보내기</Button>
      </form>
      {messages.length > 0 && <Button variant="link" size="sm" className="self-end justify-self-end" disabled={busy} onClick={() => update([])}>대화 지우기</Button>}
    </section>
  )
}

function Activity({ agentId, agents, devices }: { agentId: string; agents?: Agent[] | null; devices?: Device[] | null }) {
  const { data, error } = useApi<{ hub: any[]; flows: Flow[]; collector: string }>(`hub/agents/${agentId}/activity?limit=12`, { interval: 5000 })
  return (
    <div className="grid gap-4">
      {error && <Alert variant="destructive"><AlertDescription>{error.message}</AlertDescription></Alert>}
      {data?.collector && data.collector !== "ok" && <p className="text-sm text-muted-foreground">요청 기록을 가져올 수 없어요 ({data.collector}).</p>}
      <section className="grid gap-2">
        <h3 className="text-sm font-semibold text-muted-foreground">최근 요청</h3>
        {data?.flows?.length === 0 && <p className="text-sm text-muted-foreground">아직 처리한 요청이 없어요.</p>}
        <ol className="divide-y rounded-xl border bg-card">
          {(data?.flows ?? []).map((f) => (
            <li key={f.flow} className="flex items-start gap-3 p-3">
              <span className={cn("mt-1.5 size-2.5 shrink-0 rounded-full", f.accepted === false ? "bg-muted-foreground/40" : "bg-primary")} />
              <span className="grid flex-1 text-sm">
                <strong>{actionLine(f.action, devices)}</strong>
                <small className="text-muted-foreground">
                  {f.requester && f.requester === f.entry ? `${nameOf(f.entry, agents)} 자동화 규칙` : `${nameOf(f.requester, agents)} → ${nameOf(f.entry, agents)}`} · {timeAgo(f.ended_at)}
                </small>
              </span>
              {f.accepted !== null && <Badge variant={f.accepted ? "default" : "secondary"}>{codeText(f.reason_code) || (f.accepted ? "허용" : "거절")}</Badge>}
            </li>
          ))}
        </ol>
      </section>
      <section className="grid gap-2">
        <h3 className="text-sm font-semibold text-muted-foreground">Agent Cloud 기록</h3>
        <ol className="divide-y text-sm">
          {(data?.hub ?? []).map((a, i) => (
            <li key={`${a.ts}-${i}`} className="flex justify-between gap-3 py-2">
              <span className="font-medium">{actionText(a.action)}</span>
              <small className="text-muted-foreground">@{a.actor} · {timeAgo(a.ts)}</small>
            </li>
          ))}
        </ol>
      </section>
    </div>
  )
}

export type AgentTab = "abilities" | "overview" | "chat" | "connect" | "settings" | "activity"

/** Open with an agent id; close with onClose. */
export function AgentSheet({
  agentId, agents, devices, online, initialTab, allowChat = true, onClose, onChanged,
}: {
  agentId: string
  agents?: Agent[] | null
  devices?: Device[] | null
  online?: boolean
  allowChat?: boolean
  initialTab?: AgentTab
  onClose: () => void
  onChanged: () => void
}) {
  const mobile = useIsMobile()
  const { data: agent, error, reload } = useApi<Agent>(`hub/agents/${agentId}`, { interval: 5000 })
  const [chosen, setTab] = useState<AgentTab | undefined>(initialTab)
  const [draft, setDraft] = useState<string>()
  const changed = () => {
    void reload()
    onChanged()
  }
  // What it can do comes first when its card says; else the overview.
  const tab: AgentTab = chosen ?? ((agent?.abilities?.length ?? 0) > 0 ? "abilities" : "overview")
  const canChat = Boolean(agent && allowChat && (agent.origin !== "external" || agent.connected))
  const tryExample = canChat
    ? (example: string) => {
        setDraft(example)
        setTab("chat")
      }
    : undefined
  const title = agent ? displayName(agent) : error ? "에이전트" : "불러오는 중…"
  const head = (
    <div className="flex items-center gap-3 text-left">
      {agent && <AgentAvatar agent={agent} size="lg" />}
      <div className="grid min-w-0">
        <span className="truncate text-lg font-medium">{title}</span>
        {agent && <span className="truncate text-sm text-muted-foreground">{makerText(agent)}</span>}
      </div>
    </div>
  )
  const body = (
    <div className="grid gap-4 overflow-y-auto px-4 pb-6">
      {error && <Alert variant="destructive"><AlertDescription>{error.message}</AlertDescription></Alert>}
      {agent && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={agent.connected ? "default" : "secondary"}>{agent.removed ? "삭제됨" : agent.connected ? "우리 집에 연결됨" : "미연결"}</Badge>
            {agent.connected && <Status online={online} />}
            {agentNote(agent) && <Badge variant="outline">{agentNote(agent)}</Badge>}
            <span className="flex-1" />
            <StarButton agent={agent} onChanged={changed} />
          </div>
          <Tabs value={tab} onValueChange={(v) => setTab(v as AgentTab)}>
            <TabsList className="w-full">
              {(agent.abilities?.length ?? 0) > 0 && <TabsTrigger value="abilities">기능</TabsTrigger>}
              <TabsTrigger value="overview">개요</TabsTrigger>
              {/* the Hub chats with home and Studio agents, and with external A2A agents once connected */}
              {allowChat && (agent.origin !== "external" || agent.connected) && <TabsTrigger value="chat">대화</TabsTrigger>}
              <TabsTrigger value="connect">연결</TabsTrigger>
              {agent.connected && (agent.settings_schema?.length ?? 0) > 0 && <TabsTrigger value="settings">설정</TabsTrigger>}
              <TabsTrigger value="activity">활동</TabsTrigger>
            </TabsList>
            <TabsContent value="abilities" className="pt-3"><Abilities agent={agent} onTry={tryExample} /></TabsContent>
            <TabsContent value="overview" className="pt-3"><Overview agent={agent} devices={devices} onChanged={changed} /></TabsContent>
            {allowChat && <TabsContent value="chat" className="pt-3"><AgentChat agent={agent} draft={draft} /></TabsContent>}
            <TabsContent value="connect" className="pt-3">
              {agent.removed ? <p className="text-sm text-muted-foreground">삭제된 에이전트예요.</p> : <ConnectPanel agent={agent} devices={devices} agents={agents} onChanged={changed} />}
            </TabsContent>
            <TabsContent value="settings" className="pt-3"><SettingsPanel agent={agent} onChanged={changed} /></TabsContent>
            <TabsContent value="activity" className="pt-3"><Activity agentId={agent.id} agents={agents} devices={devices} /></TabsContent>
          </Tabs>
        </>
      )}
    </div>
  )

  if (mobile) {
    return (
      <Drawer open onOpenChange={(open) => !open && onClose()}>
        <DrawerContent className="max-h-[92svh]">
          <DrawerHeader>
            <DrawerTitle asChild>{head}</DrawerTitle>
            <DrawerDescription className="sr-only">{title} 정보와 연결</DrawerDescription>
          </DrawerHeader>
          {body}
        </DrawerContent>
      </Drawer>
    )
  }
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full gap-0 sm:max-w-lg">
        <SheetHeader className="pr-12">
          <SheetTitle asChild>{head}</SheetTitle>
          <SheetDescription className="sr-only">{title} 정보와 연결</SheetDescription>
        </SheetHeader>
        {body}
      </SheetContent>
    </Sheet>
  )
}
