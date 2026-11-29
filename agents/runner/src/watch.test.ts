// What a Studio assistant gets beyond Google: Naver searches through the Hub (search.ts), reading a public page
// (web.ts) and checking by itself on a schedule with notify_user and save_note (watch.ts, light.ts).
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { type Server, createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, describe, test } from "node:test";
import type { ChatAgent } from "./chat.ts";
import { fakeService } from "./fixtures.ts";
import { deployLight } from "./light.ts";
import { type LightSpec, loadLight } from "./profile.ts";
import { SHOPPING_TOOL, WEB_SEARCH_TOOL, checkShoppingArgs, shoppingTool, webSearchTool } from "./search.ts";
import { NOTE_TOOL, NOTIFY_TOOL, checkWatch, due } from "./watch.ts";
import { WEB_PAGE_TOOL, checkUrl, guarded, isBlocked, pageText, readPage } from "./web.ts";

const TOKEN = "hub-token-shopper-0000000001";
const quiet = { info() {}, warn() {}, error() {} } as any;

let hub: Awaited<ReturnType<typeof fakeService>>;
before(async () => {
  hub = await fakeService(({ method, path, auth, body }) => {
    if (auth !== `Bearer ${TOKEN}`) return { status: 401, body: { detail: { reason_code: "UNAUTHORIZED", message: "no" } } };
    if (method === "POST" && path === "/search/naver") {
      if (body.query === "키없음") return { status: 409, body: { detail: { reason_code: "NAVER_NOT_SET_UP", message: "허브에 네이버 검색 키가 아직 없어요" } } };
      return { body: { total: 1, items: [{ title: "계란 30구", price: 8900, mall: "쿠팡", link: "https://c.example/1" }] } };
    }
    if (method === "POST" && path === "/inbox") return { status: 201, body: { id: "i1", text: body.text } };
    return { status: 404 };
  });
});
after(async () => hub.close());
beforeEach(() => {
  hub.calls.length = 0;
});

describe("Naver search tools", () => {
  test("ask the Hub as the agent, with only what the Hub reads", async () => {
    const shop = shoppingTool({ hubUrl: hub.url, token: () => TOKEN });
    const out = (await shop.run({ query: " 계란 ", sort: "asc", mall: "쿠팡" })) as any;
    assert.equal(out.items[0].price, 8900);
    assert.deepEqual(hub.calls[0].body, { kind: "shop", query: "계란", sort: "asc", mall: "쿠팡" });
    const web = webSearchTool({ hubUrl: hub.url, token: () => TOKEN });
    await web.run({ query: "계란 값", kind: "news" });
    assert.deepEqual(hub.calls[1].body, { kind: "news", query: "계란 값", display: 5 });
  });

  test("say what went wrong in the Hub's words, and nothing before the agent is connected", async () => {
    const shop = shoppingTool({ hubUrl: hub.url, token: () => TOKEN });
    assert.deepEqual(await shop.run({ query: "키없음" }), { error: "허브에 네이버 검색 키가 아직 없어요", reason_code: "NAVER_NOT_SET_UP" });
    const off = shoppingTool({ hubUrl: hub.url, token: () => null });
    assert.deepEqual(await off.run({ query: "계란" }), { error: "this agent is not connected" });
    assert.equal(hub.calls.length, 1);
  });

  test("check the model's arguments", () => {
    assert.deepEqual(checkShoppingArgs({ query: "계란" }), []);
    assert.equal(checkShoppingArgs({ query: "" }).length, 1);
    assert.equal(checkShoppingArgs({ query: "계란", sort: "random", display: 99 }).length, 2);
  });
});

