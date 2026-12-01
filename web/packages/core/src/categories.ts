// The catalog's groups (the smart home app's agents screen lists its tiles under these headings).
// The platform's and the catalog's known agents have theirs here; any other agent goes under the
// first whose words its name, description or card skills use, else 기타.
import { CalendarDays, HeartPulse, House, type LucideIcon, Salad, Shapes, ShoppingCart, Wrench } from "lucide-react"

import type { Agent } from "./types.ts"

export type Category = { id: string; label: string; icon: LucideIcon; tone: string; words: string[] }

export const CATEGORIES: Category[] = [
  { id: "health", label: "건강·운동", icon: HeartPulse, tone: "bg-rose-500/10 text-rose-600 dark:text-rose-400", words: ["운동", "건강", "수면", "심박", "workout", "fitness", "health", "sleep"] },
  { id: "food", label: "식단", icon: Salad, tone: "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400", words: ["식단", "칼로리", "식사", "메뉴", "diet", "meal", "recipe"] },
  { id: "schedule", label: "일정·메일", icon: CalendarDays, tone: "bg-sky-500/10 text-sky-600 dark:text-sky-400", words: ["캘린더", "일정", "메일", "calendar", "gmail", "meeting", "schedule"] },
  { id: "home", label: "집·자동화", icon: House, tone: "bg-amber-500/10 text-amber-600 dark:text-amber-400", words: ["조명", "에어컨", "루틴", "소등", "automation"] },
  { id: "shopping", label: "검색·쇼핑", icon: ShoppingCart, tone: "bg-violet-500/10 text-violet-600 dark:text-violet-400", words: ["최저가", "쇼핑", "가격", "검색", "shopping", "price", "search"] },
  { id: "tools", label: "개발·도구", icon: Wrench, tone: "bg-slate-500/10 text-slate-600 dark:text-slate-300", words: ["workflow", "n8n", "documentation", "mock", "개발", "developer"] },
]
export const OTHER: Category = { id: "other", label: "기타", icon: Shapes, tone: "bg-muted text-muted-foreground", words: [] }

const KNOWN: Record<string, string> = {
  workout: "health",
  health: "health",
  diet: "food",
  "google-calendar-agent": "schedule",
  "n8n-agent": "tools",
  "documentation-agent": "tools",
  "mock-agent": "tools",
}

export function categoryOf(agent: Agent): Category {
  const known = CATEGORIES.find((c) => c.id === KNOWN[agent.id])
  if (known) return known
  // Studio's routines ask LG Home Agent for devices: the home's own group.
  if (agent.permissions.some((p) => p.startsWith("request:"))) return CATEGORIES.find((c) => c.id === "home")!
  const text = [agent.name, agent.description, ...(agent.abilities ?? []).map((s) => s.name)].join(" ").toLowerCase()
  return CATEGORIES.find((c) => c.words.some((w) => text.includes(w))) ?? OTHER
}

/** Most starred first, then most installed, then by name. */
export const byPopularity = (a: Agent, b: Agent) => b.stars - a.stars || b.installs - a.installs || a.name.localeCompare(b.name)
