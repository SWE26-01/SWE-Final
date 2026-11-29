// Per-install settings an agent asks for (Hub agent `settings_schema`): what is still missing before
// connecting, and what the Hub says is saved. Secret values are never read back.
import type { SettingField, SettingsStatus } from "./types.ts"

/** One field's saved state as the Hub reports it: `{saved, email}`, or just true / "saved". */
export function fieldStatus(status: SettingsStatus | null | undefined, name: string): { saved: boolean; email: string | null } {
  const s = status?.[name]
  if (s === undefined || s === null || s === false || s === "" || s === "missing") return { saved: false, email: null }
  if (typeof s === "object") return { saved: s.saved !== false, email: typeof s.email === "string" && s.email ? s.email : null }
  return { saved: true, email: typeof s === "string" && s.includes("@") ? s : null }
}

/** Required settings not given yet: an empty text or secret, or a Google account not connected. */
export function missingSettings(schema: SettingField[] | null | undefined, values: Record<string, string>, status?: SettingsStatus | null): SettingField[] {
  return (schema ?? []).filter((f) => f.required && (f.type === "oauth" ? !fieldStatus(status, f.name).saved : !values[f.name]?.trim()))
}

/** The values typed in, without the empty ones (an empty secret keeps the saved one). */
export const typedSettings = (values: Record<string, string>) =>
  Object.fromEntries(Object.entries(values).filter(([, v]) => v.trim() !== "")) as Record<string, string>

/** The Hub's OAuth start answers a sign-in address; the page follows it only to Google's own sign-in page. */
export const isGoogleSignIn = (url: unknown): url is string => typeof url === "string" && url.startsWith("https://accounts.google.com/")
