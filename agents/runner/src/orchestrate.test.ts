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
    // no pass from this Hub (404): the Hub carries the ask
    assert.deepEqual(hub.calls.map((c) => `${c.method} ${c.path}`), ["GET /turns/turn-1234/cards", "POST /turns/turn-1234/pass", "POST /turns/turn-1234/ask"]);
    assert.deepEqual(hub.calls[2].body, { agent_id: "health", request: "수면 환경 맞춰 줘", for_person: false });
  });

  test("do nothing outside a turn, and check the agent id", async () => {
    const [cards, ask] = tools();
    assert.match(String(((await cards.run({})) as any).error), /only while answering/);
    assert.match(String(((await ask.run({ agent: "health", request: "x" })) as any).error), /only while answering/);
    assert.equal(checkAskArgs({ agent: "../etc", request: "x" }).length, 1);
    assert.equal(checkAskArgs({ agent: "health", request: "" }).length, 1);
  });
});

describe("a cloud agent LG Home Agent asks itself", () => {
  const PASS = "turn.pass-for-diet";
  const task = (state: string, id = "task-1") => ({
    id,
    contextId: "ctx-1",
    status: { state, ...(state === "TASK_STATE_COMPLETED" ? { message: { role: "ROLE_AGENT", parts: [{ text: "단백질 위주로 드세요" }] } } : {}) },
    ...(state === "TASK_STATE_COMPLETED"
      ? {
          artifacts: [
            {
              artifactId: "a2a-result",
              parts: [
                { text: "단백질 위주로 드세요" },
                { data: { accepted: true, trace: [{ from: "diet", to: "health", kind: "a2a", label: "context.query glucose_trend" }], home: [{ device: "input_select.living_announcement", command: "SET", value: "meal_warning", accepted: true, reason_code: "OK" }] } },
              ],
            },
          ],
        }
      : {}),
  });

  async function setup(agent: (call: any) => any) {
    const diet = await fakeService(agent);
    const hub = await fakeService(({ method, path, auth, body }) => {
      if (auth !== `Bearer ${TOKEN}`) return { status: 401 };
      if (method === "POST" && path === "/turns/turn-5678/pass")
        return { body: { agent_id: body.agent_id, agent_name: "식단 에이전트", direct: true, url: `${diet.url}/a2a/v1`, token: PASS } };
      if (method === "POST" && path === "/turns/turn-5678/answered")
        return { body: { agent_id: body.agent_id, answered: body.answered, home: body.answered ? [{ change: "거실 안내 방송 meal_warning", done: true }] : [] } };
      return { status: 404, body: { detail: { message: "없는 턴이에요" } } };
    });
    return { diet, hub, close: async () => { await diet.close(); await hub.close(); } };
  }

  test("sends the A2A message itself with the Hub's pass, and tells the Hub what came of it", async () => {
    let polls = 0;
    const s = await setup(({ path, auth, body }) => {
      if (path !== "/a2a/v1" || auth !== `Bearer ${PASS}`) return { status: 401 };
      if (body.method === "SendMessage") return { body: { jsonrpc: "2.0", id: body.id, result: { task: task("TASK_STATE_WORKING") } } };
      polls += 1;
      return { body: { jsonrpc: "2.0", id: body.id, result: task(polls < 2 ? "TASK_STATE_WORKING" : "TASK_STATE_COMPLETED") } };
    });
    try {
      const [, ask] = orchestrationTools({ hubUrl: s.hub.url, token: TOKEN });
      const photo = "data:image/jpeg;base64,AAAA";
      const out: any = await ask.run({ agent: "diet", request: "저녁 뭐 먹을까?" }, { turn: "turn-5678", images: [photo] });
      assert.equal(out.answered, true);
      assert.equal(out.reply, "단백질 위주로 드세요");
      assert.deepEqual(out.home, [{ change: "거실 안내 방송 meal_warning", done: true }]);
      const sent = s.diet.calls[0].body;
      assert.equal(sent.method, "SendMessage");
      assert.deepEqual(sent.params.message.metadata, { audience: "home" });
      assert.deepEqual(sent.params.message.parts, [{ text: "저녁 뭐 먹을까?" }, { raw: "AAAA", mediaType: "image/jpeg", filename: "photo-1.jpg" }]);
      assert.deepEqual(s.diet.calls.slice(1).map((c) => c.body.method), ["GetTask", "GetTask"]);
      assert.ok(s.diet.calls.every((c) => c.auth === `Bearer ${PASS}`)); // never LG Home Agent's own token
      const told = s.hub.calls.find((c) => c.path.endsWith("/answered"))!.body;
      assert.deepEqual(told.trace, [{ from: "diet", to: "health", kind: "a2a", label: "context.query glucose_trend" }]);
      assert.equal(told.home[0].device, "input_select.living_announcement");
      assert.equal(JSON.stringify(told).includes("단백질"), false); // the answer stays with LG Home Agent
      assert.equal(s.hub.calls.some((c) => c.path.endsWith("/ask")), false);
    } finally {
      await s.close();
    }
  });

  test("an agent that does not answer: answered false, and the Hub is told", async () => {
    const s = await setup(() => ({ status: 503 }));
    try {
      const [, ask] = orchestrationTools({ hubUrl: s.hub.url, token: TOKEN });
      const out: any = await ask.run({ agent: "diet", request: "저녁 뭐 먹을까?" }, { turn: "turn-5678" });
      assert.equal(out.answered, false);
      assert.match(out.reason, /식단 에이전트이\(가\) 답하지 못했어요/);
      assert.deepEqual(s.hub.calls.find((c) => c.path.endsWith("/answered"))!.body, { agent_id: "diet", answered: false });
    } finally {
      await s.close();
    }
  });

  test("the person's own records (for_person) go through the Hub, never to LG Home Agent", async () => {
    const s = await setup(() => ({ status: 500 }));
    try {
      const [, ask] = orchestrationTools({ hubUrl: s.hub.url, token: TOKEN });
      await ask.run({ agent: "diet", request: "내 식사 기록 보여줘", for_person: true }, { turn: "turn-5678" });
      assert.deepEqual(s.hub.calls.map((c) => c.path), ["/turns/turn-5678/ask"]);
      assert.equal(s.diet.calls.length, 0);
    } finally {
      await s.close();
    }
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
