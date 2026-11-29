// Read-only proxy for the live showcase: the same allowlist and session handling as the other apps
// (@workspace/core/handlers), GET only. Without a login session it answers 401 and the page stays as it is.
export { proxy as GET } from "@workspace/core/handlers"
