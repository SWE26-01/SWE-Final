"use client"

// The smart home app. Two places: 허브 (the agents of this home: LG Home Agent and the ones connected
// to it, the catalog to find more, and Studio to make one) and 채팅 (one conversation with LG Home
// Agent, which hands questions on to the agent that fits, plus what the agents tell and propose).
// Devices are read only here: only a device's owning agent commands it (the Gateway checks).
import { Activity, Bell, ChevronLeft, ChevronRight, House, Lamp, LayoutGrid, Lock, LogOut, MessageCircle, Moon, Plus, Sun, Trash2, User } from "lucide-react"
import { useTheme } from "next-themes"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { logout, useApi } from "@workspace/core/api"
import { AgentSheet, type AgentTab } from "@workspace/core/components/agent-sheet"
import { AgentAvatar, Status } from "@workspace/core/components/bits"
import { useInbox } from "@workspace/core/components/inbox"
import { useIsMobile } from "@workspace/core/hooks/use-mobile"
import { SPACE_ICONS, kindIcon } from "@workspace/core/icons"
import { actionLine, agentNote, codeText, countText, displayName, nameOf, spaceName, stateOf, timeAgo, valuesText } from "@workspace/core/labels"
import type { Agent, AgentStatus, Device, Flow, InboxItem, Me, Space } from "@workspace/core/types"
import { Button } from "@workspace/ui/components/button"
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@workspace/ui/components/drawer"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@workspace/ui/components/dropdown-menu"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@workspace/ui/components/sheet"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { cn } from "@workspace/ui/lib/utils"

import { AgentCatalog } from "./agent-catalog"
import { Conversation, clearConversation } from "./conversation"
import { StudioScreen } from "./studio-screen"

const POLL = 4000
const SEEN_FLOW = "smarthome.seen-flow"
const SEEN_INBOX = "smarthome.seen-inbox"

export type Screen = "hub" | "chat" | "studio" | "home" | "profile"
type Dev = {
  entity: string; kind: string | null; owner: string | null; space: string; name: string
  state?: string; attributes?: Device["attributes"]; last_changed?: string
}
type Home = { agents: Agent[]; devices: Device[] | null; online: Record<string, boolean>; spaces: { id: string; devices: Dev[] }[] }
type Open = (to: { agent?: string; tab?: AgentTab; device?: string; space?: string }) => void

function readKey(key: string) {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeKey(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // private window: the dot just shows again
  }
}

const isOn = (d: Dev) => d.state === "on"
const isLit = (devices: Dev[]) => devices.some((d) => d.kind === "light" && d.state === "on")

/** The newest message, for the unread dot. */
const newestOf = (items?: InboxItem[] | null) =>
  items?.length ? items.reduce((a, b) => (Date.parse(b.ts) >= Date.parse(a.ts) ? b : a)) : null

