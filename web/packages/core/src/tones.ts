// Each agent keeps one colour across the apps (its tile in the Hub, its avatar in the chat), so a
// glance tells who is who. The evening's three cloud agents have fixed ones; any other agent gets
// one from the palette by its id. Static class strings, so Tailwind sees them.

export type Tone = { tile: string; icon: string; dot: string }

const FIXED: Record<string, Tone> = {
  root: {
    tile: "bg-primary/[0.06] border-primary/15",
    icon: "bg-primary/10 text-primary",
    dot: "bg-primary",
  },
  workout: {
    tile: "bg-orange-50 border-orange-200/70 dark:bg-orange-400/10 dark:border-orange-400/20",
    icon: "bg-orange-500/15 text-orange-700 dark:text-orange-300",
    dot: "bg-orange-500",
  },
  diet: {
    tile: "bg-emerald-50 border-emerald-200/70 dark:bg-emerald-400/10 dark:border-emerald-400/20",
    icon: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
    dot: "bg-emerald-500",
  },
  health: {
    tile: "bg-rose-50 border-rose-200/70 dark:bg-rose-400/10 dark:border-rose-400/20",
    icon: "bg-rose-500/15 text-rose-700 dark:text-rose-300",
    dot: "bg-rose-500",
  },
}

const PALETTE: Tone[] = [
  {
    tile: "bg-sky-50 border-sky-200/70 dark:bg-sky-400/10 dark:border-sky-400/20",
    icon: "bg-sky-500/15 text-sky-700 dark:text-sky-300",
    dot: "bg-sky-500",
  },
  {
    tile: "bg-violet-50 border-violet-200/70 dark:bg-violet-400/10 dark:border-violet-400/20",
    icon: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
    dot: "bg-violet-500",
  },
  {
    tile: "bg-teal-50 border-teal-200/70 dark:bg-teal-400/10 dark:border-teal-400/20",
    icon: "bg-teal-500/15 text-teal-700 dark:text-teal-300",
    dot: "bg-teal-500",
  },
  {
    tile: "bg-amber-50 border-amber-200/70 dark:bg-amber-400/10 dark:border-amber-400/20",
    icon: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
    dot: "bg-amber-500",
  },
  {
    tile: "bg-lime-50 border-lime-200/70 dark:bg-lime-400/10 dark:border-lime-400/20",
    icon: "bg-lime-500/15 text-lime-700 dark:text-lime-300",
    dot: "bg-lime-600",
  },
  {
    tile: "bg-fuchsia-50 border-fuchsia-200/70 dark:bg-fuchsia-400/10 dark:border-fuchsia-400/20",
    icon: "bg-fuchsia-500/15 text-fuchsia-700 dark:text-fuchsia-300",
    dot: "bg-fuchsia-500",
  },
]

/** The colour of an agent, by its id. */
export function toneOf(id: string): Tone {
  const fixed = FIXED[id]
  if (fixed) return fixed
  let hash = 0
  for (const ch of id) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0
  return PALETTE[hash % PALETTE.length]!
}
