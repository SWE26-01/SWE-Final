"use client"

// The mark of both apps: a home that talks. A house-shaped speech bubble whose three dots are the
// agents talking with the home. Each app's icons (app/icon.svg, app/favicon.ico, app/apple-icon.png)
// are this same drawing; change them together.
import { useId } from "react"

import { cn } from "@workspace/ui/lib/utils"

const HOUSE = "M16.5 29 L32 15.5 L47.5 29 V45.5 H27 L16.5 52.5 Z"
const DOTS = [24.6, 32, 39.4]

/** The mark on its blue tile (headers, the login card, the main pages). */
export function LogoMark({ className, label }: { className?: string; label?: string }) {
  const id = `logo${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`
  return (
    <svg
      viewBox="0 0 64 64"
      className={cn("size-8 shrink-0", className)}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#5a95f7" />
          <stop offset="1" stopColor="#1f50d2" />
        </linearGradient>
      </defs>
      <rect width="64" height="64" rx="16" fill={`url(#${id})`} />
      <g transform="translate(0.8 -1)">
        <path d={HOUSE} fill="#fff" stroke="#fff" strokeWidth="5" strokeLinejoin="round" />
        {DOTS.map((x) => <circle key={x} cx={x} cy="37.6" r="3" fill="#2557d8" />)}
      </g>
    </svg>
  )
}

/** Just the drawing's outline, in the current colour (decoration). */
export function LogoGlyph({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      <path d={HOUSE} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinejoin="round" />
      {DOTS.map((x) => <circle key={x} cx={x} cy="37.6" r="2.4" fill="currentColor" />)}
    </svg>
  )
}
