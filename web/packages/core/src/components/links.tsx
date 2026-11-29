"use client"

// The other apps' addresses, read by the root layout on the server at request time (appLinks).
import { createContext, useContext, type ReactNode } from "react"

import { SAME_HOST, type AppLinks } from "../links.ts"

const LinksContext = createContext<AppLinks>(SAME_HOST)

export function LinksProvider({ links, children }: { links: AppLinks; children: ReactNode }) {
  return <LinksContext.Provider value={links}>{children}</LinksContext.Provider>
}

export const useLinks = () => useContext(LinksContext)
