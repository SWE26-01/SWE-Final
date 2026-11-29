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
        <Button asChild size="icon" className="fixed right-5 bottom-6 z-30 size-12 rounded-xl shadow-[0_8px_24px_rgba(0,0,0,0.12)] transition-transform active:scale-[0.97] sm:right-8 sm:bottom-8">
          <Link href="/studio" aria-label="새 에이전트 만들기">
            <Plus className="size-5" />
          </Link>
        </Button>
      </TooltipTrigger>
      <TooltipContent side="left">새 에이전트 만들기</TooltipContent>
    </Tooltip>
  )
}
