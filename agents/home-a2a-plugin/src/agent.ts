// Agent runtime: inbound message handling, delegation, automation, subscriptions.
// SDK-free so it can be driven by the OpenClaw plugin entry (index.ts), the runner (agents/runner) or tests.
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { randomUUID } from "node:crypto";
import {
  type Action, type Decision, type Policy, type Role, type Rule, type ContextUpdate,
  ContextStore, Publisher, checkAction, checkPolicy, checkRequester, cleanAction, deny, firedRules, loggable, ok, policiesFor, route,
} from "./core.ts";
import { agentCard, cardInfo, fetchCard, send } from "./a2a.ts";
import { GatewayError, deviceClient } from "./devices.ts";
import { hubClient } from "./hub.ts";

export type Config = {
  agentId: string;
  name?: string; // Agent Card name (default: agentId)
  tools?: string[]; // only these tools are offered to the LLM (default: every tool of the role)
  role: Role;
  space?: string;
  subject?: string; // external: whose context this is
  publicUrl: string;
  peers: Record<string, string>; // agentId -> base URL
  tokens: Record<string, string>; // agentId -> bearer token. ponytail: one token per agent shared via env; per-pair tokens or mTLS if agents are mutually untrusted
  owned?: string[];
  provides?: string[];
  fieldAcl?: Record<string, string[]>;
  requestAcl?: Record<string, string[]>;
  subscribeTo?: Record<string, string[]>;
  policies?: Policy[];
  rules?: Rule[];
  energySaving?: Action[];
  token?: string; // this agent's own token when it is not in `tokens` (agents made in Studio: issued by the Hub)
  // SWE-Final services/. Empty = off.
  hubUrl?: string; // Agent Hub: Hub-issued tokens, connected peers, context ACL and device owners
  gatewayUrl?: string; // Device Gateway: the virtual home's devices; called with this agent's own token, it re-checks ownership
  collectorUrl?: string; // Event Collector: every log line is also POSTed here
  ttlSec?: number;
  logFile?: string;
};

type Result = Decision & Record<string, unknown>;
export type Agent = ReturnType<typeof createAgent>;

/** A request_id worth following (spec 3): a short string, else none. */
const requestId = (v: unknown) => (typeof v === "string" && v.length > 0 && v.length <= 128 ? v : undefined);

