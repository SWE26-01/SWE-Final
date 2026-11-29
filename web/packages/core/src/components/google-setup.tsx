"use client"

// The platform's Google login, set once through the screens when the Hub has none yet (Hub
// GET/PUT /oauth/google/setup): the person pastes the OAuth client's ID and secret, the Hub seals
// them and never shows them again. From then on "Google 계정 연결" works for every agent that
// reads Gmail or Google Calendar.
import { Check, Copy, KeyRound, Loader2 } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"

import { api, useApi } from "../api.ts"

export type GoogleSetup = {
  configured: boolean
  source: "env" | "hub" | null
  redirect_uri: string
  /** every address to register (one per site the screens run on) */
  redirect_uris?: string[]
  scopes: string[]
  set_by: string | null
}

/** Whether the Hub can do a Google login now (null: skip asking). */
export function useGoogleSetup(enabled = true) {
  return useApi<GoogleSetup>(enabled ? "hub/oauth/google/setup" : null)
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success("복사했어요")
  } catch {
    toast.error("복사하지 못했어요. 주소를 길게 눌러 복사하세요")
  }
}

export function GoogleSetupForm({ setup, onDone }: { setup: GoogleSetup; onDone: (next: GoogleSetup) => void }) {
  const [clientId, setClientId] = useState("")
  const [secret, setSecret] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const next = await api<GoogleSetup>("hub/oauth/google/setup", { method: "PUT", body: { client_id: clientId.trim(), client_secret: secret.trim() } })
      setSecret("")
      toast.success("Google 연결 정보를 저장했어요")
      onDone(next)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); void save() }}>
      <div className="grid gap-3">
        <span className="grid size-11 place-items-center rounded-xl bg-primary/10 text-primary"><KeyRound className="size-5" strokeWidth={1.75} /></span>
        <div className="grid gap-1">
          <h3 className="text-lg font-medium">Google 연결 정보를 알려 주세요</h3>
          <p className="text-sm text-muted-foreground">한 번만 넣으면 Gmail과 Google 캘린더를 쓰는 에이전트가 모두 이 정보로 로그인해요</p>
        </div>
      </div>
      <ol className="grid gap-2.5 rounded-lg bg-muted p-3 text-sm">
        <li className="grid grid-cols-[18px_minmax(0,1fr)] gap-2"><span className="tabular-nums text-muted-foreground">1</span>Google Cloud 콘솔 → API 및 서비스 → 사용자 인증 정보에서 OAuth 클라이언트 ID(웹 애플리케이션)를 만들어요</li>
        <li className="grid grid-cols-[18px_minmax(0,1fr)] gap-2">
          <span className="tabular-nums text-muted-foreground">2</span>
          <span className="grid min-w-0 gap-1.5">
            승인된 리디렉션 URI에 {(setup.redirect_uris?.length ?? 0) > 1 ? "이 주소들을 모두" : "이 주소를"} 넣어요
            {(setup.redirect_uris?.length ? setup.redirect_uris : [setup.redirect_uri]).map((uri) => (
              <span key={uri} className="flex min-w-0 items-center gap-2 rounded-md border bg-card px-2 py-1.5">
                <code className="min-w-0 flex-1 truncate font-mono text-xs select-all">{uri}</code>
                <Button type="button" variant="ghost" size="icon" className="size-7" onClick={() => void copy(uri)} aria-label="리디렉션 주소 복사"><Copy className="size-3.5" /></Button>
              </span>
            ))}
          </span>
        </li>
        <li className="grid grid-cols-[18px_minmax(0,1fr)] gap-2"><span className="tabular-nums text-muted-foreground">3</span>라이브러리에서 Gmail API와 Google Calendar API를 사용으로 바꿔요</li>
        <li className="grid grid-cols-[18px_minmax(0,1fr)] gap-2"><span className="tabular-nums text-muted-foreground">4</span>OAuth 동의 화면의 테스트 사용자에 로그인할 Google 계정을 넣어요</li>
      </ol>
      <div className="grid gap-1.5">
        <Label htmlFor="google-client-id">클라이언트 ID</Label>
        <Input id="google-client-id" value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder="1234567890-abc.apps.googleusercontent.com" autoComplete="off" spellCheck={false} required className="h-11 font-mono text-sm" />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="google-client-secret">클라이언트 보안 비밀번호</Label>
        <Input id="google-client-secret" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" required className="h-11" />
        <small className="text-xs text-muted-foreground">허브에 암호화해서 저장하고 다시 보여 주지 않아요</small>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <Button type="submit" className="h-11" disabled={busy || !clientId.trim() || !secret.trim()}>
        {busy ? <Loader2 className="animate-spin" /> : <Check />}저장하고 계속
      </Button>
    </form>
  )
}
