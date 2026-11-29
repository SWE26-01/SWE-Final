"use client"

// Small pieces both apps use: an agent's avatar, its Online state, the star button.
import { Star } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@workspace/ui/components/button"
import { cn } from "@workspace/ui/lib/utils"

import { api } from "../api.ts"
import { agentIcon } from "../icons.tsx"
import { countText, displayName } from "../labels.ts"
import type { Agent } from "../types.ts"

export function AgentAvatar({ agent, size = "md", className }: { agent: Agent; size?: "sm" | "md" | "lg"; className?: string }) {
  const Icon = agentIcon(agent)
  const box = { sm: "size-8 rounded-lg", md: "size-10 rounded-[10px]", lg: "size-12 rounded-xl" }[size]
  // Quiet tiles: the home's own agent carries the accent, everyone else sits on the raised neutral.
  const tone = agent.origin === "platform" ? "bg-primary/10 text-primary" : "bg-muted text-foreground/80"
  return (
    <span className={cn("grid shrink-0 place-items-center", box, tone, className)} aria-hidden="true">
      <Icon className={cn(size === "lg" ? "size-5" : size === "sm" ? "size-4" : "size-[18px]")} strokeWidth={1.5} />
    </span>
  )
}

export function Status({ online }: { online?: boolean }) {
  if (online === undefined) return null
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <i className={cn("size-1.5 rounded-full", online ? "bg-emerald-500" : "bg-muted-foreground/40")} />
      {online ? "동작 중" : "꺼짐"}
    </span>
  )
}

export function StarButton({ agent, onChanged, className }: { agent: Agent; onChanged?: (a: Agent) => void; className?: string }) {
  const [busy, setBusy] = useState(false)
  const flip = async (e: React.MouseEvent) => {
    e.stopPropagation()
    setBusy(true)
    try {
      onChanged?.(await api<Agent>(`hub/agents/${agent.id}/star`, { method: "POST", body: { starred: !agent.starred } }))
      if (!agent.starred) toast.success(`${displayName(agent)}에 별을 줬어요`)
    } catch (err) {
      toast.error((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Button
      variant={agent.starred ? "secondary" : "outline"}
      size="sm"
      className={cn(agent.starred && "text-primary", className)}
      onClick={flip}
      disabled={busy}
      aria-pressed={agent.starred}
      aria-label={agent.starred ? "별 취소" : "별 주기"}
    >
      <Star className={cn(agent.starred && "fill-current")} />
      {countText(agent.stars)}
    </Button>
  )
}
