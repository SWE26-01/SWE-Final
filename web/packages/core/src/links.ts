// Where the three screens live. In the cloud they share one host: Agent Cloud at "/", the smart home
// app at "/home" and the showcase at "/showcase" (each app's next.config basePath). Run locally, each
// has its own port. The addresses are read on the server at request time (CLOUD_APP_URL, HOME_APP_URL,
// SHOWCASE_APP_URL), never baked into a build, and handed to the pages (LinksProvider).

export type AppLinks = { cloud: string; home: string; showcase: string }

/** One host behind CloudFront. */
export const SAME_HOST: AppLinks = { cloud: "/", home: "/home", showcase: "/showcase" }
/** `next dev` without the variables: the apps' own ports. */
export const DEV_LINKS: AppLinks = { cloud: "http://127.0.0.1:3000", home: "http://127.0.0.1:3001/home", showcase: "http://127.0.0.1:3002/showcase" }

/** The apps' addresses from `env` (pass process.env during dynamic rendering, after `await connection()`). */
export function appLinks(env: Record<string, string | undefined>): AppLinks {
  const fallback = env.NODE_ENV === "development" ? DEV_LINKS : SAME_HOST
  return {
    cloud: env.CLOUD_APP_URL || fallback.cloud,
    home: env.HOME_APP_URL || fallback.home,
    showcase: env.SHOWCASE_APP_URL || fallback.showcase,
  }
}

/**
 * A page of another app: appUrl("/", "/explore") -> "/explore",
 * appUrl("http://127.0.0.1:3001/home", "?screen=chat") -> "http://127.0.0.1:3001/home?screen=chat".
 */
export function appUrl(base: string, path = ""): string {
  const root = base.replace(/\/+$/, "")
  if (!path) return root || "/"
  if (path.startsWith("?") || path.startsWith("#")) return `${root || "/"}${path}`
  return `${root}${path.startsWith("/") ? path : `/${path}`}`
}

/**
 * An absolute address for people outside this page (a QR code): `url` as it is when absolute, else on
 * the host the request came to ("/home" asked at https://d123.cloudfront.net -> https://d123.cloudfront.net/home).
 */
export function publicUrl(url: string, headers: { get(name: string): string | null }): string {
  if (/^https?:\/\//i.test(url)) return url
  const host = (headers.get("x-forwarded-host") ?? headers.get("host") ?? "").split(",")[0]!.trim()
  if (!host) return url
  const proto = (headers.get("cloudfront-forwarded-proto") ?? headers.get("x-forwarded-proto") ?? "http").split(",")[0]!.trim()
  return `${proto}://${host}${url.startsWith("/") ? url : `/${url}`}`
}
