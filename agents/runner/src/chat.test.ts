// chat.ts against a stub LLM (a local OpenAI-style server): answers, tool calls, bad arguments, the
// round cap, sessions and errors. Nothing anyone wrote may reach the console.
import assert from "node:assert/strict";
import { after, before, beforeEach, describe, test } from "node:test";
import { type ChatAgent, MAX_ROUNDS, ROUND_CAP_REPLY, TOOL_OUTPUT_MAX, capped, checkImages, createChat } from "./chat.ts";
import { fakeService } from "./fixtures.ts";
import { Sessions } from "./sessions.ts";

type Script = (body: any) => { status?: number; body?: unknown; delayMs?: number };
let script: Script[] = [];
let llm: Awaited<ReturnType<typeof fakeService>>;
const said = (content: string) => ({ body: { choices: [{ message: { role: "assistant", content } }] } });
const calls = (...c: { id: string; name: string; args: string }[]) => ({
  body: { choices: [{ message: { role: "assistant", content: null, tool_calls: c.map((x) => ({ id: x.id, type: "function", function: { name: x.name, arguments: x.args } })) } }] },
});

before(async () => {
  llm = await fakeService((call) => {
    const next = script.shift();
    return next ? next(call.body) : { status: 500 };
  });
});
after(() => llm.close());
beforeEach(() => {
  script = [];
  llm.calls.length = 0;
});

const ran: unknown[] = [];
const agent: ChatAgent = {
  id: "root",
  guide: "# LG Home Agent\nReply in Korean.",
  model: "anthropic/claude-haiku-5.5",
  tools: [
    {
      name: "a2a_status",
      description: "status",
      parameters: { type: "object", properties: { device: { type: "string" } } },
      run: async (args) => (ran.push(args), { devices: { "input_boolean.living_tv": "off" } }),
    },
  ],
  check: (_tool, args) => (args && typeof args === "object" && typeof (args as any).device !== "number" ? [] : ["/device must be string"]),
};
const user = (content: string) => [{ role: "user" as const, content }];
const fixedNow = () => new Date("2026-11-29T10:30:00Z"); // 19:30 in Seoul

