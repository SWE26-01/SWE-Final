// A2A v1.0 over HTTP for one agent (spec/home-a2a.md 1-2): the Agent Card and the JSON-RPC endpoint.
// Plain node:http, so the OpenClaw plugin entry (../index.ts) and the runner (../../runner) serve the
// same thing. Bearer tokens are checked per message in agent.inbound, not here.
//   GET  <base>/.well-known/agent-card.json   (and the older alias agent.json)
//   POST <base>/a2a/v1   SendMessage with one DataPart; GetTask -32004 (no task store), other
//                        methods -32601, no DataPart -32602, unparsable JSON -32700
import type { IncomingMessage, ServerResponse } from "node:http";
import { readData, rpcError, taskResult } from "./a2a.ts";

export const BASE = "/plugins/a2a";
export const MAX_BODY = 1 << 20; // bytes of one JSON-RPC request

export type A2AAgent = {
  card: unknown;
  inbound(token: string | undefined, data: Record<string, any>): Promise<{ accepted: boolean; reason_code: string } & Record<string, unknown>>;
};

/** The request body as text, or null when it is larger than `limit` bytes (reading stops there). */
export function readBody(req: IncomingMessage, limit = MAX_BODY): Promise<string | null> {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks: Buffer[] = [];
    const onData = (chunk: Buffer) => {
      size += chunk.length;
      if (size > limit) {
        req.off("data", onData);
        req.pause();
        return resolve(null);
      }
      chunks.push(chunk);
    };
    req.on("data", onData);
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

export function sendJson(res: ServerResponse, status: number, body: unknown, headers: Record<string, string> = {}): true {
  res.writeHead(status, { "content-type": "application/json", ...headers });
  res.end(JSON.stringify(body));
  return true;
}

/** The handler for every path under `base`; it always answers (404 for other paths) and returns true. */
export function a2aRoute(agent: A2AAgent, { base = BASE, maxBody = MAX_BODY } = {}) {
  const cards = new Set([`${base}/.well-known/agent-card.json`, `${base}/.well-known/agent.json`]);
  const endpoint = `${base}/a2a/v1`;

  return async function handle(req: IncomingMessage, res: ServerResponse): Promise<true> {
    const path = (req.url ?? "").split("?")[0];
    if (req.method === "GET" && cards.has(path)) return sendJson(res, 200, agent.card);
    if (req.method !== "POST" || path !== endpoint) return sendJson(res, 404, { error: "not found" });

    let text: string | null;
    try {
      text = await readBody(req, maxBody);
    } catch {
      return sendJson(res, 400, rpcError(null, -32700, "parse error"));
    }
    // Stop reading and close: the rest of an oversized body is never buffered.
    if (text === null) return sendJson(res, 413, rpcError(null, -32600, "request too large"), { connection: "close" });
    let rpc: any;
    try {
      rpc = JSON.parse(text);
    } catch {
      return sendJson(res, 200, rpcError(null, -32700, "parse error"));
    }
    if (!rpc || typeof rpc !== "object" || Array.isArray(rpc)) return sendJson(res, 200, rpcError(null, -32600, "invalid request"));
    if (rpc.method !== "SendMessage")
      return sendJson(res, 200, rpcError(rpc.id, rpc.method === "GetTask" ? -32004 : -32601, `unsupported method ${String(rpc.method).slice(0, 40)}`));
    const data = readData(rpc.params);
    if (!data) return sendJson(res, 200, rpcError(rpc.id, -32602, "a request needs a DataPart"));

    const token = req.headers.authorization?.replace(/^Bearer\s+/i, "");
    const contextId = typeof rpc.params?.message?.contextId === "string" ? rpc.params.message.contextId : undefined;
    try {
      const result = await agent.inbound(token, data);
      // PARTIAL = some sub-actions ran, so the task completed; per-device verdicts live in result.results.
      const completed = result.accepted || result.reason_code === "PARTIAL";
      return sendJson(res, 200, taskResult(rpc.id, contextId, result, completed));
    } catch {
      return sendJson(res, 200, rpcError(rpc.id, -32603, "internal error"));
    }
  };
}
