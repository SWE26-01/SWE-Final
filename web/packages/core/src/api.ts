"use client"

// The screens' calls, all through their server-side proxy (app/api/[service]/[...path]).
import { useCallback, useEffect, useRef, useState } from "react"

import { reasonText } from "./labels.ts"

/**
 * This app's base path ("" for Agent Cloud, "/home" for the smart home app, "/showcase"): next.config
 * passes its `basePath` as NEXT_PUBLIC_BASE_PATH. Links and the router add it themselves; fetch() and
 * window.location do not, so every call here does.
 */
export const BASE_PATH = process.env.NEXT_PUBLIC_BASE_PATH ?? ""

export class ApiError extends Error {
  status: number
  reasonCode?: string
  detail: any
  constructor(status: number, detail: any) {
    const d = typeof detail === "object" && detail !== null && !Array.isArray(detail) ? detail : { message: detail }
    super(reasonText(d))
    this.status = status
    this.reasonCode = d.reason_code
    this.detail = d
  }
}

/** Send the person to the login page, back here afterwards. */
export function toLogin() {
  if (typeof window === "undefined" || window.location.pathname === `${BASE_PATH}/login`) return
  const next = window.location.pathname + window.location.search
  window.location.replace(`${BASE_PATH}/login?next=${encodeURIComponent(next)}`)
}

export async function logout() {
  await fetch(`${BASE_PATH}/api/auth/logout`, { method: "POST" }).catch(() => null)
  window.location.replace(`${BASE_PATH}/login`)
}

type Call = {
  method?: string
  body?: unknown
  /** false: a 401 only throws (the showcase stays as it is), instead of sending the person to log in */
  redirect?: boolean
}

export async function api<T = any>(path: string, { method = "GET", body, redirect = true }: Call = {}): Promise<T> {
  const res = await fetch(`${BASE_PATH}/api/${path}`, {
    method,
    headers: body ? { "content-type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  })
  const text = await res.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { detail: text }
  }
  if (!res.ok) {
    const detail = data?.detail ?? data
    if (res.status === 401 && detail?.reason_code === "LOGIN_REQUIRED" && redirect) toLogin()
    // FastAPI validation errors: [{loc, msg}, ...]
    throw new ApiError(res.status, Array.isArray(detail) ? detail.map((d: any) => d.msg).join("; ") : detail)
  }
  return data as T
}

/** GET `path` (null: skip), optionally every `interval` ms. */
export function useApi<T = any>(path: string | null, { interval, redirect = true }: { interval?: number; redirect?: boolean } = {}) {
  const [state, setState] = useState<{ data: T | null; error: ApiError | null; loading: boolean }>({ data: null, error: null, loading: Boolean(path) })
  const current = useRef(path)
  current.current = path

  const reload = useCallback(async () => {
    if (!path) return
    try {
      const data = await api<T>(path, { redirect })
      if (current.current === path) setState({ data, error: null, loading: false })
    } catch (error) {
      if (current.current === path) setState((s) => ({ data: s.data, error: error as ApiError, loading: false }))
    }
  }, [path, redirect])

  useEffect(() => {
    if (!path) {
      setState({ data: null, error: null, loading: false })
      return undefined
    }
    setState((s) => ({ ...s, loading: true }))
    void reload()
    if (!interval) return undefined
    const timer = window.setInterval(reload, interval)
    return () => window.clearInterval(timer)
  }, [path, interval, reload])

  return { ...state, reload }
}
