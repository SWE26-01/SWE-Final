// Icons for spaces, device kinds and agents (lucide).
import {
  Baby, BedDouble, BookOpen, Bot, CalendarDays, Clock, CookingPot, Dumbbell, FlaskConical, Gauge, Globe, HeartPulse, House, Lamp, Laptop,
  Lightbulb, Link2, Megaphone, Monitor, MonitorPlay, Moon, Music, PersonStanding, Salad, Smartphone, Snowflake, Sofa, SunDim, MessageSquareText,
  Thermometer, Tv, VolumeX, Workflow, type LucideIcon,
} from "lucide-react"

import type { Agent } from "./types.ts"

export const SPACE_ICONS: Record<string, LucideIcon> = {
  living_room: Sofa,
  bedroom: BedDouble,
  // spaces before 2026-11-29
  my_room: Laptop,
  protected_room: Baby,
  kitchen: CookingPot,
}

export const KIND_ICONS: Record<string, LucideIcon> = {
  light: Lamp,
  light_scene: SunDim,
  tv: Tv,
  tv_content: MonitorPlay,
  playback_speed: Gauge,
  music: Music,
  announcement: Megaphone,
  ac: Snowflake,
  ac_temperature: Thermometer,
  sleep_mode: Moon,
  // kinds before 2026-11-29
  light_mode: Lightbulb,
  tv_muted: VolumeX,
  occupancy: PersonStanding,
}

export const kindIcon = (kind?: string | null): LucideIcon => (kind && KIND_ICONS[kind]) || Bot

/** Agents we know by id (the home's, the evening's, the catalog's open-source ones), and the person ("user" in Collector events). */
export const AGENT_ICONS: Record<string, LucideIcon> = {
  root: House,
  workout: Dumbbell,
  diet: Salad,
  health: HeartPulse,
  "google-calendar": CalendarDays,
  "google-calendar-agent": CalendarDays,
  browser: Globe,
  "browser-agent": Globe,
  n8n: Workflow,
  "n8n-agent": Workflow,
  documentation: BookOpen,
  "documentation-agent": BookOpen,
  mock: FlaskConical,
  "mock-agent": FlaskConical,
  user: Smartphone,
}

/** An agent's icon from its id alone (a message's sender). */
export const agentIconOf = (id?: string | null): LucideIcon => (id && AGENT_ICONS[id]) || Bot

/** An agent's icon, from what it is. */
export function agentIcon(a: Pick<Agent, "id" | "origin" | "role" | "space" | "permissions" | "provided_fields">): LucideIcon {
  const known = AGENT_ICONS[a.id]
  if (known) return known
  if (a.origin === "studio" && a.permissions?.some((p) => p.startsWith("request:"))) return Clock
  if (a.origin === "studio" && a.role === "external") return MessageSquareText
  if (a.provided_fields?.includes("presence")) return Smartphone
  if (a.provided_fields?.includes("pc_state")) return Monitor
  if (a.origin === "external") return Link2
  return (a.space && SPACE_ICONS[a.space]) || Bot
}
