"use client"

// The conversation of this run, as the phone shows it (the Hub inbox, filtered by run).
import { Smartphone } from "lucide-react"

import { Inbox } from "@workspace/core/components/inbox"
import { useLinks } from "@workspace/core/components/links"
import { appUrl } from "@workspace/core/links"
import type { Agent } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Card, CardContent, CardHeader, CardTitle } from "@workspace/ui/components/card"

export function Transcript({ run, agents }: { run: string | null; agents?: Agent[] | null }) {
  const links = useLinks()
  return (
    <Card className="gap-3">
      <CardHeader className="flex flex-row items-center justify-between gap-2">
        <CardTitle className="text-sm text-muted-foreground">폰 대화</CardTitle>
        <Button variant="ghost" size="sm" asChild>
          <a href={appUrl(links.home, "?screen=chat")} target="_blank" rel="noreferrer"><Smartphone />폰 화면 열기</a>
        </Button>
      </CardHeader>
      <CardContent>
        <Inbox variant="panel" run={run} agents={agents} className="h-[30rem]" />
      </CardContent>
    </Card>
  )
}
