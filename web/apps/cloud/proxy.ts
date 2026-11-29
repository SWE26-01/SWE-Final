// Pages need a login: without the session cookie they go to /login first (@workspace/core/gate).
import type { NextRequest } from "next/server"

import { loginGate } from "@workspace/core/gate"

export function proxy(request: NextRequest) {
  return loginGate(request)
}

// /home is the smart home app's zone (next.config.ts rewrites it there): that app checks its own login.
// The app's icons (app/favicon.ico, icon.svg, apple-icon.png) are for the login page too.
export const config = { matcher: ["/((?!login|api|_next|favicon.ico|icon.svg|apple-icon.png|home(?:/|$)).*)"] }
