"use client"

// Agent Studio in Agent Cloud: the same conversation as in the smart home app (@workspace/core
// studio-chat). /studio?draft=<id> opens a draft again; /studio?prompt=... fills the box.
import { useSearchParams } from "next/navigation"
import { Suspense } from "react"

import { StudioChat } from "@workspace/core/components/studio-chat"

import { useData } from "@/components/data"

function StudioPage() {
  const params = useSearchParams()
  const { devices, openAgent, reload } = useData()
  return (
    <StudioChat
      className="mx-auto h-[calc(100svh-8rem)] min-h-[32rem] w-full max-w-3xl rounded-2xl border bg-background"
      devices={devices}
      initialPrompt={params.get("prompt") ?? ""}
      initialDraftId={params.get("draft")}
      onAdd={(id) => {
        reload()
        openAgent(id, "connect")
      }}
    />
  )
}

export default function Studio() {
  return (
    <Suspense>
      <StudioPage />
    </Suspense>
  )
}
