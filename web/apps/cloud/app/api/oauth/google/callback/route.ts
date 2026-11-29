// Google's OAuth redirect URI: <Agent Cloud origin>/api/oauth/google/callback. The code goes from
// here to the Hub, server to server; the person returns to the agent's sheet (@workspace/core/handlers).
export { googleCallback as GET } from "@workspace/core/handlers"