describe("chat turn", () => {
  test("a plain answer: the guide and the home's clock are the system prompt; tools go as functions", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url, now: fixedNow });
    script = [() => said("안녕하세요")];
    assert.deepEqual(await chat.turn(agent, { messages: user("안녕") }), [200, { reply: "안녕하세요" }]);
    const sent = llm.calls[0];
    assert.equal(sent.auth, "Bearer k");
    assert.equal(sent.body.model, "anthropic/claude-haiku-5.5");
    assert.equal(sent.body.messages[0].role, "system");
    assert.match(sent.body.messages[0].content, /^# LG Home Agent/);
    assert.match(sent.body.messages[0].content, /Asia\/Seoul\): 2026-11-29 \(Sun\) 19:30/);
    assert.deepEqual(sent.body.messages.at(-1), { role: "user", content: "안녕" });
    assert.deepEqual(sent.body.tools, [{ type: "function", function: { name: "a2a_status", description: "status", parameters: agent.tools[0].parameters } }]);
  });

  test("a tool call runs the tool and gives its result back, then the model answers", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    ran.length = 0;
    script = [() => calls({ id: "c1", name: "a2a_status", args: '{"device":"input_boolean.living_tv"}' }), () => said("TV는 꺼져 있어요")];
    assert.deepEqual(await chat.turn(agent, { messages: user("TV 켜져 있어?") }), [200, { reply: "TV는 꺼져 있어요" }]);
    assert.deepEqual(ran, [{ device: "input_boolean.living_tv" }]);
    const second = llm.calls[1].body.messages;
    assert.equal(second.at(-2).tool_calls[0].id, "c1");
    assert.deepEqual(second.at(-1), { role: "tool", tool_call_id: "c1", content: '{"devices":{"input_boolean.living_tv":"off"}}' });
  });

  test("bad arguments and unknown tools come back to the model as errors; the tool does not run", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    ran.length = 0;
    script = [
      () => calls({ id: "a", name: "a2a_status", args: "{not json" }, { id: "b", name: "a2a_status", args: '{"device":3}' }, { id: "c", name: "rm_rf", args: "{}" }),
      () => said("다시 해 볼게요"),
    ];
    await chat.turn(agent, { messages: user("상태") });
    assert.deepEqual(ran, []);
    const tools = llm.calls[1].body.messages.filter((m: any) => m.role === "tool").map((m: any) => JSON.parse(m.content));
    assert.deepEqual(tools[0], { error: "the arguments are not valid JSON" });
    assert.deepEqual(tools[1], { error: "invalid arguments", problems: ["/device must be string"] });
    assert.deepEqual(tools[2], { error: "unknown tool", tools: ["a2a_status"] });
  });

  test(`stops after ${MAX_ROUNDS} LLM calls with a fixed answer`, async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    script = Array.from({ length: 20 }, (_, i) => () => calls({ id: `c${i}`, name: "a2a_status", args: "{}" }));
    assert.deepEqual(await chat.turn(agent, { messages: user("계속") }), [200, { reply: ROUND_CAP_REPLY }]);
    assert.equal(llm.calls.length, MAX_ROUNDS);
  });

  test("keeps a session per person: earlier turns go with the next message", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    script = [() => said("첫 답"), () => said("둘째 답"), () => said("다른 사람")];
    await chat.turn(agent, { session: "conv:a", messages: user("첫 질문") });
    await chat.turn(agent, { session: "conv:a", messages: [{ role: "user", content: "무시될 옛 기록" }, { role: "assistant", content: "x" }, ...user("둘째 질문")] });
    await chat.turn(agent, { session: "conv:b", messages: user("안녕") });
    const roles = (i: number) => llm.calls[i].body.messages.slice(1).map((m: any) => `${m.role}:${m.content}`);
    assert.deepEqual(roles(1), ["user:첫 질문", "assistant:첫 답", "user:둘째 질문"]);
    assert.deepEqual(roles(2), ["user:안녕"]);
    // Without a session, the request's own earlier messages are the history.
    script = [() => said("ok")];
    await chat.turn(agent, { messages: [{ role: "user", content: "q1" }, { role: "assistant", content: "a1" }, ...user("q2")] });
    assert.deepEqual(roles(3), ["user:q1", "assistant:a1", "user:q2"]);
  });

  test("answers 503 without a key, 400 without a person's message, 502 or 504 when the LLM fails", async () => {
    assert.equal((await createChat({ apiKey: "", llmUrl: llm.url }).turn(agent, { messages: user("x") }))[0], 503);
    const chat = createChat({ apiKey: "k", llmUrl: llm.url, deadlineMs: 300 });
    assert.equal((await chat.turn(agent, { messages: [{ role: "assistant", content: "x" }] }))[0], 400);
    script = [() => ({ status: 500 })];
    assert.deepEqual(await chat.turn(agent, { messages: user("x") }), [502, { error: "the LLM answered 500" }]);
    script = [() => ({ body: { error: { message: "provider down" } } })];
    assert.equal((await chat.turn(agent, { messages: user("x") }))[0], 502);
    script = [() => ({ ...said("late"), delayMs: 1000 })];
    assert.equal((await chat.turn(agent, { messages: user("x") }))[0], 504);
    assert.equal(await createChat({ apiKey: "k", llmUrl: "http://127.0.0.1:9" }).turn(agent, { messages: user("x") }).then((r) => r[0]), 502);
  });

  test("never logs what anyone wrote", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url });
    const printed: string[] = [];
    const saved = { log: console.log, warn: console.warn, error: console.error, info: console.info };
    for (const k of Object.keys(saved) as (keyof typeof saved)[]) console[k] = (...a: unknown[]) => void printed.push(a.join(" "));
    try {
      script = [() => calls({ id: "c", name: "a2a_status", args: '{"device":"SECRET-ARG"}' }), () => ({ status: 500 })];
      await chat.turn(agent, { session: "conv:x", messages: user("SECRET-MESSAGE") });
      script = [() => said("SECRET-REPLY")];
      await chat.turn(agent, { session: "conv:x", messages: user("SECRET-MESSAGE-2") });
    } finally {
      Object.assign(console, saved);
    }
    assert.doesNotMatch(printed.join("\n"), /SECRET/);
  });
});

