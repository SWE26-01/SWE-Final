// Pages need a login: without the session cookie they go to /login first (@workspace/core/gate).
import type { NextRequest } from "next/server"

import { loginGate } from "@workspace/core/gate"

export function proxy(request: NextRequest) {
  return loginGate(request)
}

export const config = { matcher: ["/((?!login|api|_next|favicon.ico).*)"] }
