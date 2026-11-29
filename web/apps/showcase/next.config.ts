import path from "node:path"
import { fileURLToPath } from "node:url"

import type { NextConfig } from "next"

// The showcase lives under /showcase (its own Vercel project, port 3002 locally).
const basePath = "/showcase"

// With HOME_APP_ORIGIN set at build time (the phone app's origin, e.g. https://<phone-app>.vercel.app,
// or http://home-web:3001 in Docker), this host also serves the phone app at /home. The phone frame's
// iframe is then same-origin with the showcase, so one login (its session cookie) works for both.
const home = process.env.HOME_APP_ORIGIN?.replace(/\/+$/, "") || ""

const nextConfig: NextConfig = {
  basePath,
  // fetch() does not add the basePath: @workspace/core/api reads it from here. The page reads whether /home is proxied.
  env: { NEXT_PUBLIC_BASE_PATH: basePath, NEXT_PUBLIC_HOME_PROXY: home ? "/home" : "" },
  transpilePackages: ["@workspace/core"],
  // A standalone server for the Docker image (web/Dockerfile), traced from the monorepo root.
  output: "standalone",
  outputFileTracingRoot: path.join(path.dirname(fileURLToPath(import.meta.url)), "../.."),
  // An agent's chat answer through the /home proxy can take as long as the Hub lets it (180 s).
  experimental: { proxyTimeout: 190_000 },
  async redirects() {
    return [{ source: "/", destination: basePath, basePath: false, permanent: false }]
  },
  async rewrites() {
    if (!home) return []
    return [
      { source: "/home", destination: `${home}/home`, basePath: false },
      { source: "/home/:path*", destination: `${home}/home/:path*`, basePath: false },
    ]
  },
}

export default nextConfig
