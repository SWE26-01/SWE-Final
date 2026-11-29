import { HomeApp, type Screen } from "@/components/home-app"

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>

const first = (value: string | string[] | undefined) => (Array.isArray(value) ? value[0] : value)

/** ?screen=chat opens the conversation; &follow=1 opens it again on every new proposal (a phone left on the conversation during a demo). */
export default async function Page({ searchParams }: { searchParams: SearchParams }) {
  const params = await searchParams
  const screen = first(params.screen)
  const initial: Screen = screen === "chat" || screen === "profile" ? screen : "home"
  return <HomeApp initialScreen={initial} follow={first(params.follow) === "1"} />
}
