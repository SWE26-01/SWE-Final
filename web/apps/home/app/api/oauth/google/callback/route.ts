// Google's redirect address on the smart home app's own site (GOOGLE_OAUTH_REDIRECT_URI may list one per
// site): the code goes to the Hub, server to server; the person returns to the agent's sheet here.
export { googleCallback as GET } from "@workspace/core/handlers"