export function createAgent(cfg: Config, logger: { info(m: string): void; warn(m: string): void } = console) {
  const owned = cfg.owned ?? [];
  const myToken = cfg.token || cfg.tokens[cfg.agentId];
  const hubUrl = cfg.hubUrl?.replace(/\/+$/, "");
  const hub = hubUrl ? hubClient(hubUrl, myToken) : null;
  const gatewayUrl = cfg.gatewayUrl?.replace(/\/+$/, "");
  const collectorUrl = cfg.collectorUrl?.replace(/\/+$/, "");
  const devices = gatewayUrl ? deviceClient(gatewayUrl, myToken, owned) : null;
  const store = new ContextStore();
  const pub = new Publisher(cfg.agentId, cfg.subject ?? "user1", cfg.provides ?? [], cfg.fieldAcl ?? {});
  const ownership: Record<string, string> = {}; // device -> owning agent (home only, filled from Agent Cards)
  const rooms = new Set<string>();
  const byToken = new Map(Object.entries(cfg.tokens).map(([id, t]) => [t, id]));

  const log = (e: Record<string, unknown>) => {
    const line = { ts: new Date().toISOString(), agent: cfg.agentId, ...e };
    logger.info(`[a2a] ${JSON.stringify(line)}`);
    if (collectorUrl)
      void fetch(`${collectorUrl}/events`, {
        method: "POST",
        headers: { authorization: `Bearer ${myToken}`, "content-type": "application/json" },
        body: JSON.stringify(line),
        signal: AbortSignal.timeout(2000),
      }).catch(() => {}); // the Collector being down must never break the agent
    if (!cfg.logFile) return;
    try {
      mkdirSync(dirname(cfg.logFile), { recursive: true });
      appendFileSync(cfg.logFile, JSON.stringify(line) + "\n");
    } catch (err) {
      logger.warn(`[a2a] log write failed: ${err}`);
    }
  };

  /** Connected peers from the Hub ({} when there is no Hub or it is down). */
  const hubRequests = new Map<string, string[]>(); // Hub-connected agent -> devices it may ask about
  const hubPeers = async (): Promise<Record<string, string>> => (hub ? hub.peers().catch(() => ({})) : {});

  /** The Hub's context ACL for this agent, merged into the static `fieldAcl`. */
  async function syncAcl() {
    if (hub) pub.extraAcl = await hub.acl(cfg.agentId).catch(() => pub.extraAcl);
  }

  async function call(peer: string, data: Record<string, unknown>): Promise<any> {
    const url = cfg.peers[peer] ?? (await hubPeers())[peer];
    if (!url) return deny("UNKNOWN_PEER", `no URL for ${peer}`);
    const action = data.action === undefined ? undefined : loggable(data.action);
    log({ dir: "out", to: peer, type: data.type, request_id: data.request_id, action, fields: data.fields });
    try {
      const r = await send(url, myToken, { requester: cfg.agentId, ...data });
      log({ dir: "out-result", to: peer, type: data.type, request_id: data.request_id, accepted: r?.accepted, reason_code: r?.reason_code });
      return r;
    } catch (err) {
      // What failed to arrive, so a dashboard can name it without the matching `out` line.
      log({ dir: "out-error", to: peer, type: data.type, request_id: data.request_id, action, fields: data.fields, error: String(err) });
      return deny("PEER_UNREACHABLE", `${peer}: ${err}`);
    }
  }

  /** Home: learn device ownership from the room agents' Agent Cards (Agent Discovery), all cards at once. */
  async function discover() {
    if (cfg.role !== "home") return;
    const peers = Object.entries({ ...(await hubPeers()), ...cfg.peers }).filter(([id]) => id !== cfg.agentId);
    await Promise.all(
      peers.map(async ([id, url]) => {
        try {
          const p = cardInfo(await fetchCard(url));
          if (p.role !== "room") return;
          rooms.add(id);
          for (const d of p.owned_devices) ownership[d] = id;
        } catch {
          /* peer down; retried on next control request */
        }
      }),
    );
  }

  async function local(action: Action, request_id?: string): Promise<Result> {
    const r = await execute(action);
    log({ dir: "exec", request_id, action, accepted: r.accepted, reason_code: r.reason_code, message: r.message });
    return r;
  }

  async function execute(action: Action): Promise<Result> {
    if (!devices) return deny("NOT_OWNER", `${cfg.agentId} owns no devices`);
    try {
      // Policies may look at any device; read only the states the ones about this device need.
      const relevant = policiesFor(action.device, cfg.policies ?? []);
      const entities = [...new Set(relevant.map((p) => p.when.entity))];
      const states = Object.fromEntries(await Promise.all(entities.map(async (e) => [e, await devices.state(e)])));
      const violation = checkPolicy(action, relevant, states);
      if (violation) return { ...violation, device: action.device };
      await devices.apply(action);
      return { ...ok(`${action.command} ${action.device}${action.value !== undefined ? `=${action.value}` : ""}`), device: action.device };
    } catch (err) {
      // The Gateway refused the value (e.g. a number out of range): the request was wrong, not the device.
      const code = err instanceof GatewayError && err.status === 400 ? "BAD_REQUEST" : "EXECUTION_FAILED";
      return { ...deny(code, String(err)), device: action.device };
    }
  }

  const aggregate = (results: Result[], message: string): Result => ({
    accepted: results.length > 0 && results.every((r) => r.accepted),
    reason_code: results.every((r) => r.accepted) ? "OK" : "PARTIAL",
    message,
    results,
  });

  /** Per-room requests get child ids `<request_id>/<room>`, so the whole job can be traced as one request. */
  async function energySavingAll(onBehalfOf?: string, request_id: string = randomUUID()): Promise<Result> {
    if (!rooms.size) await discover();
    const mine = await Promise.all((cfg.energySaving ?? []).map((a) => local(a, request_id)));
    const remote = await Promise.all(
      [...rooms].map(async (room) => ({
        room,
        ...(await call(room, { type: "device.control", request_id: `${request_id}/${room}`, target: room, on_behalf_of: onBehalfOf, action: { command: "ENERGY_SAVING" }, reason_code: "ENERGY_SAVING" })),
      })),
    );
    return aggregate([...mine.map((r) => ({ room: cfg.agentId, ...r })), ...remote], "home energy saving");
  }

  /** Execute or delegate. requester === self means the call came from our own rules/LLM. */
  async function control(raw: Action, requester = cfg.agentId, request_id: string = randomUUID()): Promise<Result> {
    const bad = checkAction(raw); // before any delegation (spec 4.4)
    if (bad) return bad;
    const action = cleanAction(raw);
    if (action.command === "ENERGY_SAVING") {
      if (cfg.role === "home") return energySavingAll(requester, request_id);
      return aggregate(await Promise.all((cfg.energySaving ?? []).map((a) => local(a, request_id))), `${cfg.agentId} energy saving`);
    }
    const device = action.device!;
    let owner: string | null | undefined;
    if (cfg.role === "home" && hub) {
      // The Hub knows who is connected as the owner now, even of this agent's own devices
      // (the user may have handed one to a Studio agent).
      const now = await hub.ownership().catch(() => undefined);
      if (now && device in now) {
        if (!now[device]) return deny("NOT_OWNER", `${device} has no connected owner`);
        owner = now[device] === cfg.agentId ? "self" : now[device];
      }
    }
    if (owner === undefined) {
      // No Hub, the Hub is down or does not know the device: this agent's own list, then the Agent Cards.
      if (cfg.role === "home" && !ownership[device] && !owned.includes(device)) await discover();
      owner = route(device, owned, ownership);
    }
    if (owner === "self") return local(action, request_id);
    if (owner && cfg.role === "home") {
      const r = await call(owner, { type: "device.control", request_id, target: owner, on_behalf_of: requester, action });
      return { ...r, delegated_to: owner };
    }
    return deny("NOT_OWNER", `${cfg.agentId} does not own ${device}`);
  }

  async function runRules(data: Record<string, unknown>) {
    for (const rule of firedRules(cfg.rules ?? [], data)) {
      for (const a of rule.actions) {
        const request_id = randomUUID(); // one id for the rule and everything it triggers
        const r = "macro" in a ? await energySavingAll(undefined, request_id) : await control(a, cfg.agentId, request_id);
        log({ dir: "rule", request_id, rule: `${rule.field}=${JSON.stringify(rule.equals)}`, action: a, accepted: r.accepted, reason_code: r.reason_code, message: r.message });
      }
    }
  }

  /** Inbound DataPart from an authenticated peer. A request_id the request carried comes back in the result. */
  async function handle(requester: string, data: Record<string, any>): Promise<Result> {
    const rid = requestId(data.request_id);
    const r = await answer(requester, data, rid);
    return rid && r.request_id === undefined ? { request_id: rid, ...r } : r;
  }

  async function answer(requester: string, data: Record<string, any>, rid: string | undefined): Promise<Result> {
    if (data.requester && data.requester !== requester) return deny("UNAUTHORIZED", "requester does not match credentials");
    switch (data.type) {
      case "context.subscribe": {
        await syncAcl();
        const r = pub.subscribe(requester, data.fields ?? []);
        return { accepted: r.granted.length > 0, reason_code: r.reason_code, message: `granted ${r.granted.join(",") || "nothing"}`, granted_fields: r.granted, denied_fields: r.denied };
      }
      case "context.unsubscribe":
        pub.subs.delete(requester);
        return ok("unsubscribed");
      case "context.query": {
        await syncAcl();
        const r = pub.query(requester, data.fields ?? []);
        return { accepted: r.granted.length > 0, message: "context snapshot", ...r };
      }
      case "context.update": {
        const u = data as ContextUpdate;
        if (u.source !== requester) return deny("UNAUTHORIZED", "source does not match credentials");
        const r = store.accept(u);
        if (r.accepted) void runRules(u.data);
        return r;
      }
      case "device.control": {
        const action = (data.action && typeof data.action === "object" ? data.action : {}) as Action;
        // The static ACL, plus what the user approved in the Hub for a connected agent (request:<device>).
        // Only Home takes those grants: they let an agent ask Home, not the device's owner directly.
        const granted = cfg.role === "home" ? hubRequests.get(requester) ?? [] : [];
        const allowedFor = { ...(cfg.requestAcl ?? {}), [requester]: [...(cfg.requestAcl?.[requester] ?? []), ...granted] };
        const acl = checkRequester(requester, action, allowedFor);
        if (acl) return { request_id: rid, ...acl };
        return { request_id: rid, ...(await control(action, requester, rid)) };
      }
      default:
        return deny("BAD_REQUEST", "unknown type");
    }
  }

  /** Who sent this: a peer from `tokens`, else an agent the user connected in the Hub. */
  async function identify(token: string | undefined): Promise<string | undefined> {
    if (!token) return undefined;
    const known = byToken.get(token);
    if (known || !hub) return known;
    const id = await hub.verify(token).catch(() => undefined);
    if (id) hubRequests.set(id, await hub.requests(token).catch(() => []));
    return id;
  }

  async function inbound(token: string | undefined, data: Record<string, any>): Promise<Result> {
    const requester = await identify(token);
    const r = requester ? await handle(requester, data) : deny("UNAUTHORIZED", "unknown bearer token");
    const action = data.action === undefined ? undefined : loggable(data.action); // never a value that failed checkAction
    log({ dir: "in", from: requester ?? "?", type: data.type, request_id: requestId(data.request_id), on_behalf_of: data.on_behalf_of, action, fields: data.fields, accepted: r.accepted, reason_code: r.reason_code, message: r.message });
    return r;
  }

  /** Context updates for the subscribers; `request_id` ties them to the request that caused them. */
  async function publish(changes: Record<string, unknown>, request_id?: string) {
    await syncAcl(); // a context permission the user revoked in the Hub stops here
    const updates = pub.publish(changes, cfg.ttlSec ?? 3600, Date.now(), request_id);
    const sent = await Promise.all(Object.entries(updates).map(async ([to, u]) => ({ to, ...(await call(to, u)) })));
    return { sequence: pub.sequence, expires_at: pub.expires_at, delivered: sent };
  }

  /** Subscribe to configured external peers, retrying until each accepts (peers may start later). */
  function startSubscriptions(): () => void {
    const pending = new Map(Object.entries(cfg.subscribeTo ?? {}));
    const tick = async () => {
      for (const [peer, fields] of pending) {
        const r = await call(peer, { type: "context.subscribe", subject: cfg.subject ?? "user1", fields });
        if (r?.reason_code !== "PEER_UNREACHABLE") pending.delete(peer);
      }
      if (!pending.size) clearInterval(timer);
    };
    // ponytail: subscriptions live in the publisher's memory; a restarted external agent forgets them until this agent restarts too.
    const timer = setInterval(tick, 5000);
    void tick();
    void discover();
    return () => clearInterval(timer);
  }

  async function status() {
    const states: Record<string, string> = {};
    if (devices) await Promise.all(owned.map(async (d) => void (states[d] = await devices.state(d).catch((e) => `error: ${e}`))));
    // A copy, never live references: OpenClaw freezes tool results, and a frozen pub.state / store.fields /
    // ownership would make every later publish, context update or discovery throw.
    return structuredClone({
      agentId: cfg.agentId, role: cfg.role, space: cfg.space, devices: states,
      context: store.fields,
      published: cfg.role === "external" ? { sequence: pub.sequence, expires_at: pub.expires_at, state: pub.state, subscribers: Object.fromEntries(pub.subs) } : undefined,
      known_ownership: cfg.role === "home" ? ownership : undefined,
    });
  }

  const card = agentCard({ agentId: cfg.agentId, name: cfg.name, role: cfg.role, space: cfg.space, publicUrl: cfg.publicUrl, owned, provides: cfg.provides ?? [] });

  return { card, inbound, control, publish, status, call, energySavingAll, startSubscriptions };
}