/** One line of a message for a toast: the agent's words without Markdown marks. */
const preview = (item: InboxItem) =>
  (item.proposal ? `제안 · ${item.proposal.title}` : item.text).replace(/[*_`#>|]/g, "").replace(/\s+/g, " ").trim().slice(0, 80)

/** A drawer on phones, a side sheet on wide screens. */
function Panel({ title, description, onClose, children }: { title: string; description?: string; onClose: () => void; children: React.ReactNode }) {
  const mobile = useIsMobile()
  if (mobile) {
    return (
      <Drawer open onOpenChange={(o) => !o && onClose()}>
        <DrawerContent className="max-h-[90svh]">
          <DrawerHeader className="text-left">
            <DrawerTitle>{title}</DrawerTitle>
            <DrawerDescription className={cn(!description && "sr-only")}>{description ?? title}</DrawerDescription>
          </DrawerHeader>
          <div className="grid gap-4 overflow-y-auto px-4 pb-6">{children}</div>
        </DrawerContent>
      </Drawer>
    )
  }
  return (
    <Sheet open onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full sm:max-w-md">
        <SheetHeader>
          <SheetTitle>{title}</SheetTitle>
          <SheetDescription className={cn(!description && "sr-only")}>{description ?? title}</SheetDescription>
        </SheetHeader>
        <div className="grid gap-4 overflow-y-auto px-4 pb-6">{children}</div>
      </SheetContent>
    </Sheet>
  )
}

const List = ({ children }: { children: React.ReactNode }) => <div className="divide-y overflow-hidden rounded-xl border bg-card">{children}</div>
const Section = ({ title, aside, children }: { title: string; aside?: React.ReactNode; children: React.ReactNode }) => (
  <section className="grid gap-2">
    <h2 className="flex items-baseline justify-between px-1 text-sm text-muted-foreground">{title}{aside}</h2>
    {children}
  </section>
)

function Row({ icon: Icon, title, sub, right, onClick, active }: { icon: React.ComponentType<{ className?: string; strokeWidth?: number }>; title: string; sub?: string; right?: React.ReactNode; onClick?: () => void; active?: boolean }) {
  return (
    <button type="button" onClick={onClick} className="flex min-h-14 w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-accent">
      <span className={cn("grid size-9 shrink-0 place-items-center rounded-lg", active ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
        <Icon className="size-[18px]" strokeWidth={1.5} />
      </span>
      <span className="grid min-w-0 flex-1">
        <span className="truncate text-[15px]">{title}</span>
        {sub && <span className="truncate text-xs text-muted-foreground">{sub}</span>}
      </span>
      {right}
      <ChevronRight className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.5} />
    </button>
  )
}

/** An agent in a list. `action` names what a tap does, so a phone needs no second button. */
function AgentRow({ agent, online, onClick, sub, action }: { agent: Agent; online?: boolean; onClick: () => void; sub?: string; action?: string }) {
  return (
    <button type="button" onClick={onClick} className="flex min-h-16 w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-accent">
      <AgentAvatar agent={agent} size="md" />
      <span className="grid min-w-0 flex-1">
        <span className="truncate text-[15px]">{displayName(agent)}</span>
        <span className="truncate text-xs text-muted-foreground">{sub ?? (agent.description || agentNote(agent))}</span>
      </span>
      {action ? <span className="shrink-0 text-sm text-primary">{action}</span> : agent.connected ? <Status online={online} /> : <span className="text-xs text-muted-foreground">연결 안 됨</span>}
      <ChevronRight className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.5} />
    </button>
  )
}

function DeviceRow({ device, home, onClick }: { device: Dev; home: Home; onClick: () => void }) {
  const s = stateOf(device.kind, device.state, device.attributes)
  const owner = device.owner ? nameOf(device.owner, home.agents) : null
  return (
    <Row
      icon={kindIcon(device.kind)}
      active={s.on}
      title={device.name}
      sub={owner ? `관리: ${owner}` : "관리하는 에이전트 없음"}
      right={<span className={cn("shrink-0 text-sm", s.on ? "text-foreground" : "text-muted-foreground")}>{s.text}</span>}
      onClick={onClick}
    />
  )
}

/** What a room is doing now, in a few words: the devices that are not resting. */
function roomLines(devices: Dev[]) {
  return devices
    .filter((d) => d.kind !== "light")
    .map((d) => ({ d, s: stateOf(d.kind, d.state, d.attributes) }))
    .filter(({ d, s }) => s.on || d.kind === "ac_temperature")
    .slice(0, 3)
    .map(({ d, s }) => `${d.name.replace(/^(거실|침실)\s*/, "")} · ${s.text}`)
}

/** The home at a glance: LG Home Agent and its two rooms, a room warm when its light is on. */
function HomeCard({ home, onOpen }: { home: Home; onOpen: () => void }) {
  const root = home.agents.find((a) => a.id === "root")
  const total = home.spaces.reduce((n, s) => n + s.devices.length, 0)
  return (
    <button type="button" onClick={onOpen} className="grid gap-4 rounded-xl border bg-card p-4 text-left transition-colors hover:bg-accent/40" aria-label="우리 집 공간과 기기 보기">
      <span className="flex items-center gap-3">
        <span className="grid size-10 place-items-center rounded-[10px] bg-primary/10 text-primary"><House className="size-[18px]" strokeWidth={1.5} /></span>
        <span className="grid min-w-0 flex-1">
          <span className="text-[15px] font-medium">{nameOf("root")}</span>
          <span className="truncate text-xs text-muted-foreground">우리 집 기기 {total}개를 모두 맡아요</span>
        </span>
        {root?.connected ? <Status online={home.online.root} /> : <span className="text-xs text-muted-foreground">연결 안 됨</span>}
      </span>
      <span className="grid grid-cols-2 gap-2">
        {home.spaces.map((space) => {
          const lit = isLit(space.devices)
          const Icon = SPACE_ICONS[space.id] ?? House
          const lines = roomLines(space.devices)
          return (
            <span key={space.id} className={cn("grid content-start gap-2 rounded-lg p-3", lit ? "bg-amber-50 dark:bg-amber-200/10" : "bg-muted")}>
              <span className="flex items-center gap-2 text-sm">
                <Icon className="size-4 text-muted-foreground" strokeWidth={1.5} />
                {spaceName(space.id)}
                <Lamp className={cn("ml-auto size-4", lit ? "text-amber-600 dark:text-amber-300" : "text-muted-foreground/50")} strokeWidth={1.5} aria-label={lit ? "조명 켜짐" : "조명 꺼짐"} />
              </span>
              <span className="grid gap-0.5 text-xs text-muted-foreground">
                {lines.length ? lines.map((l) => <span key={l} className="truncate">{l}</span>) : <span>쉬는 중</span>}
              </span>
            </span>
          )
        })}
      </span>
    </button>
  )
}

function MyAgents({ home, open, onHome, onActivity, unseenFlow, onFind, onStudio }: {
  home: Home; open: Open; onHome: () => void; onActivity: () => void; unseenFlow: boolean; onFind: () => void; onStudio: () => void
}) {
  const connected = home.agents.filter((a) => a.connected && a.id !== "root").sort((a, b) => displayName(a).localeCompare(displayName(b), "ko"))
  const madeIdle = home.agents.filter((a) => a.mine && !a.connected && !a.removed)
  return (
    <div className="grid gap-6">
      <HomeCard home={home} onOpen={onHome} />
      <Section title="연결된 에이전트" aside={<span className="text-xs tabular-nums">{connected.length}</span>}>
        {connected.length === 0 ? (
          <div className="grid gap-3 rounded-xl border border-dashed p-4 text-sm text-muted-foreground">
            <p>채팅에서 물어보면 LG Home Agent가 알맞은 에이전트를 찾아 연결해요. 직접 고를 수도 있어요</p>
            <Button variant="outline" className="h-9 w-fit" onClick={onFind}>에이전트 찾기</Button>
          </div>
        ) : (
          <List>{connected.map((a) => <AgentRow key={a.id} agent={a} online={home.online[a.id]} onClick={() => open({ agent: a.id })} />)}</List>
        )}
      </Section>
      {madeIdle.length > 0 && (
        <Section title="내가 만든 에이전트">
          <List>{madeIdle.map((a) => <AgentRow key={a.id} agent={a} action="추가" onClick={() => open({ agent: a.id, tab: "connect" })} />)}</List>
        </Section>
      )}
      <List>
        <Row icon={House} title="공간과 기기" sub="거실과 침실의 기기 상태" onClick={onHome} />
        <Row icon={Activity} title="활동" sub="에이전트가 보낸 요청과 결과" right={unseenFlow ? <i className="size-2 rounded-full bg-primary" aria-label="새 활동" /> : null} onClick={onActivity} />
        <Row icon={Plus} title="에이전트 만들기" sub="원하는 일을 한 문장으로" onClick={onStudio} />
      </List>
    </div>
  )
}

function SpacesList({ home, open }: { home: Home; open: Open }) {
  return (
    <List>
      {home.spaces.map((space) => {
        const on = space.devices.filter(isOn).length
        return <Row key={space.id} icon={SPACE_ICONS[space.id] ?? House} active={isLit(space.devices)} title={spaceName(space.id)} sub={`기기 ${space.devices.length}개${on ? ` · ${on}개 켜짐` : ""}`} onClick={() => open({ space: space.id })} />
      })}
    </List>
  )
}

function SpaceView({ home, spaceId, open }: { home: Home; spaceId: string; open: Open }) {
  const space = home.spaces.find((s) => s.id === spaceId)
  if (!space) return null
  const agents = home.agents.filter((a) => a.space === spaceId || a.owned_devices.some((d) => space.devices.some((x) => x.entity === d)))
  return (
    <div className="grid gap-6">
      <Section title="기기"><List>{space.devices.map((d) => <DeviceRow key={d.entity} device={d} home={home} onClick={() => open({ device: d.entity })} />)}</List></Section>
      <Section title="이 공간을 맡은 에이전트">
        <List>
          {agents.length === 0 && <p className="p-4 text-sm text-muted-foreground">이 공간에서 일하는 에이전트가 없어요</p>}
          {agents.map((a) => <AgentRow key={a.id} agent={a} online={home.online[a.id]} onClick={() => open({ agent: a.id })} />)}
        </List>
      </Section>
      <p className="flex gap-2 px-1 text-xs text-muted-foreground"><Lock className="mt-0.5 size-3.5 shrink-0" strokeWidth={1.5} />기기는 주인 에이전트만 움직일 수 있어요. 앱은 상태만 보여 줘요</p>
    </div>
  )
}

function DevicePanel({ home, entity, open, onClose }: { home: Home; entity: string; open: Open; onClose: () => void }) {
  const device = home.spaces.flatMap((s) => s.devices).find((d) => d.entity === entity)
  if (!device) return null
  const s = stateOf(device.kind, device.state, device.attributes)
  const Icon = kindIcon(device.kind)
  const owner = home.agents.find((a) => a.id === device.owner)
  const others = home.agents.filter((a) => a.id !== device.owner && (a.permissions.includes(`device:${entity}`) || a.permissions.includes(`request:${entity}`) || a.owned_devices.includes(entity)))
  const options = device.attributes?.options ?? []
  const range = options.length ? "" : valuesText(device.kind, device.attributes)
  return (
    <Panel title={device.name} description={`${spaceName(device.space)}${device.last_changed ? ` · ${timeAgo(device.last_changed)} 바뀜` : ""}`} onClose={onClose}>
      <div className="flex items-center gap-4 rounded-xl border bg-card p-4">
        <span className={cn("grid size-12 place-items-center rounded-xl", s.on ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}><Icon className="size-5" strokeWidth={1.5} /></span>
        <span className="text-lg">{s.text}</span>
      </div>
      {options.length > 0 && (
        <Section title="고를 수 있는 값">
          <p className="flex flex-wrap gap-x-3 gap-y-1 px-1 text-sm">
            {options.map((o) => <span key={o} className={o === device.state ? "text-foreground" : "text-muted-foreground"}>{stateOf(device.kind, o, device.attributes).text}</span>)}
          </p>
        </Section>
      )}
      {range && <Section title="범위"><p className="px-1 text-sm text-muted-foreground">{range}</p></Section>}
      <Section title="관리하는 에이전트">
        <List>
          {owner ? <AgentRow agent={owner} online={home.online[owner.id]} onClick={() => open({ agent: owner.id })} /> : <p className="p-4 text-sm text-destructive">지금은 아무 에이전트도 이 기기를 움직일 수 없어요</p>}
        </List>
      </Section>
      {others.length > 0 && (
        <Section title="이 기기를 부탁할 수 있는 에이전트">
          <List>{others.map((a) => <AgentRow key={a.id} agent={a} online={home.online[a.id]} onClick={() => open({ agent: a.id })} />)}</List>
        </Section>
      )}
    </Panel>
  )
}

function ActivityPanel({ home, flows, onClose }: { home: Home; flows: Flow[] | null; onClose: () => void }) {
  return (
    <Panel title="활동" description="에이전트가 기기와 서로에게 보낸 요청이에요. 거절된 요청도 그대로 남아요" onClose={onClose}>
      <List>
        {flows?.length === 0 && <p className="p-4 text-sm text-muted-foreground">아직 요청이 없어요</p>}
        {(flows ?? []).map((f) => (
          <div key={f.flow} className="flex items-start gap-3 px-4 py-3">
            <i className={cn("mt-2 size-1.5 shrink-0 rounded-full", f.accepted === false ? "bg-muted-foreground/40" : "bg-primary")} />
            <span className="grid flex-1 text-sm">
              <span>{actionLine(f.action, home.devices)}</span>
              <span className="text-xs text-muted-foreground">
                {f.requester && f.requester === f.entry ? `${nameOf(f.entry, home.agents)} 자동화` : `${nameOf(f.requester, home.agents)} → ${nameOf(f.entry, home.agents)}`} · {timeAgo(f.ended_at)}
              </span>
            </span>
            {f.accepted !== null && <span className={cn("shrink-0 text-xs", f.accepted ? "text-foreground" : "text-muted-foreground")}>{codeText(f.reason_code) || (f.accepted ? "허용" : "거절")}</span>}
          </div>
        ))}
      </List>
    </Panel>
  )
}

function ProfileView({ home, me, open, onStudio }: { home: Home; me: Me | null; open: Open; onStudio: () => void }) {
  const made = home.agents.filter((a) => a.mine)
  const stars = made.reduce((n, a) => n + a.stars, 0)
  return (
    <div className="grid gap-6">
      <div className="flex items-center gap-4 rounded-xl border bg-card p-4">
        <span className="grid size-12 place-items-center rounded-full bg-muted text-lg">{(me?.name ?? "?").slice(0, 1)}</span>
        <span className="grid">
          <span className="text-[15px] font-medium">{me?.name ?? "…"}</span>
          <span className="text-sm text-muted-foreground">@{me?.id}</span>
        </span>
      </div>
      <dl className="grid grid-cols-3 divide-x rounded-xl border bg-card">
        {[["만든 에이전트", made.length], ["공유 중", made.filter((a) => a.shared).length], ["받은 별", countText(stars)]].map(([k, v]) => (
          <div key={k as string} className="grid gap-1 px-4 py-3">
            <dt className="text-xs text-muted-foreground">{k}</dt>
            <dd className="text-xl tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>
      <Section title="내가 만든 에이전트">
        <List>
          {made.length === 0 && <p className="p-4 text-sm text-muted-foreground">아직 없어요</p>}
          {made.map((a) => <AgentRow key={a.id} agent={a} online={home.online[a.id]} sub={a.shared ? `공유 중 · 별 ${a.stars} · 설치 ${a.installs}` : "나만 보기"} onClick={() => open({ agent: a.id })} />)}
        </List>
      </Section>
      <Button className="h-11" onClick={onStudio}><Plus />에이전트 만들기</Button>
    </div>
  )
}

function Header({ title, back, children }: { title: string; back?: () => void; children?: React.ReactNode }) {
  return (
    <header className="flex shrink-0 items-center gap-2 px-4 pt-[max(12px,env(safe-area-inset-top))] pb-3">
      {back && <Button variant="ghost" size="icon" className="-ml-2 size-9" onClick={back} aria-label="뒤로"><ChevronLeft /></Button>}
      <h1 className="min-w-0 flex-1 truncate text-xl font-medium">{title}</h1>
      {children}
    </header>
  )
}

function Me_({ me, onProfile, onHome, onActivity }: { me: Me | null; onProfile: () => void; onHome: () => void; onActivity: () => void }) {
  const { resolvedTheme, setTheme } = useTheme()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="grid size-9 place-items-center rounded-full bg-muted text-sm transition-colors hover:bg-accent" aria-label="내 메뉴">{(me?.name ?? "?").slice(0, 1)}</button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuItem onClick={onProfile}><User />내 정보</DropdownMenuItem>
        <DropdownMenuItem onClick={onHome}><House />공간과 기기</DropdownMenuItem>
        <DropdownMenuItem onClick={onActivity}><Bell />활동</DropdownMenuItem>
        <DropdownMenuItem onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}>{resolvedTheme === "dark" ? <Sun /> : <Moon />}{resolvedTheme === "dark" ? "라이트 모드" : "다크 모드"}</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => void logout()}><LogOut />로그아웃</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function HomeApp({ initialScreen = "hub", follow = false }: { initialScreen?: Screen; follow?: boolean }) {
  const me = useApi<Me>("auth/me")
  const spaces = useApi<Space[]>("hub/spaces", { interval: POLL })
  const devices = useApi<Device[]>("gateway/devices", { interval: POLL })
  const agents = useApi<Agent[]>("hub/agents", { interval: POLL })
  const statuses = useApi<AgentStatus[]>("collector/agents", { interval: POLL })
  const flows = useApi<Flow[]>("collector/flows?limit=30", { interval: POLL })
  const inbox = useInbox()

  const [screen, setScreen] = useState<Screen>(initialScreen)
  const [hubTab, setHubTab] = useState<"mine" | "find">("mine")
  const [query, setQuery] = useState("")
  const [spaceId, setSpaceId] = useState<string | null>(null)
  const [agent, setAgent] = useState<{ id: string; tab?: AgentTab } | null>(null)
  const [device, setDevice] = useState<string | null>(null)
  const [activity, setActivity] = useState(false)
  const [conversation, setConversation] = useState(0)
  const [seenFlow, setSeenFlow] = useState<string | null>(null)
  const [seenChat, setSeenChat] = useState<string | null>(null)
  useEffect(() => {
    setSeenFlow(readKey(SEEN_FLOW))
    setSeenChat(readKey(SEEN_INBOX))
  }, [])

  // Hub spaces (who owns each device now) joined with the Gateway's device states and names.
  const home = useMemo<Home>(() => {
    const byEntity = Object.fromEntries((devices.data ?? []).map((d) => [d.entity, d]))
    return {
      agents: agents.data ?? [],
      devices: devices.data,
      online: Object.fromEntries((statuses.data ?? []).map((s) => [s.id, s.online])),
      spaces: (spaces.data ?? []).map((s) => ({
        id: s.id,
        devices: s.devices.map((d) => ({
          ...d,
          kind: d.kind ?? byEntity[d.entity]?.kind ?? null,
          space: s.id,
          name: byEntity[d.entity]?.attributes?.friendly_name ?? d.entity,
          state: byEntity[d.entity]?.state,
          attributes: byEntity[d.entity]?.attributes,
          last_changed: byEntity[d.entity]?.last_changed,
        })),
      })),
    }
  }, [agents.data, devices.data, spaces.data, statuses.data])

  const go = (next: Screen) => {
    setScreen(next)
    setSpaceId(null)
    setDevice(null)
    setAgent(null)
    setActivity(false)
  }

  // The chat tab's unread dot, remembered in this browser.
  const newest = useMemo(() => newestOf(inbox.data), [inbox.data])
  useEffect(() => {
    if (screen !== "chat" || !newest || newest.id === seenChat) return
    writeKey(SEEN_INBOX, newest.id)
    setSeenChat(newest.id)
  }, [screen, newest, seenChat])
  const unreadChat = Boolean(newest && newest.id !== seenChat && screen !== "chat")

  // A new message while the person is elsewhere: a toast. With ?follow=1 a new proposal opens the chat.
  const known = useRef<Set<string> | null>(null)
  useEffect(() => {
    const items = inbox.data
    if (!items) return
    if (!known.current) {
      known.current = new Set(items.map((i) => i.id)) // what was there before this visit is not news
      return
    }
    const fresh = items.filter((i) => !known.current!.has(i.id))
    fresh.forEach((i) => known.current!.add(i.id))
    if (fresh.length === 0) return
    if (follow && fresh.some((i) => i.proposal?.status === "pending")) {
      go("chat")
      return
    }
    if (screen === "chat") return
    const last = fresh[fresh.length - 1]!
    toast(nameOf(last.from, agents.data), { description: preview(last), action: { label: last.proposal ? "제안 보기" : "보기", onClick: () => go("chat") } })
  }, [inbox.data]) // eslint-disable-line react-hooks/exhaustive-deps

  const latestFlow = flows.data?.[0]?.ended_at ?? null
  const unseenFlow = Boolean(latestFlow && latestFlow !== seenFlow)
  const loading = !spaces.data && !spaces.error

  const open: Open = (to) => {
    if (to.space) {
      setScreen("home")
      setSpaceId(to.space)
    } else if (to.device) setDevice(to.device)
    else if (to.agent) {
      setDevice(null)
      setAgent({ id: to.agent, tab: to.tab })
    }
  }
  const openActivity = () => {
    setActivity(true)
    if (latestFlow) {
      writeKey(SEEN_FLOW, latestFlow)
      setSeenFlow(latestFlow)
    }
  }
  const reload = () => {
    void agents.reload()
    void spaces.reload()
  }
  const meMenu = <Me_ me={me.data} onProfile={() => go("profile")} onHome={() => go("home")} onActivity={openActivity} />
  const tabbed = screen === "hub" || screen === "chat"

  return (
    <div className="mx-auto flex h-dvh max-w-lg flex-col bg-background sm:border-x">
      {screen === "hub" && (
        <>
          <Header title="허브">
            <Button variant="outline" className="h-9" onClick={() => go("studio")}><Plus />만들기</Button>
            {meMenu}
          </Header>
          <div className="shrink-0 px-4 pb-3">
            <div role="tablist" aria-label="허브 보기" className="grid grid-cols-2 rounded-lg bg-muted p-1">
              {([["mine", "내 에이전트"], ["find", "찾기"]] as const).map(([id, label]) => (
                <button key={id} type="button" role="tab" aria-selected={hubTab === id} onClick={() => setHubTab(id)} className={cn("h-8 rounded-md text-sm transition-colors", hubTab === id ? "bg-card text-foreground shadow-[0_1px_2px_rgba(0,0,0,0.06)]" : "text-muted-foreground hover:text-foreground")}>
                  {label}
                </button>
              ))}
            </div>
          </div>
          <main className="min-h-0 flex-1 overflow-y-auto px-4 pb-6">
            {hubTab === "find" ? (
              <AgentCatalog
                agents={agents.data}
                error={agents.error}
                onRetry={agents.reload}
                query={query}
                onQuery={setQuery}
                onSelect={(a) => open({ agent: a.id, tab: a.connected ? "overview" : "connect" })}
              />
            ) : loading ? (
              <div className="grid gap-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-20 rounded-xl" />)}</div>
            ) : (
              <MyAgents home={home} open={open} onHome={() => go("home")} onActivity={openActivity} unseenFlow={unseenFlow} onFind={() => setHubTab("find")} onStudio={() => go("studio")} />
            )}
          </main>
        </>
      )}

      {screen === "chat" && (
        <>
          <Header title="채팅">
            <Button variant="ghost" size="icon" className="size-9 text-muted-foreground" aria-label="이 브라우저의 대화 지우기" onClick={() => { clearConversation(); setConversation((n) => n + 1) }}><Trash2 strokeWidth={1.5} /></Button>
            {meMenu}
          </Header>
          <Conversation key={conversation} inbox={inbox} agents={home.agents} onOpenAgent={(id) => open({ agent: id })} onConnected={reload} />
        </>
      )}

      {screen === "studio" && (
        <main className="min-h-0 flex-1 overflow-y-auto pt-[max(8px,env(safe-area-inset-top))]">
          <StudioScreen devices={home.devices} onBack={() => go("hub")} onAdd={(id) => { reload(); go("hub"); open({ agent: id, tab: "connect" }) }} />
        </main>
      )}

      {screen === "home" && (
        <>
          <Header title={spaceId ? spaceName(spaceId) : "공간과 기기"} back={() => (spaceId ? setSpaceId(null) : go("hub"))}>{meMenu}</Header>
          <main className="min-h-0 flex-1 overflow-y-auto px-4 pb-6">
            {loading ? (
              <div className="grid gap-3">{[0, 1].map((i) => <Skeleton key={i} className="h-16 rounded-xl" />)}</div>
            ) : spaceId ? (
              <SpaceView home={home} spaceId={spaceId} open={open} />
            ) : (
              <div className="grid gap-6">
                <SpacesList home={home} open={open} />
                {home.spaces.map((space) => (
                  <Section key={space.id} title={spaceName(space.id)}>
                    <List>{space.devices.map((d) => <DeviceRow key={d.entity} device={d} home={home} onClick={() => open({ device: d.entity })} />)}</List>
                  </Section>
                ))}
              </div>
            )}
          </main>
        </>
      )}

      {screen === "profile" && (
        <>
          <Header title="내 정보" back={() => go("hub")} />
          <main className="min-h-0 flex-1 overflow-y-auto px-4 pb-6"><ProfileView home={home} me={me.data} open={open} onStudio={() => go("studio")} /></main>
        </>
      )}

      {tabbed && (
        <nav aria-label="주 메뉴" className="grid shrink-0 grid-cols-2 border-t bg-background pb-[env(safe-area-inset-bottom)]">
          {([["hub", "허브", LayoutGrid], ["chat", "채팅", MessageCircle]] as const).map(([id, label, Icon]) => (
            <button key={id} type="button" onClick={() => go(id)} aria-current={screen === id ? "page" : undefined} className={cn("relative grid h-14 place-items-center content-center gap-1 text-xs transition-colors", screen === id ? "text-foreground" : "text-muted-foreground hover:text-foreground")}>
              <Icon className="size-5" strokeWidth={screen === id ? 2 : 1.5} />
              {label}
              {id === "chat" && unreadChat && <i className="absolute top-2.5 left-[calc(50%+8px)] size-2 rounded-full bg-primary" aria-label="새 메시지" />}
            </button>
          ))}
        </nav>
      )}

      {agent && (
        <AgentSheet
          key={agent.id}
          agentId={agent.id}
          agents={home.agents}
          devices={home.devices}
          online={home.online[agent.id]}
          initialTab={agent.tab}
          onClose={() => setAgent(null)}
          onChanged={reload}
        />
      )}
      {device && <DevicePanel home={home} entity={device} open={open} onClose={() => setDevice(null)} />}
      {activity && <ActivityPanel home={home} flows={flows.data} onClose={() => setActivity(false)} />}
    </div>
  )
}
