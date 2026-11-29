// Chat sessions in memory, per agent and person (the OpenAI `user` field): the last turns only, dropped
// after hours of silence, and a bounded number per agent. Never written to disk or logged.

export type Turn = { user: string; assistant: string };
export type HistoryMessage = { role: "user" | "assistant"; content: string };

type Session = { turns: Turn[]; at: number };

export class Sessions {
  maxTurns: number;
  idleMs: number;
  maxPerAgent: number;
  now: () => number;
  private byAgent = new Map<string, Map<string, Session>>(); // Map order = least recently used first

  constructor(o: { maxTurns?: number; idleMs?: number; maxPerAgent?: number; now?: () => number } = {}) {
    this.maxTurns = o.maxTurns ?? 12;
    this.idleMs = o.idleMs ?? 6 * 3600_000;
    this.maxPerAgent = o.maxPerAgent ?? 100;
    this.now = o.now ?? Date.now;
  }

  /** The kept turns as chat messages, oldest first ([] for a new or expired session). */
  history(agent: string, user: string): HistoryMessage[] {
    const sessions = this.byAgent.get(agent);
    const s = sessions?.get(user);
    if (!sessions || !s) return [];
    if (this.now() - s.at > this.idleMs) {
      sessions.delete(user);
      return [];
    }
    return s.turns.flatMap((t) => [{ role: "user" as const, content: t.user }, { role: "assistant" as const, content: t.assistant }]);
  }

  add(agent: string, user: string, turn: Turn) {
    const now = this.now();
    let sessions = this.byAgent.get(agent);
    if (!sessions) this.byAgent.set(agent, (sessions = new Map()));
    const s = sessions.get(user);
    const fresh = s && now - s.at <= this.idleMs ? s.turns : [];
    sessions.delete(user); // re-inserted below as the most recently used
    sessions.set(user, { turns: [...fresh, turn].slice(-this.maxTurns), at: now });
    for (const [key, other] of sessions) if (now - other.at > this.idleMs) sessions.delete(key);
    while (sessions.size > this.maxPerAgent) sessions.delete(sessions.keys().next().value!);
  }

  /** Forget an agent's sessions (it was disconnected). */
  clear(agent: string) {
    this.byAgent.delete(agent);
  }

  count(agent: string) {
    return this.byAgent.get(agent)?.size ?? 0;
  }
}
