// src/http.ts on a real ephemeral port: the Agent Card and the JSON-RPC answers (spec 2).
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { Readable } from "node:stream";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { BASE, a2aRoute, readBody } from "./http.ts";

const card = { name: "LG Home Agent", skills: [] };
const seen: { token?: string; data: Record<string, any> }[] = [];
const agent = {
  card,
  async inbound(token: string | undefined, data: Record<string, any>) {
    seen.push({ token, data });
    if (data.type === "boom") throw new Error("bug");
    if (data.type === "partial") return { accepted: false, reason_code: "PARTIAL", message: "some" };
    return token === "good" ? { accepted: true, reason_code: "OK", message: "done" } : { accepted: false, reason_code: "UNAUTHORIZED", message: "who" };
  },
};

let server: Server;
let url: string;
beforeAll(async () => {
  const route = a2aRoute(agent, { maxBody: 512 });
  server = createServer((req, res) => void route(req, res));
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  url = `http://127.0.0.1:${(server.address() as AddressInfo).port}${BASE}`;
});
afterAll(() => new Promise((r) => server.close(r)));

const rpc = async (body: unknown, headers: Record<string, string> = {}) => {
  const res = await fetch(`${url}/a2a/v1`, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
  return { status: res.status, body: (await res.json()) as any };
};
const message = (parts: unknown[], extra: Record<string, unknown> = {}) => ({
  jsonrpc: "2.0", id: 7, method: "SendMessage", params: { message: { messageId: "m", role: "ROLE_USER", parts, ...extra } },
});

describe("A2A over HTTP", () => {
  it("serves the Agent Card at the standard path and the older alias, 404 elsewhere", async () => {
    for (const p of ["/.well-known/agent-card.json", "/.well-known/agent.json"]) {
      const res = await fetch(url + p);
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual(card);
    }
    expect((await fetch(`${url}/nope`)).status).toBe(404);
    expect((await fetch(`${url}/a2a/v1`)).status).toBe(404); // GET on the endpoint
  });

  it("answers SendMessage with a Task: the bearer token decides, the contextId comes back", async () => {
    const ok = await rpc(message([{ text: "hi" }, { data: { type: "device.control" } }], { contextId: "ctx-1" }), { authorization: "Bearer good" });
    expect(ok.status).toBe(200);
    expect(ok.body.id).toBe(7);
    expect(ok.body.result.task).toMatchObject({ contextId: "ctx-1", status: { state: "TASK_STATE_COMPLETED" } });
    expect(ok.body.result.task.artifacts[0].parts[0].data).toEqual({ accepted: true, reason_code: "OK", message: "done" });
    expect(seen.at(-1)).toEqual({ token: "good", data: { type: "device.control" } });

    const no = await rpc(message([{ data: { type: "device.control" } }]), { authorization: "Bearer bad" });
    expect(no.body.result.task.status.state).toBe("TASK_STATE_REJECTED");
    expect(no.body.result.task.contextId).toEqual(expect.any(String));
    expect((await rpc(message([{ data: { type: "partial" } }]))).body.result.task.status.state).toBe("TASK_STATE_COMPLETED");
  });

  it("uses the JSON-RPC error codes of the spec", async () => {
    const code = async (body: unknown) => (await rpc(body)).body.error?.code;
    expect(await code("{not json")).toBe(-32700);
    expect(await code("[1, 2]")).toBe(-32600);
    expect(await code({ jsonrpc: "2.0", id: 1, method: "GetTask", params: { id: "t" } })).toBe(-32004); // no task store
    expect(await code({ jsonrpc: "2.0", id: 1, method: "message/send", params: {} })).toBe(-32601); // v0.3 names are not served
    expect(await code(message([{ text: "only text" }]))).toBe(-32602);
    expect(await code(message([{ data: { type: "boom" } }]))).toBe(-32603);
  });

  it("refuses a body over the limit with 413", async () => {
    const res = await rpc(message([{ data: { type: "x", pad: "y".repeat(2000) } }]));
    expect(res.status).toBe(413);
    expect(res.body.error.code).toBe(-32600);
  });
});

describe("readBody", () => {
  const stream = (...chunks: string[]) => Readable.from(chunks.map((c) => Buffer.from(c))) as any;
  it("reads up to the limit and gives null beyond it", async () => {
    expect(await readBody(stream("ab", "cd"), 4)).toBe("abcd");
    expect(await readBody(stream("ab", "cde"), 4)).toBeNull();
  });
});