describe("tool output", () => {
  test(`is capped at ${TOOL_OUTPUT_MAX} bytes, even in the middle of a Korean character`, () => {
    assert.equal(capped("short"), "short");
    const long = capped("가".repeat(5000));
    assert.ok(Buffer.byteLength(long) <= TOOL_OUTPUT_MAX);
    assert.match(long, /^가+ \.\.\.\[truncated\]$/);
  });
});

describe("sessions", () => {
  test("keep the last 12 turns, expire after 6 idle hours and stay under 100 per agent", () => {
    let now = 0;
    const s = new Sessions({ now: () => now });
    for (let i = 0; i < 15; i++) s.add("root", "u", { user: `q${i}`, assistant: `a${i}` });
    const h = s.history("root", "u");
    assert.equal(h.length, 24);
    assert.deepEqual(h[0], { role: "user", content: "q3" });
    now = 6 * 3600_000 + 1;
    assert.deepEqual(s.history("root", "u"), []);
    for (let i = 0; i < 105; i++) s.add("root", `p${i}`, { user: "q", assistant: "a" });
    assert.equal(s.count("root"), 100);
    assert.deepEqual(s.history("root", "p0"), []); // the least recently used went first
    assert.equal(s.history("root", "p104").length, 2);
    s.clear("root");
    assert.equal(s.count("root"), 0);
  });
});

describe("photos and server tools", () => {
  const PHOTO = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD";

  test("a turn with photos sends them after the words, on the vision model, and history keeps only a mark", async () => {
    const sessions = new Sessions();
    const chat = createChat({ apiKey: "k", llmUrl: llm.url, now: fixedNow, sessions, visionModel: "anthropic/claude-haiku-5.5" });
    script = [() => said("떡볶이 사진이네요")];
    const [status, out] = await chat.turn({ ...agent, model: "z-ai/glm-5.3" }, { session: "s1", messages: user("이거 먹어도 돼?"), images: [PHOTO] });
    assert.equal(status, 200);
    assert.deepEqual(out, { reply: "떡볶이 사진이네요" });
    const sent = llm.calls[0].body;
    assert.equal(sent.model, "anthropic/claude-haiku-5.5");
    assert.deepEqual(sent.messages.at(-1).content, [
      { type: "text", text: "이거 먹어도 돼?" },
      { type: "image_url", image_url: { url: PHOTO } },
    ]);
    assert.deepEqual(sessions.history("root", "s1")[0], { role: "user", content: "[사진 1장] 이거 먹어도 돼?" });
    script = [() => said("네")];
    await chat.turn({ ...agent, model: "z-ai/glm-5.3" }, { session: "s1", messages: user("고마워") });
    assert.equal(llm.calls[1].body.model, "z-ai/glm-5.3"); // words only: the agent's own model
  });

  test("server tools ride along with the functions", async () => {
    const chat = createChat({ apiKey: "k", llmUrl: llm.url, now: fixedNow });
    script = [() => ({ body: { choices: [{ message: { role: "assistant", content: "7,880원이에요" } }], usage: { server_tool_use_details: { web_search_requests: 2 } } } })];
    const [, out] = await chat.turn({ ...agent, serverTools: [{ type: "openrouter:web_search", parameters: { max_uses: 3 } }] }, { messages: user("계란 최저가") });
    assert.deepEqual(out, { reply: "7,880원이에요" });
    assert.deepEqual(llm.calls[0].body.tools.map((t: any) => t.type), ["function", "openrouter:web_search"]);
  });

  test("only up to three images of the known kinds pass", () => {
    assert.equal(checkImages(undefined), null);
    assert.equal(checkImages([PHOTO]), null);
    assert.ok(checkImages([PHOTO, PHOTO, PHOTO, PHOTO]));
    assert.ok(checkImages(["https://example.com/a.jpg"]));
    assert.ok(checkImages(["data:image/svg+xml;base64,PHN2Zz4="]));
    assert.ok(checkImages("data:image/jpeg;base64,AAAA"));
  });
});
