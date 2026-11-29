import { HomeApp, type Screen } from "@/components/home-app"

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>

const first = (value: string | string[] | undefined) => (Array.isArray(value) ? value[0] : value)

const SCREENS: Screen[] = ["hub", "chat", "studio", "home", "profile"]

/** The app opens on 허브 (the home's agents). ?screen=chat opens the conversation; &follow=1 opens it
 * again on every new proposal (a phone left on the conversation during a demo). */
export default async function Page({ searchParams }: { searchParams: SearchParams }) {
  const params = await searchParams
  const screen = first(params.screen) as Screen | undefined
  const initial: Screen = screen && SCREENS.includes(screen) ? screen : "hub"
  return <HomeApp initialScreen={initial} follow={first(params.follow) === "1"} />
}
