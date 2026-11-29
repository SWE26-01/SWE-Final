// Per-install settings of a Studio agent. The agent declares them (agent.json `settings`), the Hub sends
// the person's values on connect (POST /launch) or later (PUT /agents/<id>/settings):
//   text    a plain preference; its value may go into the system prompt as "사용자 설정"
//   secret  a key or password; it reaches tools only, never a prompt
//   oauth   a login the Hub holds (provider "google"): no value here; tools ask the Hub for a short-lived
//           access token, so this runner never sees refresh tokens or client secrets. Its `scopes` (read-only
//           Google scopes; none: the calendar) decide its tools (google.ts)
// Values are never logged and never echoed in an error. They are kept in memory and, for recovery after a
// restart, in $AGENT_HOME/state/<id>/settings.json (mode 600) like the agent's token.
import { chmodSync, existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { GOOGLE_SCOPES } from "./google.ts";

export type SettingType = "text" | "secret" | "oauth";
export type SettingDecl = { name: string; type: SettingType; label?: string; provider?: string; scopes?: string[] };
export type Settings = Record<string, string>;

export const SETTING_NAME = /^[a-z][a-z0-9_]{0,31}$/;
const TYPES: SettingType[] = ["text", "secret", "oauth"];
const PROVIDERS = ["google"];
const VALUE_MAX = 2000; // characters of one value
const MAX_SETTINGS = 10;

/** What is wrong with an agent.json `settings` list, or null. */
export function checkDecls(raw: unknown): string | null {
  if (raw === undefined) return null;
  if (!Array.isArray(raw) || raw.length > MAX_SETTINGS) return `settings must be a list of at most ${MAX_SETTINGS}`;
  const names = new Set<string>();
  for (const d of raw) {
    if (!d || typeof d !== "object" || !SETTING_NAME.test(String(d.name)) || names.has(d.name)) return "each setting needs a unique name (a-z, 0-9, _)";
    names.add(d.name);
    if (!TYPES.includes(d.type)) return `setting ${d.name}: type must be ${TYPES.join(", ")}`;
    if (d.type === "oauth" && !PROVIDERS.includes(d.provider)) return `setting ${d.name}: oauth needs provider ${PROVIDERS.join(", ")}`;
    if (d.label !== undefined && (typeof d.label !== "string" || d.label.length > 80)) return `setting ${d.name}: label must be short text`;
    if (d.scopes !== undefined) {
      if (d.type !== "oauth" || d.provider !== "google") return `setting ${d.name}: only a Google login has scopes`;
      const scopes: unknown[] = Array.isArray(d.scopes) ? d.scopes : [];
      if (!scopes.length || new Set(scopes).size !== scopes.length || scopes.some((s) => !GOOGLE_SCOPES.includes(s as string)))
        return `setting ${d.name}: scopes must be read-only Google scopes, each once (${GOOGLE_SCOPES.join(", ")})`;
    }
  }
  return null;
}

/** The person's values, checked against the declaration. Throws an Error that never contains a value. */
export function checkValues(decls: SettingDecl[], values: unknown): Settings {
  if (values === undefined || values === null) return {};
  if (typeof values !== "object" || Array.isArray(values)) throw new Error("settings must map setting names to values");
  const out: Settings = {};
  for (const [name, value] of Object.entries(values as Record<string, unknown>)) {
    const decl = decls.find((d) => d.name === name);
    if (!decl) throw new Error(`unknown setting ${SETTING_NAME.test(name) ? name : "(invalid name)"}`);
    if (decl.type === "oauth") continue; // the Hub keeps that login; nothing to store here
    if (typeof value !== "string" || value.length > VALUE_MAX) throw new Error(`setting ${name} must be text of at most ${VALUE_MAX} characters`);
    out[name] = value;
  }
  return out;
}

/** Card tag hints (skills[].tags): setting:<name>:<type>[:<provider>]. */
export const settingTags = (decls: SettingDecl[] = []) => decls.map((d) => `setting:${d.name}:${d.type}${d.provider ? `:${d.provider}` : ""}`);

/** The text settings as a system prompt section ("" when there are none). Secrets never go here. */
export function settingsPrompt(decls: SettingDecl[] = [], values: Settings): string {
  const lines = decls
    .filter((d) => d.type === "text" && typeof values[d.name] === "string" && values[d.name].trim())
    .map((d) => `- ${d.label ? `${d.label} (${d.name})` : d.name}: ${values[d.name].replace(/\s+/g, " ").trim()}`);
  return lines.length ? `## 사용자 설정\n${lines.join("\n")}` : "";
}

export function saveSettings(file: string, values: Settings) {
  if (!Object.keys(values).length) return void rmSync(file, { force: true });
  writeFileSync(file, JSON.stringify(values), { mode: 0o600 });
  chmodSync(file, 0o600);
}

export function loadSettings(file: string): Settings {
  if (!existsSync(file)) return {};
  try {
    const v = JSON.parse(readFileSync(file, "utf8"));
    return v && typeof v === "object" && !Array.isArray(v) ? v : {};
  } catch {
    return {};
  }
}
