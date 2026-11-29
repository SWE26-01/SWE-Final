"use client"

// The platform's Naver Search key, set once through the screens when the Hub has none yet (Hub
// GET/PUT /search/naver/setup): the person pastes the application's Client ID and Secret, Naver
// checks them, and the Hub seals them and never shows them again. From then on every agent made
// in Studio can search Naver Shopping prices and the web through the Hub.
import { Check, ExternalLink, Loader2, Search } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"

import { api, useApi } from "../api.ts"

export type NaverSetup = { configured: boolean; source: "env" | "hub" | null; set_by: string | null }

/** Whether the Hub can search Naver now (null: skip asking). */
export function useNaverSetup(enabled = true) {
  return useApi<NaverSetup>(enabled ? "hub/search/naver/setup" : null)
}

const STEPS = [
  "네이버 개발자 센터(developers.naver.com)에 로그인하고 Application → 애플리케이션 등록을 눌러요",
  "사용 API에서 '검색'을 고르고, 환경은 WEB 설정에 아무 서비스 주소(예: https://swe-agent-cloud.vercel.app)를 넣어요",
  "등록하면 나오는 Client ID와 Client Secret을 아래에 넣어요",
]

export function NaverSetupForm({ onDone }: { onDone: (next: NaverSetup) => void }) {
  const [clientId, setClientId] = useState("")
  const [secret, setSecret] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const next = await api<NaverSetup>("hub/search/naver/setup", { method: "PUT", body: { client_id: clientId.trim(), client_secret: secret.trim() } })
      setSecret("")
      toast.success("네이버 검색 키를 저장했어요")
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
        <span className="grid size-11 place-items-center rounded-xl bg-primary/10 text-primary"><Search className="size-5" strokeWidth={1.75} /></span>
        <div className="grid gap-1">
          <h3 className="text-lg font-medium">네이버 검색 키를 알려 주세요</h3>
          <p className="text-sm text-muted-foreground">한 번만 넣으면 쇼핑 가격과 웹·뉴스를 찾는 에이전트가 모두 이 키로 검색해요. 하루 2만 5천 번까지 무료예요</p>
        </div>
      </div>
      <ol className="grid gap-2.5 rounded-lg bg-muted p-3 text-sm">
        {STEPS.map((step, i) => (
          <li key={step} className="grid grid-cols-[18px_minmax(0,1fr)] gap-2"><span className="tabular-nums text-muted-foreground">{i + 1}</span>{step}</li>
        ))}
        <li className="pl-[26px]">
          <a href="https://developers.naver.com/apps/#/register" target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline">
            애플리케이션 등록 열기<ExternalLink className="size-3.5" />
          </a>
        </li>
      </ol>
      <div className="grid gap-1.5">
        <Label htmlFor="naver-client-id">Client ID</Label>
        <Input id="naver-client-id" value={clientId} onChange={(e) => setClientId(e.target.value)} autoComplete="off" spellCheck={false} required className="h-11 font-mono text-sm" />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="naver-client-secret">Client Secret</Label>
        <Input id="naver-client-secret" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" required className="h-11" />
        <small className="text-xs text-muted-foreground">네이버에 한 번 확인한 뒤 허브에 암호화해서 저장하고, 다시 보여 주지 않아요</small>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <Button type="submit" className="h-11" disabled={busy || !clientId.trim() || !secret.trim()}>
        {busy ? <Loader2 className="animate-spin" /> : <Check />}저장하고 계속
      </Button>
    </form>
  )
}
