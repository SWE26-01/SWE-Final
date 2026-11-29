// What a Studio assistant gets beyond Google: web search and reading a page as OpenRouter's server tools, and
// checking by itself on a schedule with notify_user and save_note (watch.ts, light.ts).
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, describe, test } from "node:test";
import type { ChatAgent } from "./chat.ts";
import { fakeService } from "./fixtures.ts";
import { WEB_PAGE_TOOL, WEB_SEARCH_TOOL, deployLight, serverTools } from "./light.ts";
import { type LightSpec, loadLight } from "./profile.ts";
import { NOTE_TOOL, NOTIFY_TOOL, checkWatch, due, hubPost } from "./watch.ts";

const TOKEN = "hub-token-shopper-0000000001";
const quiet = { info() {}, warn() {}, error() {} } as any;

/** Wait until `ok()` (the checks run on timers and call a fake Hub over HTTP), at most `ms`. */
async function until(ok: () => boolean, ms = 3000) {
  const end = Date.now() + ms;
  while (!ok()) {
    if (Date.now() > end) throw new Error("timed out waiting");
    await new Promise((r) => setTimeout(r, 5));
  }
}

let hub: Awaited<ReturnType<typeof fakeService>>;
before(async () => {
  hub = await fakeService(({ method, path, auth, body }) => {
    if (auth !== `Bearer ${TOKEN}`) return { status: 401, body: { detail: { reason_code: "UNAUTHORIZED", message: "no" } } };
    if (method === "POST" && path === "/inbox") return { status: 201, body: { id: "i1", text: body.text } };
    return { status: 404 };
  });
});
after(async () => hub.close());
beforeEach(() => {
  hub.calls.length = 0;
});

describe("a watcher", () => {
  const spec: LightSpec = {
    id: "assistant-shop1",
    kind: "assistant",
    name: "최저가 알리미",
    description: "쿠팡 식료품 최저가를 알려 줘요",
    tools: [WEB_SEARCH_TOOL, NOTIFY_TOOL, NOTE_TOOL],
    sources: ["web.search"],
    watch: { every_minutes: 10 },
  };

  test("checks on its schedule with its tools, notifies its person and keeps a note", async () => {
    const turns: { agent: ChatAgent; prompt: string }[] = [];
    let now = new Date("2026-11-30T00:00:00Z");
    const light = deployLight(spec, "# guide", {
      rootUrl: "http://root", collectorUrl: "", publicUrl: "http://runtime", model: "m", logger: quiet, hubUrl: hub.url,
      tickMs: 5, now: () => now,
      runCheck: async (agent, prompt) => {
        turns.push({ agent, prompt });
        const notify = agent.tools.find((t) => t.name === NOTIFY_TOOL)!;
        const note = agent.tools.find((t) => t.name === NOTE_TOOL)!;
        await notify.run({ text: "계란 30구 최저가가 8,900원(쿠팡)이에요" });
        await note.run({ note: "계란 30구 8900 쿠팡" });
        return 200;
      },
    });
    // In a chat: web search (an OpenRouter server tool), no scheduled tools; another agent gets nothing.
    assert.deepEqual(light.chatAgent("user").tools, []);
    assert.deepEqual(light.chatAgent("user").serverTools?.map((t) => t.type), ["openrouter:web_search"]);
    assert.deepEqual(light.chatAgent("agent").serverTools, []);
    light.activate(TOKEN);
    await until(() => light.chatAgent("user").extra!() !== ""); // the first check ran and kept its note
    assert.equal(turns.length, 1); // the first check right away, then every 10 minutes
    assert.match(turns[0].prompt, /^\[정기 확인\]/);
    assert.deepEqual(turns[0].agent.tools.map((t) => t.name), [NOTIFY_TOOL, NOTE_TOOL]);
    assert.deepEqual(turns[0].agent.serverTools?.map((t) => t.type), ["openrouter:web_search"]);
    assert.deepEqual(hub.calls.find((c) => c.path === "/inbox")?.body, { text: "계란 30구 최저가가 8,900원(쿠팡)이에요" });
    assert.match(light.chatAgent("user").extra!(), /지난 확인 메모[\s\S]*계란 30구 8900 쿠팡/);
    now = new Date(now.getTime() + 10 * 60_000);
    await until(() => turns.length === 2);
    light.deactivate();
    assert.equal(light.chatAgent("user").extra!(), ""); // the note goes with the connection
  });

  test("a daily check runs once at its time; schedules more often than 10 minutes are refused", () => {
    const at = { at: "08:00" };
    const last = { at: 0, day: "" };
    assert.ok(due(at, new Date("2026-11-29T23:00:10Z"), last)); // 08:00 in Seoul
    assert.ok(!due(at, new Date("2026-11-29T23:00:10Z"), { at: 1, day: "2026-11-30" }));
    assert.ok(!due(at, new Date("2026-11-29T23:05:00Z"), last));
    assert.equal(checkWatch({ every_minutes: 5 }), "watch must be {every_minutes: 10-1440} or {at: HH:MM}");
    assert.equal(checkWatch({ at: "08:00" }), null);
  });

  test("agent.json's schedule and sources are checked when it is loaded", () => {
    const dir = join(mkdtempSync(join(tmpdir(), "light-")), "assistant-shop1");
    const write = (agent: object) => {
      mkdirSync(dir, { recursive: true });
      writeFileSync(join(dir, "agent.json"), JSON.stringify(agent));
    };
    write({ ...spec, watch: { every_minutes: 10 } });
    assert.deepEqual(loadLight(dir).spec.watch, { every_minutes: 10 });
    write({ ...spec, watch: { every_minutes: 1 } });
    assert.throws(() => loadLight(dir), /watch must be/);
    write({ ...spec, kind: "routine", routine: { at: "08:00", via: "root", requests: [] } });
    assert.throws(() => loadLight(dir));
    write({ ...spec, sources: "web.search" });
    assert.throws(() => loadLight(dir), /sources must be/);
  });

  test("web search and page reads are OpenRouter's server tools, only those agent.json lists, capped per call", () => {
    assert.deepEqual(serverTools({ ...spec, tools: [WEB_SEARCH_TOOL, WEB_PAGE_TOOL] }), [
      { type: "openrouter:web_search", parameters: { max_results: 5, max_uses: 3 } },
      { type: "openrouter:web_fetch", parameters: { max_uses: 3, max_content_tokens: 6000 } },
    ]);
    assert.deepEqual(serverTools({ ...spec, tools: [] }), []);
    assert.deepEqual(serverTools({ ...spec, kind: "routine", tools: [WEB_SEARCH_TOOL] }), []);
  });

  test("notify_user's Hub call says what went wrong in the Hub's words", async () => {
    assert.deepEqual(await hubPost({ hubUrl: hub.url, token: () => "wrong" }, "/inbox", { text: "x" }), { error: "no", reason_code: "UNAUTHORIZED" });
    assert.deepEqual(await hubPost({ hubUrl: hub.url, token: () => null }, "/inbox", { text: "x" }), { error: "this agent is not connected" });
  });
});