describe("web_page", () => {
  let server: Server;
  let base: string;
  let port: string;
  // A name that resolves to the local test server (the guard would refuse 127.0.0.1, rightly).
  const lookup = guarded((_h, cb) => cb(null, [{ address: "93.184.216.34", family: 4 }]));
  const local: any = (_h: string, opts: any, cb: (...a: any[]) => void) => (opts?.all ? cb(null, [{ address: "127.0.0.1", family: 4 }]) : cb(null, "127.0.0.1", 4));

  before(async () => {
    server = createServer((req, res) => {
      if (req.url === "/euc") {
        res.writeHead(200, { "content-type": "text/html; charset=euc-kr" });
        res.end(Buffer.from([0x3c, 0x74, 0x69, 0x74, 0x6c, 0x65, 0x3e, 0xb0, 0xa1, 0xb0, 0xdd, 0x3c, 0x2f, 0x74, 0x69, 0x74, 0x6c, 0x65, 0x3e])); // <title>가격</title>
      } else if (req.url === "/move") {
        res.writeHead(302, { location: "/page" });
        res.end();
      } else if (req.url === "/inside") {
        res.writeHead(302, { location: "http://169.254.169.254/latest/meta-data/" });
        res.end();
      } else if (req.url === "/image") {
        res.writeHead(200, { "content-type": "image/png" });
        res.end("png");
      } else {
        res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
        res.end("<html><head><title>특가 &amp; 할인</title><style>x{}</style></head><body><script>bad()</script><h1>계란</h1><p>30구 8,900원</p></body></html>");
      }
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", () => r()));
    port = String((server.address() as AddressInfo).port);
    base = `http://shop.test:${port}`;
  });
  after(() => new Promise<void>((r) => server.close(() => r())));

  test("refuses private, internal and odd addresses before connecting", () => {
    for (const ip of ["127.0.0.1", "10.1.2.3", "172.20.0.5", "192.168.0.1", "169.254.169.254", "100.64.0.1", "::1", "fd00::1", "::ffff:10.0.0.1"])
      assert.ok(isBlocked(ip), ip);
    for (const ip of ["93.184.216.34", "2606:4700::1111"]) assert.ok(!isBlocked(ip), ip);
    assert.ok(checkUrl("file:///etc/passwd").length);
    assert.ok(checkUrl("http://169.254.169.254/latest").length);
    assert.ok(checkUrl("http://core.swe.internal/agents").length);
    assert.ok(checkUrl("http://example.com:8400/").length); // only the default ports
    assert.ok(checkUrl("https://user:pw@example.com/").length);
    assert.deepEqual(checkUrl("https://www.coupang.com/np/search?q=계란"), []);
  });

  test("the lookup answers only when every address is public", async () => {
    const ask = (l: any) => new Promise((r) => l("x.test", { all: true }, (err: any, a: any) => r(err?.code ?? a[0].address)));
    assert.equal(await ask(lookup), "93.184.216.34");
    assert.equal(await ask(guarded((_h, cb) => cb(null, [{ address: "93.184.216.34", family: 4 }, { address: "10.0.0.7", family: 4 }]))), "EBLOCKED");
  });

  test("reads a page's title and text, follows a redirect and decodes EUC-KR", async () => {
    const o = { lookup: local, ports: new Set([port]) };
    const page = await readPage(`${base}/move`, o);
    assert.equal(page.title, "특가 & 할인");
    assert.equal(page.text, "계란\n30구 8,900원");
    assert.equal(page.url, `${base}/page`);
    assert.equal((await readPage(`${base}/euc`, o)).title, "가격");
    assert.deepEqual(await readPage(`${base}/image`, o), { error: "글로 된 페이지가 아니에요" });
  });

  test("a redirect into the cloud's own addresses is refused", async () => {
    const page = await readPage(`${base}/inside`, { lookup: local, ports: new Set([port]) });
    assert.match(String(page.error), /읽을 수 없어요/);
  });

  test("pageText drops scripts and markup", () => {
    assert.deepEqual(pageText("<title>a</title><script>x()</script><div>b<br>c</div>"), { title: "a", text: "b\nc" });
  });
});

describe("a watcher", () => {
  const spec: LightSpec = {
    id: "assistant-shop1",
    kind: "assistant",
    name: "최저가 알리미",
    description: "쿠팡 식료품 최저가를 알려 줘요",
    tools: [SHOPPING_TOOL, NOTIFY_TOOL, NOTE_TOOL],
    sources: ["shopping.search"],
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
    assert.deepEqual(light.chatAgent("user").tools.map((t) => t.name), [SHOPPING_TOOL]); // no scheduled tools in a chat
    assert.deepEqual(light.chatAgent("agent").tools, []);
    light.activate(TOKEN);
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(turns.length, 1); // the first check right away, then every 10 minutes
    assert.match(turns[0].prompt, /^\[정기 확인\]/);
    assert.deepEqual(turns[0].agent.tools.map((t) => t.name), [SHOPPING_TOOL, NOTIFY_TOOL, NOTE_TOOL]);
    assert.deepEqual(hub.calls.find((c) => c.path === "/inbox")?.body, { text: "계란 30구 최저가가 8,900원(쿠팡)이에요" });
    assert.match(light.chatAgent("user").extra!(), /지난 확인 메모[\s\S]*계란 30구 8900 쿠팡/);
    now = new Date(now.getTime() + 10 * 60_000);
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(turns.length, 2);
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
    write({ ...spec, sources: "shopping.search" });
    assert.throws(() => loadLight(dir), /sources must be/);
  });

  test("a page reader gets web_page only when its agent.json lists it", () => {
    const reader = deployLight({ ...spec, tools: [WEB_SEARCH_TOOL, WEB_PAGE_TOOL], watch: undefined }, "", {
      rootUrl: "", collectorUrl: "", publicUrl: "http://runtime", model: "m", logger: quiet, hubUrl: hub.url,
    });
    assert.deepEqual(reader.chatAgent("user").tools.map((t) => t.name), [WEB_SEARCH_TOOL, WEB_PAGE_TOOL]);
    const plain = deployLight({ ...spec, tools: [], watch: undefined }, "", {
      rootUrl: "", collectorUrl: "", publicUrl: "http://runtime", model: "m", logger: quiet, hubUrl: hub.url,
    });
    assert.deepEqual(plain.chatAgent("user").tools, []);
  });
});
