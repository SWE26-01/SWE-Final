import { headers } from "next/headers"

import { appLinks, appUrl, publicUrl } from "@workspace/core/links"

import { Showcase } from "@/components/showcase"

const CHAT = "?screen=chat&follow=1"

export default async function ShowcasePage() {
  // Request time: the apps' addresses come from the environment, the QR code's host from the request.
  const requestHeaders = await headers()
  const links = appLinks(process.env)
  // With the /home rewrite (HOME_APP_ORIGIN at build time) the phone app is on this very host: same origin, one login.
  const frame = process.env.NEXT_PUBLIC_HOME_PROXY ? `${process.env.NEXT_PUBLIC_HOME_PROXY}${CHAT}` : appUrl(links.home, CHAT)
  const qr = publicUrl(process.env.HOME_APP_PUBLIC_URL || links.home, requestHeaders)
  return <Showcase frameSrc={frame} qrUrl={qr} />
}
