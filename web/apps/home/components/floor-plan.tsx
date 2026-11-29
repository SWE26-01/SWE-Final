"use client"

// The home as a floor plan: the bedroom and the living room (the rooms with devices) and the rest of
// the flat around them. A room is warm when its light is on and dark blue while the bedroom sleeps;
// each device is a chip on its room that opens the device.
import { Lamp, Megaphone, Moon, Music, Snowflake, Tv, type LucideIcon } from "lucide-react"

import { stateOf } from "@workspace/core/labels"
import type { Device } from "@workspace/core/types"
import { cn } from "@workspace/ui/lib/utils"

export type PlanDevice = { entity: string; kind: string | null; state?: string; attributes?: Device["attributes"] }
type Room = Record<string, PlanDevice>

const W = 360
const H = 280

const byKind = (devices: PlanDevice[]): Room => Object.fromEntries(devices.filter((d) => d.kind).map((d) => [d.kind!, d]))
const text = (d?: PlanDevice) => (d ? stateOf(d.kind, d.state, d.attributes) : null)

type Chip = { at: [number, number]; icon: LucideIcon; label: string; on: boolean; entity: string }

function bedroomChips(r: Room): Chip[] {
  const chips: Chip[] = []
  if (r.light) chips.push({ at: [18, 34], icon: Lamp, label: r.light.state === "on" ? "조명 켜짐" : "조명 꺼짐", on: r.light.state === "on", entity: r.light.entity })
  if (r.ac) {
    const on = r.ac.state === "on"
    chips.push({ at: [18, 72], icon: Snowflake, label: on ? `에어컨 ${text(r.ac_temperature)?.text ?? "켜짐"}` : "에어컨 꺼짐", on, entity: on && r.ac_temperature ? r.ac_temperature.entity : r.ac.entity })
  }
  if (r.sleep_mode) chips.push({ at: [18, 110], icon: Moon, label: r.sleep_mode.state === "on" ? "수면 모드" : "수면 모드 꺼짐", on: r.sleep_mode.state === "on", entity: r.sleep_mode.entity })
  return chips
}

function livingChips(r: Room): Chip[] {
  const chips: Chip[] = []
  if (r.light) {
    const on = r.light.state === "on"
    chips.push({ at: [172, 144], icon: Lamp, label: on ? `조명 ${text(r.light_scene)?.text ?? "켜짐"}` : "조명 꺼짐", on, entity: on && r.light_scene ? r.light_scene.entity : r.light.entity })
  }
  if (r.tv) {
    const on = r.tv.state === "on"
    const content = text(r.tv_content)
    const speed = text(r.playback_speed)
    chips.push({ at: [172, 182], icon: Tv, label: on ? `TV ${content?.on ? content.text : "켜짐"}${speed?.on ? ` · ${speed.text}` : ""}` : "TV 꺼짐", on, entity: on && r.tv_content ? r.tv_content.entity : r.tv.entity })
  }
  if (r.music) {
    const m = text(r.music)!
    chips.push({ at: [172, 220], icon: Music, label: m.on ? `음악 ${m.text}` : "음악 꺼짐", on: m.on, entity: r.music.entity })
  }
  const a = text(r.announcement)
  if (r.announcement && a?.on) chips.push({ at: [172, 254], icon: Megaphone, label: a.text, on: true, entity: r.announcement.entity })
  return chips
}

/** Room fill: warm with the light on (brighter for a bright scene), night blue while sleeping. */
function roomFill(r: Room, sleeping = false) {
  if (sleeping) return "fill-indigo-100 dark:fill-indigo-400/15"
  if (r.light?.state !== "on") return "fill-card"
  const scene = r.light_scene?.state
  if (scene === "bright") return "fill-amber-100 dark:fill-amber-300/20"
  if (scene === "soft" || scene === "indirect") return "fill-orange-50 dark:fill-orange-300/10"
  return "fill-amber-50 dark:fill-amber-300/15"
}

