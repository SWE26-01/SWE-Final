import path from "node:path"
import { fileURLToPath } from "node:url"

import type { NextConfig } from "next"

// One site: with HOME_APP_ORIGIN (read at build time, e.g. the phone app's Vercel address) Agent Cloud
// serves the smart home app at /home on its own domain (Next.js multi-zones). The login cookie is
// per domain, so one login covers both and nothing redirects to another site.
const homeOrigin = process.env.HOME_APP_ORIGIN?.replace(/\/+$/, "")

const nextConfig: NextConfig = {
  transpilePackages: ["@workspace/ui", "@workspace/core"],
  async rewrites() {
    if (!homeOrigin) return []
    return [
      { source: "/home", destination: `${homeOrigin}/home` },
      { source: "/home/:path*", destination: `${homeOrigin}/home/:path*` },
    ]
  },
  // A standalone server for the Docker image (web/Dockerfile), traced from the monorepo root.
  output: "standalone",
  outputFileTracingRoot: path.join(path.dirname(fileURLToPath(import.meta.url)), "../.."),
}

export default nextConfig
