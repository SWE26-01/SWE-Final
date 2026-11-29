"use client"

// Studio and the Hub are one platform: from the Hub's pages, one tap to make a new agent.
import { Plus } from "lucide-react"
import Link from "next/link"

import { Button } from "@workspace/ui/components/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@workspace/ui/components/tooltip"

export function NewAgentButton() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button asChild size="icon" className="fixed right-5 bottom-6 z-30 size-14 rounded-full shadow-xl shadow-primary/30 transition hover:scale-105 sm:right-8 sm:bottom-8">
          <Link href="/studio" aria-label="새 에이전트 만들기">
            <Plus className="size-7" />
          </Link>
        </Button>
      </TooltipTrigger>
      <TooltipContent side="left">새 에이전트 만들기</TooltipContent>
    </Tooltip>
  )
}