export function FloorPlan({ spaces, onDevice }: { spaces: { id: string; devices: PlanDevice[] }[]; onDevice: (entity: string) => void }) {
  const bedroom = byKind(spaces.find((s) => s.id === "bedroom")?.devices ?? [])
  const living = byKind(spaces.find((s) => s.id === "living_room")?.devices ?? [])
  const sleeping = bedroom.sleep_mode?.state === "on"
  const chips = [...bedroomChips(bedroom), ...livingChips(living)]
  return (
    <figure className="relative w-full overflow-hidden rounded-xl border bg-muted/40" style={{ aspectRatio: `${W} / ${H}` }}>
      <svg viewBox={`0 0 ${W} ${H}`} className="absolute inset-0 size-full" role="img" aria-label="우리 집 구조도: 침실과 거실의 기기 상태">
        {/* rooms without devices */}
        <g className="fill-muted">
          <rect x="158" y="8" width="78" height="86" />
          <rect x="236" y="8" width="116" height="110" />
          <rect x="8" y="158" width="80" height="114" />
          <rect x="158" y="94" width="78" height="24" />
        </g>
        {/* the two rooms with devices */}
        <rect x="8" y="8" width="150" height="150" className={cn("transition-colors duration-500", roomFill(bedroom, sleeping))} />
        <path d="M158 118H352V272H88V158H158Z" className={cn("transition-colors duration-500", roomFill(living))} />

        {/* furniture, quiet lines */}
        <g className="fill-none stroke-foreground/20" strokeWidth="1.5">
          <rect x="88" y="22" width="58" height="78" rx="6" />
          <rect x="94" y="28" width="20" height="14" rx="3" />
          <rect x="120" y="28" width="20" height="14" rx="3" />
          <rect x="246" y="20" width="96" height="22" rx="4" />
          <rect x="176" y="22" width="44" height="28" rx="12" />
          <rect x="330" y="150" width="10" height="70" rx="2" />
          <rect x="262" y="236" width="70" height="24" rx="8" />
          <rect x="278" y="176" width="34" height="34" rx="6" />
        </g>

        {/* walls */}
        <g className="fill-none stroke-foreground/70" strokeLinecap="square">
          <rect x="8" y="8" width="344" height="264" strokeWidth="3" />
          <path d="M158 8V60M158 84V118M8 158H40M64 158H158M158 118H196M220 118H236V94M236 8V40M236 66V118M88 158V272M158 94H236M236 118H352" strokeWidth="2" />
        </g>

        {/* room names */}
        <g className="fill-muted-foreground text-[11px]">
          <text x="150" y="150" textAnchor="end">침실</text>
          <text x="197" y="82" textAnchor="middle">욕실</text>
          <text x="294" y="110" textAnchor="middle">주방</text>
          <text x="48" y="264" textAnchor="middle">현관</text>
          <text x="344" y="264" textAnchor="end">거실</text>
        </g>
      </svg>

      {chips.map((c) => {
        const Icon = c.icon
        return (
          <button
            key={c.entity}
            type="button"
            onClick={() => onDevice(c.entity)}
            style={{ left: `${(c.at[0] / W) * 100}%`, top: `${(c.at[1] / H) * 100}%` }}
            className={cn(
              "absolute flex h-7 max-w-[44%] -translate-y-1/2 items-center gap-1.5 rounded-md border px-2 text-xs whitespace-nowrap shadow-[0_1px_2px_rgba(0,0,0,0.06)] transition-colors",
              c.on ? "border-primary/25 bg-card text-foreground hover:bg-accent" : "border-transparent bg-card/70 text-muted-foreground hover:bg-card",
            )}
          >
            <Icon className={cn("size-3.5 shrink-0", c.on ? "text-primary" : "")} strokeWidth={1.75} />
            <span className="truncate">{c.label}</span>
          </button>
        )
      })}
    </figure>
  )
}
