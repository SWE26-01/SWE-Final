// Custom agents attached to the home (custom.ts): the home reads the card at the address itself, keeps only
// its fields, never reads link-local addresses, and LG Home Agent asks the agent over A2A itself.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";

import { CUSTOM_ID, CustomAgents, cardLocation, forbiddenIp, readCard } from "./custom.ts";
import { fakeService } from "./fixtures.ts";

let desk: Awaited<ReturnType<typeof fakeService>>;
const card = (url: string) => ({
  name: "Desktop Agent",
  description: "My PC: busy or idle",
  supportedInterfaces: [{ url: `${url}/a2a/v1`, protocolBinding: "JSONRPC", protocolVersion: "1.0" }],
  skills: [{ id: "pc.state", name: "PC 사용 상태 알려 주기", description: "PC를 쓰는 중인지 알려 줘요", examples: ["지금 PC 써?"], tags: ["field:pc_state"] }],
  secret: "never kept",
});
before(async () => {
  desk = await fakeService(({ method, path, body }) => {
    if (method === "GET" && path === "/.well-known/agent-card.json") return { body: card(desk.url) };
    if (method === "POST" && path === "/a2a/v1" && body?.method === "SendMessage")
      return {
        body: {
          jsonrpc: "2.0",
          id: body.id,
          result: { task: { id: "t1", status: { state: "TASK_STATE_COMPLETED", message: { role: "ROLE_AGENT", parts: [{ text: "지금 PC를 쓰는 중이에요" }] } } } },
        },
      };
    if (path === "/teapot/.well-known/agent-card.json") return { status: 418 };
    return { status: 404 };
  });
});
after(() => desk.close());

const loopback = async () => [{ address: "127.0.0.1" }];

describe("custom agents attached to the home", () => {
  test("the home reads the card at the address and keeps only its fields", async () => {
    const dir = mkdtempSync(join(tmpdir(), "custom-"));
    try {
      const home = new CustomAgents(join(dir, "state", "custom-agents.json"), { resolve: loopback });
      const a = await home.attach(desk.url); // a base address: the well-known card path is added
      assert.match(a.id, CUSTOM_ID);
      assert.equal(a.id, "custom-desktop-agent");
      assert.equal(a.name, "Desktop Agent");
      assert.equal(a.card_url, `${desk.url}/.well-known/agent-card.json`);
      assert.equal(a.a2a_url, `${desk.url}/a2a/v1`);
      assert.deepEqual(a.skills, [{ name: "PC 사용 상태 알려 주기", description: "PC를 쓰는 중인지 알려 줘요", examples: ["지금 PC 써?"] }]);
      assert.equal("secret" in a, false);
      // kept across a restart; the same card again is the same agent
      const again = new CustomAgents(join(dir, "state", "custom-agents.json"), { resolve: loopback });
      assert.deepEqual(again.list().map((x) => x.id), ["custom-desktop-agent"]);
      assert.equal((await again.attach(`${desk.url}/.well-known/agent-card.json`)).id, "custom-desktop-agent");
      assert.equal(again.list().length, 1);
      assert.ok(!readFileSync(join(dir, "state", "custom-agents.json"), "utf8").includes("never kept"));
      assert.equal(again.detach("custom-desktop-agent"), true);
      assert.equal(again.detach("custom-desktop-agent"), false);
      assert.deepEqual(new CustomAgents(join(dir, "state", "custom-agents.json")).list(), []);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("LG Home Agent asks it over A2A and gets its answer", async () => {
    const home = new CustomAgents(null, { resolve: loopback });
    const a = await home.attach(desk.url);
    assert.deepEqual(await home.ask(a.id, "지금 PC 쓰는 중이야?"), { answered: true, reply: "지금 PC를 쓰는 중이에요" });
    const sent = desk.calls.find((c) => c.method === "POST")!.body;
    assert.equal(sent.method, "SendMessage");
    assert.deepEqual(sent.params.message.parts, [{ text: "지금 PC 쓰는 중이야?" }]);
    assert.equal(sent.params.message.role, "ROLE_USER");
    assert.deepEqual(await home.ask("custom-nobody", "hi"), { answered: false, reason: "this agent is not attached to the home" });
  });

  test("addresses the home never reads, and cards it does not take", async () => {
    const home = new CustomAgents(null, { resolve: async () => [{ address: "169.254.170.2" }] });
    await assert.rejects(home.attach("http://metadata.example"), /does not read this address/);
    await assert.rejects(new CustomAgents(null).attach("http://169.254.169.254/latest"), /does not read this address/);
    await assert.rejects(new CustomAgents(null).attach("file:///etc/passwd"), /must start with http/);
    await assert.rejects(new CustomAgents(null, { resolve: loopback }).attach(`${desk.url}/teapot`), /answered 418/);
    for (const ip of ["169.254.169.254", "0.0.0.0", "fe80::1", "fd00:ec2::254", "::ffff:169.254.170.2", "224.0.0.1"]) assert.equal(forbiddenIp(ip), true, ip);
    for (const ip of ["192.168.0.12", "10.0.0.5", "127.0.0.1", "8.8.8.8", "::1"]) assert.equal(forbiddenIp(ip), false, ip);
    assert.equal(cardLocation(" https://pc.local:9200/ "), "https://pc.local:9200/.well-known/agent-card.json");
    assert.throws(() => readCard({ name: "x", supportedInterfaces: [{ url: "http://a", protocolBinding: "JSONRPC", protocolVersion: "0.3" }] }), /A2A 1.0/);
    assert.throws(() => readCard({ supportedInterfaces: [] }), /no name/);
  });
});
