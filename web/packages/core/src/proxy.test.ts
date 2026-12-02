// npm test (Node's runner, TypeScript stripped): what the screens' server-side proxy lets through.
import assert from "node:assert/strict"
import { test } from "node:test"
import { SERVICES, allowed } from "./proxy.ts"

test("the calls the screens make pass", () => {
  for (const [service, method, path] of [
    ["hub", "GET", "agents"],
    ["hub", "GET", "agents/routine-ab12/activity"],
    ["hub", "POST", "connections"],
    ["hub", "DELETE", "connections/0123abcd"],
    ["hub", "POST", "agents/discover"],
    ["hub", "POST", "agents/my-room-meeting-mode-ab12/share"],
    ["hub", "POST", "agents/root/star"],
    ["hub", "POST", "agents/assistant-ab12/chat"],
    ["hub", "POST", "agents/root/route"],
    ["hub", "GET", "oauth/google/setup"],
    ["hub", "GET", "turns/0123abcd-ef"], // who is talking while the chat waits
    ["hub", "GET", "home/custom-agents"], // agents attached to the home by their address
    ["hub", "POST", "home/custom-agents"],
    ["hub", "DELETE", "home/custom-agents/custom-desktop"],
    ["hub", "PUT", "oauth/google/setup"],
    ["hub", "POST", "agents/routine-ab12/run"],
    ["hub", "GET", "scenarios/evening"],
    ["hub", "POST", "scenarios/evening/next"],
    ["hub", "POST", "scenarios/evening/play"],
    ["hub", "POST", "scenarios/evening/reset"],
    ["hub", "GET", "inbox"], // ?run=&limit= ride along
    ["hub", "POST", "inbox/9f3a0c1d2e4b5a6f/accept"],
    ["hub", "POST", "inbox/9f3a0c1d2e4b5a6f/decline"],
    ["hub", "POST", "oauth/google/start"],
    ["hub", "PUT", "connections/0123abcd/settings"],
    ["studio", "POST", "drafts"],
    ["studio", "POST", "drafts/a1b2c3d4/approve"],
    ["collector", "GET", "agents"],
    ["collector", "GET", "flows"],
    ["collector", "GET", "flows/3f2a9c1e-77aa-4c1d-9b1e-0a1b2c3d4e5f"],
    ["gateway", "GET", "devices"],
  ]) assert.ok(allowed(service!, method!, path!), `${method} ${service}/${path}`)
})

test("service-only, device and unknown calls are refused", () => {
  for (const [service, method, path] of [
    ["hub", "POST", "tokens/verify"], // agents and services only
    ["hub", "POST", "agents/diet/route"], // only the home's own conversation is routed
    ["hub", "POST", "agents"], // Studio registers, not the screens
    ["hub", "GET", "runtime/peers"],
    ["hub", "POST", "auth/login"], // only through app/api/auth, which keeps the token in a cookie
    ["hub", "GET", "agents/../tokens"],
    ["gateway", "POST", "api/services/input_boolean/turn_on"], // the screens command no device
    ["gateway", "POST", "api/services/input_select/select_option"],
    ["gateway", "POST", "api/services/input_number/set_value"],
    ["hub", "POST", "inbox"], // agents post messages with their own token
    ["hub", "GET", "turns/0123abcd-ef/cards"], // LG Home Agent's own, inside the cloud
    ["hub", "POST", "turns/0123abcd-ef/ask"],
    ["hub", "DELETE", "home/custom-agents/root"], // only agents attached to the home by their address
    ["hub", "PUT", "home/custom-agents"],
    ["hub", "GET", "home/custom-agents/custom-desktop/card"],
    ["hub", "GET", "inbox/9f3a0c1d"],
    ["hub", "DELETE", "inbox/9f3a0c1d"],
    ["hub", "POST", "inbox/9f3a0c1d/accept/again"],
    ["hub", "POST", "inbox/not-hex/accept"],
    ["hub", "POST", "inbox/../agents/root/accept"],
    ["hub", "POST", "inbox/9f3a0c1d/approve"],
    ["hub", "GET", "inbox/9f3a0c1d/accept"],
    ["hub", "POST", "scenarios/evening"],
    ["hub", "POST", "scenarios/evening/stop"],
    ["hub", "POST", "scenarios/morning/next"],
    ["hub", "GET", "scenarios/evening/next"],
    ["hub", "GET", "scenarios"],
    ["hub", "POST", "sim/reset"], // the scenario runner's own call to the agents
    ["hub", "POST", "oauth/google/callback"], // only Agent Cloud's own callback route, server to server
    ["hub", "GET", "oauth/google/callback"],
    ["hub", "GET", "oauth/google/start"],
    ["hub", "POST", "oauth/github/start"],
    ["hub", "PUT", "connections/0123abcd"],
    ["hub", "PUT", "connections/not-hex/settings"],
    ["hub", "GET", "connections/0123abcd/settings"],
    ["hub", "PUT", "agents/root"],
    ["studio", "PUT", "drafts/a1b2"],
    ["collector", "POST", "events"],
    ["studio", "DELETE", "drafts/a1b2"],
    ["openclaw", "GET", "agents"],
  ]) assert.equal(allowed(service!, method!, path!), false, `${method} ${service}/${path}`)
})

test("people use their session; only reads of the Collector and Gateway use a service token", () => {
  process.env.DASHBOARD_TOKEN = "d"
  assert.equal(SERVICES.hub!.session, true)
  assert.equal(SERVICES.studio!.session, true)
  assert.equal(SERVICES.hub!.token, undefined)
  assert.equal(SERVICES.collector!.token!(), "d")
  assert.equal(SERVICES.gateway!.token!(), "d")
})
