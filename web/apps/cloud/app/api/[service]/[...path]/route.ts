// Server-side proxy to the services; only the calls in @workspace/core/proxy pass.
export { proxy as DELETE, proxy as GET, proxy as POST, proxy as PUT } from "@workspace/core/handlers"
