// Device Gateway client (services/gateway): the virtual home's devices, hard-limited to the entities
// this agent owns. The Gateway answers like the Home Assistant REST API and checks ownership again
// with this agent's own token, so a bug here still cannot move another room's device.
import type { Action } from "./core.ts";

/** A Gateway answer other than 2xx. 400 means the Gateway refused the value (BAD_REQUEST). */
export class GatewayError extends Error {
  status: number;

  constructor(path: string, status: number) {
    super(`Gateway ${path}: HTTP ${status}`);
    this.status = status;
  }
}

/** The Gateway service and data for a checked action (core.checkAction), or null if there is none. */
export function serviceFor({ device, command, value }: Action): { domain: string; service: string; data: Record<string, unknown> } | null {
  if (!device) return null;
  const domain = device.split(".")[0];
  if (domain === "input_boolean" && (command === "TURN_ON" || command === "TURN_OFF"))
    return { domain, service: command === "TURN_ON" ? "turn_on" : "turn_off", data: {} };
  if (command !== "SET") return null;
  if (domain === "input_select") return { domain, service: "select_option", data: { option: String(value) } };
  if (domain === "input_number") return { domain, service: "set_value", data: { value: Number(value) } };
  return null;
}

export function deviceClient(url: string, token: string, owned: string[]) {
  const req = async (path: string, body?: unknown) => {
    const res = await fetch(`${url}/api/${path}`, {
      method: body ? "POST" : "GET",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) throw new GatewayError(path, res.status);
    return res.json();
  };

  return {
    /** Reads any device state (policies may depend on devices this agent doesn't own). */
    async state(entity: string): Promise<string> {
      return ((await req(`states/${entity}`)) as any).state;
    },

    async apply(action: Action) {
      const { device, command } = action;
      if (!device || !owned.includes(device)) throw new Error(`refusing to control non-owned entity ${device}`);
      const call = serviceFor(action);
      if (!call) throw new Error(`unsupported ${command} for ${device}`);
      await req(`services/${call.domain}/${call.service}`, { entity_id: device, ...call.data });
    },
  };
}
