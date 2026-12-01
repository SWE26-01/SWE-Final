"use client"

// The main screens' way to a new agent: a plain card with a plus (Agent Cloud: into Agent Studio; the
// smart home app: the three ways to add one).
import { Plus } from "lucide-react"

import { cn } from "@workspace/ui/lib/utils"

import { motion, rise } from "./motion.tsx"

export function MakeAgentCard({ onOpen, title = "새 에이전트 만들기", line = "말로 설명하면 Agent Studio가 만들어 줘요", className }: {
  onOpen: () => void
  title?: string
  line?: string
  className?: string
}) {
  return (
    <motion.button
      type="button"
      onClick={onOpen}
      {...rise(1)}
      whileTap={{ scale: 0.98 }}
      className={cn("group grid w-full justify-items-center gap-3 rounded-2xl border bg-card px-4 py-6 text-center transition-colors hover:border-primary/40", className)}
    >
      <span className="grid size-12 place-items-center rounded-full bg-primary text-primary-foreground transition-transform group-hover:scale-105">
        <Plus className="size-6" strokeWidth={2} />
      </span>
      <span className="grid gap-0.5">
        <span className="text-[15px] font-medium">{title}</span>
        <span className="text-xs text-muted-foreground">{line}</span>
      </span>
    </motion.button>
  )
}
