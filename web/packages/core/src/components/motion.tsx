"use client"

// The screens' few motions, shared so they feel the same everywhere: things appear with a short fade and a
// few pixels of rise, lists come in one after another, sections open and close by height. Short (about 0.2 s)
// and small on purpose. `Motion` honours the device's "reduce motion" setting (then nothing moves).
import { AnimatePresence, MotionConfig, motion } from "motion/react"
import type { ReactNode } from "react"

export { AnimatePresence, motion }

export const EASE = [0.22, 1, 0.36, 1] as const // a soft ease-out

/** Fade in and rise a few pixels; `i` staggers a list (capped, so long lists do not wait). */
export function rise(i = 0, y = 6) {
  return {
    initial: { opacity: 0, y },
    animate: { opacity: 1, y: 0 },
    transition: { duration: 0.24, ease: EASE, delay: Math.min(i, 8) * 0.04 },
  } as const
}

/** Open and close by height (wrap in AnimatePresence; the child needs `overflow-hidden`). */
export const unfold = {
  initial: { height: 0, opacity: 0 },
  animate: { height: "auto", opacity: 1 },
  exit: { height: 0, opacity: 0 },
  transition: { duration: 0.22, ease: EASE },
} as const

/** A line that changes in place (who is talking now): the old one fades up and out, the new one in. */
export const swap = {
  initial: { opacity: 0, y: 4 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0, y: -4 },
  transition: { duration: 0.18, ease: EASE },
} as const

/** Wraps an app: every motion below follows the device's reduce-motion setting. */
export function Motion({ children }: { children: ReactNode }) {
  return <MotionConfig reducedMotion="user">{children}</MotionConfig>
}
