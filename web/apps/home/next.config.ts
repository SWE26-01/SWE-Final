import path from "node:path"
import { fileURLToPath } from "node:url"

import type { NextConfig } from "next"

// The smart home app lives under /home (its own Vercel project, a port of its own locally).
const basePath = "/home"

const nextConfig: NextConfig = {
  basePath,
  // fetch() does not add the basePath: @workspace/core/api reads it from here.
  env: { NEXT_PUBLIC_BASE_PATH: basePath },
  transpilePackages: ["@workspace/ui", "@workspace/core"],
  // A standalone server for the Docker image (web/Dockerfile), traced from the monorepo root.
  output: "standalone",
  outputFileTracingRoot: path.join(path.dirname(fileURLToPath(import.meta.url)), "../.."),
  // The bare domain (and http://127.0.0.1:3001/) opens the app. Kakao's and Google's redirect
  // addresses may be registered without the base path (KAKAO_REDIRECT_URI,
  // https://<phone>/api/auth/kakao/callback; GOOGLE_OAUTH_REDIRECT_URI, .../api/oauth/google/callback):
  // they go on, with their ?code=&state=, to this app's callback routes (a rewrite may not leave the
  // base path).
  async redirects() {
    return [
      { source: "/", destination: basePath, basePath: false, permanent: false },
      { source: "/api/auth/kakao/callback", destination: `${basePath}/api/auth/kakao/callback`, basePath: false, permanent: false },
      { source: "/api/oauth/google/callback", destination: `${basePath}/api/oauth/google/callback`, basePath: false, permanent: false },
    ]
  },
}

export default nextConfig
