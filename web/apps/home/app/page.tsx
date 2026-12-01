import { HomeApp, type Screen } from "@/components/home-app"

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>

const first = (value: string | string[] | undefined) => (Array.isArray(value) ? value[0] : value)

const SCREENS: Screen[] = ["hub", "agents", "custom", "chat", "studio", "home", "profile"]

/** The app opens on 허브 (the home's agents). ?screen=chat opens the conversation; &follow=1 opens it
 * again on every new proposal (a phone left on the conversation during a demo). */
export default async function Page({ searchParams }: { searchParams: SearchParams }) {
  const params = await searchParams
  const screen = first(params.screen) as Screen | undefined
  const initial: Screen = screen && SCREENS.includes(screen) ? screen : "hub"
  // Back from Google's sign-in (Agent Cloud's callback route): the agent's sheet and the result.
  const agent = first(params.agent)
  const panel = first(params.panel)
  const opened = agent && /^[a-z0-9][a-z0-9_-]{0,63}$/.test(agent) ? { id: agent, tab: panel === "settings" ? ("settings" as const) : ("connect" as const) } : undefined
  return <HomeApp initialScreen={initial} follow={first(params.follow) === "1"} initialAgent={opened} oauth={first(params.oauth)} />
}
