// LG Home Agent's door tools (orchestrate.ts): they read the cards and ask an agent through the Hub's turn of the
// person's message, with LG Home Agent's own token, and do nothing outside a turn.
import assert from "node:assert/strict";
import { after, before, describe, test } from "node:test";
import { createChat } from "./chat.ts";
import { CustomAgents } from "./custom.ts";
import { fakeService } from "./fixtures.ts";
import { ASK_TOOL, CARDS_TOOL, checkAskArgs, orchestrationTools } from "./orchestrate.ts";

const TOKEN = "t-root";
let hub: Awaited<ReturnType<typeof fakeService>>;
let llm: Awaited<ReturnType<typeof fakeService>>;
before(async () => {
  hub = await fakeService(({ method, path, auth, body }) => {
    if (auth !== `Bearer ${TOKEN}`) return { status: 401, body: { detail: { message: "no" } } };
    if (method === "GET" && path === "/turns/turn-1234/cards") return { body: { agents: [{ id: "health", name: "건강 에이전트" }] } };
    if (method === "POST" && path === "/turns/turn-1234/ask") return { body: { agent_id: body.agent_id, answered: true, home: [] } };
    return { status: 404, body: { detail: { message: "없는 턴이에요" } } };
  });
  let round = 0;
  llm = await fakeService(() => {
    round += 1;
    const call = (name: string, args: object) => ({ id: `c${round}`, type: "function", function: { name, arguments: JSON.stringify(args) } });
    if (round === 1) return { body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [call(CARDS_TOOL, {})] } }] } };
    if (round === 2) return { body: { choices: [{ message: { role: "assistant", content: null, tool_calls: [call(ASK_TOOL, { agent: "health", request: "수면 환경 맞춰 줘" })] } }] } };
    return { body: { choices: [{ message: { role: "assistant", content: "침실을 맞췄어요" } }] } };
  });
});
after(async () => {
  await hub.close();
  await llm.close();
});

describe("LG Home Agent's door tools", () => {
  const tools = () => orchestrationTools({ hubUrl: hub.url, token: TOKEN });

  test("read the cards and ask an agent in the person's turn", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    const [status, out] = await chat.turn(
      { id: "root", guide: "# LG Home Agent", model: "m", tools: tools(), check: (t, a) => (t.name === ASK_TOOL ? checkAskArgs(a) : []) },
      { messages: [{ role: "user", content: "내 상태 보고 수면 환경 맞춰 줘" }], turn: "turn-1234" },
    );
    assert.equal(status, 200);
    assert.deepEqual(out, { reply: "침실을 맞췄어요" });
    assert.deepEqual(hub.calls.map((c) => `${c.method} ${c.path}`), ["GET /turns/turn-1234/cards", "POST /turns/turn-1234/ask"]);
    assert.deepEqual(hub.calls[1].body, { agent_id: "health", request: "수면 환경 맞춰 줘", for_person: false });
  });

  test("do nothing outside a turn, and check the agent id", async () => {
    const [cards, ask] = tools();
    assert.match(String(((await cards.run({})) as any).error), /only while answering/);
    assert.match(String(((await ask.run({ agent: "health", request: "x" })) as any).error), /only while answering/);
    assert.equal(checkAskArgs({ agent: "../etc", request: "x" }).length, 1);
    assert.equal(checkAskArgs({ agent: "health", request: "" }).length, 1);
  });
});

describe("agents attached to the home", () => {
  test("are on LG Home Agent's list, and it asks them itself (not through the Hub)", async () => {
    const desk = await fakeService(({ method, path, body }) => {
      if (method === "GET" && path === "/.well-known/agent-card.json")
        return { body: { name: "Desktop", supportedInterfaces: [{ url: `${desk.url}/a2a/v1`, protocolBinding: "JSONRPC", protocolVersion: "1.0" }], skills: [{ name: "PC 상태" }] } };
      if (method === "POST" && path === "/a2a/v1") return { body: { jsonrpc: "2.0", id: body.id, result: { message: { role: "ROLE_AGENT", parts: [{ text: "지금 PC를 쓰는 중이에요" }] } } } };
      return { status: 404 };
    });
    try {
      const custom = new CustomAgents(null, { resolve: async () => [{ address: "127.0.0.1" }] });
      const attached = await custom.attach(desk.url);
      const [cards, ask] = orchestrationTools({ hubUrl: hub.url, token: TOKEN, custom });
      const listed: any = await cards.run({}, { turn: "turn-1234" });
      assert.deepEqual(listed.agents.map((a: any) => [a.id, a.attached ?? "hub"]), [["health", "hub"], [attached.id, "home"]]);
      const throughHub = hub.calls.filter((c) => c.path.endsWith("/ask")).length;
      const out: any = await ask.run({ agent: attached.id, request: "지금 PC 쓰는 중이야?" }, { turn: "turn-1234" });
      assert.equal(out.answered, true);
      assert.equal(out.reply, "지금 PC를 쓰는 중이에요");
      assert.equal(out.attached, "home");
      assert.equal(hub.calls.filter((c) => c.path.endsWith("/ask")).length, throughHub);
      assert.deepEqual(await ask.run({ agent: attached.id, request: "x" }), { error: "this tool works only while answering a person's message in the phone chat" });
    } finally {
      await desk.close();
    }
  });
});

describe("asking for the person's own records", () => {
  test("for_person goes to the Hub, and a wrong one is refused before anything is sent", async () => {
    const [, ask] = orchestrationTools({ hubUrl: hub.url, token: TOKEN });
    await ask.run({ agent: "health", request: "내 혈당 기록 보여줘", for_person: true }, { turn: "turn-1234" });
    assert.deepEqual(hub.calls.at(-1)!.body, { agent_id: "health", request: "내 혈당 기록 보여줘", for_person: true });
    assert.deepEqual(checkAskArgs({ agent: "health", request: "x", for_person: "yes" }), ["/for_person must be true or false"]);
  });
});
