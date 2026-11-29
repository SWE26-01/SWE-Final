"use client"

// Log in or sign up (a demo: no terms or e-mail check). The Hub makes the session; the screen's
// server keeps it in an httpOnly cookie (app/api/auth/[action]). Both apps share the cookie.
import { Network } from "lucide-react"
import { useEffect, useState } from "react"

import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@workspace/ui/components/card"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"
import { Tabs, TabsList, TabsTrigger } from "@workspace/ui/components/tabs"

import { BASE_PATH } from "../api.ts"
import { reasonText } from "../labels.ts"

/** Where to go after logging in: a path on this host (it carries the app's base path), else this app's start page. */
function safeNext() {
  const home = BASE_PATH || "/"
  const next = new URLSearchParams(window.location.search).get("next") || home
  return next.startsWith("/") && !next.startsWith("//") ? next : home
}

const KAKAO_ERRORS: Record<string, string> = {
  denied: "카카오 로그인을 취소했어요",
  off: "카카오 로그인이 아직 설정되지 않았어요",
  code: "가입 코드가 필요해요. 아이디로 가입해 주세요",
  failed: "카카오 로그인을 하지 못했어요. 다시 시도해 주세요",
}

/** Kakao's speech bubble, in the black its login button uses. */
function KakaoMark() {
  return (
    <svg viewBox="0 0 24 24" className="size-[18px]" aria-hidden="true">
      <path fill="currentColor" d="M12 3.5c-5.25 0-9.5 3.33-9.5 7.44 0 2.66 1.78 5 4.46 6.31l-.91 3.33c-.08.3.26.54.52.37l3.97-2.63c.48.05.97.08 1.46.08 5.25 0 9.5-3.33 9.5-7.46S17.25 3.5 12 3.5Z" />
    </svg>
  )
}

export function LoginForm({ product = "Agent Cloud" }: { product?: string }) {
  const [mode, setMode] = useState<"login" | "signup">("login")
  const [form, setForm] = useState({ username: "", name: "", password: "", confirm: "" })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const signup = mode === "signup"
  const mismatch = signup && form.confirm !== "" && form.password !== form.confirm

  useEffect(() => {
    fetch(`${BASE_PATH}/api/auth/me`, { cache: "no-store" }).then((r) => r.ok && window.location.replace(safeNext())).catch(() => null)
    const kakao = new URLSearchParams(window.location.search).get("kakao")
    if (kakao) setError(KAKAO_ERRORS[kakao] ?? KAKAO_ERRORS.failed!)
  }, [])

  // 카카오로 시작하기: the screen's server asks the Hub for Kakao's sign-in page; a new account is made the first time.
  const kakao = () => {
    const query = new URLSearchParams({ next: safeNext() })
    window.location.assign(`${BASE_PATH}/api/auth/kakao/start?${query}`)
  }

  const set = (key: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [key]: key === "username" ? e.target.value.toLowerCase() : e.target.value }))

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (mismatch) return
    setBusy(true)
    setError(null)
    const body = signup
      ? { username: form.username.trim(), name: form.name.trim(), password: form.password }
      : { username: form.username.trim(), password: form.password }
    try {
      const res = await fetch(`${BASE_PATH}/api/auth/${mode}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })
      if (res.ok) return window.location.replace(safeNext())
      const data = await res.json().catch(() => ({}))
      setError(Array.isArray(data.detail) ? "아이디는 영문 소문자·숫자·_ 3~20자, 비밀번호는 6자 이상이에요" : reasonText(data.detail))
    } catch {
      setError(reasonText({ reason_code: "SERVICE_DOWN" }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="grid min-h-svh place-items-center bg-background p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <span className="mb-2 grid size-10 place-items-center rounded-[10px] bg-primary/10 text-primary"><Network className="size-[18px]" strokeWidth={1.5} /></span>
          <CardTitle className="text-2xl font-medium">{signup ? `${product} 가입` : `${product} 로그인`}</CardTitle>
          <CardDescription>
            {signup ? "계정을 만들면 에이전트를 만들고, 공유하고, 다른 사람의 에이전트를 설치할 수 있어요." : "에이전트를 찾고, 만들고, 우리 집에 연결해요."}
          </CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          <Tabs value={mode} onValueChange={(v) => { setMode(v as "login" | "signup"); setError(null) }}>
            <TabsList className="w-full">
              <TabsTrigger value="login">로그인</TabsTrigger>
              <TabsTrigger value="signup">회원가입</TabsTrigger>
            </TabsList>
          </Tabs>
          <form onSubmit={submit} className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="username">아이디</Label>
              <Input className="h-12 px-3.5 md:text-base" id="username" value={form.username} onChange={set("username")} autoComplete="username" placeholder="영문 소문자·숫자·_ 3~20자" pattern={signup ? "[a-z0-9_]{3,20}" : undefined} required autoFocus />
            </div>
            {signup && (
              <div className="grid gap-1.5">
                <Label htmlFor="name">이름</Label>
                <Input className="h-12 px-3.5 md:text-base" id="name" value={form.name} onChange={set("name")} autoComplete="name" placeholder="카탈로그에 보일 이름" maxLength={40} required />
              </div>
            )}
            <div className="grid gap-1.5">
              <Label htmlFor="password">비밀번호</Label>
              <Input className="h-12 px-3.5 md:text-base" id="password" type="password" value={form.password} onChange={set("password")} autoComplete={signup ? "new-password" : "current-password"} minLength={signup ? 6 : undefined} placeholder={signup ? "6자 이상" : ""} required />
            </div>
            {signup && (
              <div className="grid gap-1.5">
                <Label htmlFor="confirm">비밀번호 확인</Label>
                <Input className="h-12 px-3.5 md:text-base" id="confirm" type="password" value={form.confirm} onChange={set("confirm")} autoComplete="new-password" required aria-invalid={mismatch} />
                {mismatch && <small className="text-xs font-medium text-destructive">비밀번호가 서로 달라요</small>}
              </div>
            )}
            {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
            <Button type="submit" size="lg" className="mt-1 h-10" disabled={busy || mismatch}>{busy ? "잠시만요…" : signup ? "가입하고 시작하기" : "로그인"}</Button>
          </form>
          <div className="flex items-center gap-3 text-xs text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">또는</div>
          <button type="button" onClick={kakao} className="flex h-11 w-full items-center justify-center gap-2 rounded-[10px] bg-[#FEE500] text-[15px] font-medium text-black/85 transition-colors hover:bg-[#F5DC00]">
            <KakaoMark />
            {signup ? "카카오로 가입하기" : "카카오로 로그인"}
          </button>
        </CardContent>
      </Card>
    </main>
  )
}
