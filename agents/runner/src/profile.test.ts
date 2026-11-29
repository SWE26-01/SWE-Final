import assert from "node:assert/strict";
import { symlinkSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import { ANNOUNCE, homeAgents, studioProfile, tempDir, writeTree } from "./fixtures.ts";
import { DEFAULT_MODEL, ProfileError, loadJson5, loadLight, loadProfile, merge, substitute } from "./profile.ts";

const env = { AGENT_TOKEN_ROOT: "t-root", AGENT_TOKEN_PROBE: "t-probe", OPENCLAW_GATEWAY_TOKEN: "gw", DEVICE_GATEWAY_URL: "http://gw" };

describe("variables", () => {
  test("${VAR} and ${VAR:-default} read the agent's environment; unset is empty", () => {
    const e = { A: "a", EMPTY: "" };
    assert.equal(substitute("${A}/${B}/x", e), "a//x");
    assert.equal(substitute("${A:-d} ${B:-d} ${EMPTY:-d} ${B:-}", e), "a d d ");
    assert.equal(substitute("${A:-http://h:1/p}", {}), "http://h:1/p");
    assert.equal(substitute("$A ${not valid} ${A", e), "$A ${not valid} ${A");
    assert.equal(substitute("${A}", { A: "${B}", B: "no" }), "${B}"); // one pass, no recursion
  });
});

describe("$include", () => {
  test("is relative to the including file, merged under the sibling keys, which win", () => {
    const dir = tempDir();
    writeTree(dir, {
      "base.json5": `{ a: 1, nested: { x: 1, y: 1, list: [1, 2] }, s: "\${V:-dflt}" }`,
      "sub/top.json5": `{ $include: "../base.json5", nested: { y: 2, list: [3] }, b: 2 }`,
    });
    assert.deepEqual(loadJson5(join(dir, "sub/top.json5"), {}, dir), { a: 1, nested: { x: 1, y: 2, list: [3] }, s: "dflt", b: 2 });
  });

  test("takes a list: later files win, siblings win over all", () => {
    const dir = tempDir();
    writeTree(dir, {
      "one.json5": `{ k: 1, only1: true }`,
      "two.json5": `{ k: 2, only2: true }`,
      "top.json5": `{ inner: { $include: ["one.json5", "two.json5"], mine: true }, k: "top" }`,
    });
    assert.deepEqual(loadJson5(join(dir, "top.json5"), {}, dir), { inner: { k: 2, only1: true, only2: true, mine: true }, k: "top" });
  });

  test("must stay inside agents/ (relative, absolute or through a symlink)", () => {
    const outside = tempDir();
    writeTree(outside, { "secret.json5": `{ token: "x" }` });
    const dir = tempDir();
    writeTree(dir, {
      "up.json5": `{ $include: "../${outside.split("/").at(-1)}/secret.json5" }`,
      "abs.json5": `{ $include: "${join(outside, "secret.json5")}" }`,
      "link.json5": `{ $include: "link-target.json5" }`,
    });
    symlinkSync(join(outside, "secret.json5"), join(dir, "link-target.json5"));
    for (const f of ["up.json5", "abs.json5", "link.json5"])
      assert.throws(() => loadJson5(join(dir, f), {}, dir), (e: Error) => e instanceof ProfileError && /outside/.test(e.message), f);
  });

  test("refuses cycles, deep chains, missing files, bad JSON5 and odd values", () => {
    const dir = tempDir();
    const chain: Record<string, string> = {};
    for (let i = 0; i < 12; i++) chain[`d${i}.json5`] = `{ $include: "d${i + 1}.json5" }`;
    chain["d12.json5"] = "{}";
    writeTree(dir, {
      "a.json5": `{ $include: "b.json5" }`,
      "b.json5": `{ x: { $include: "a.json5" } }`,
      "bad.json5": `{ a: `,
      "list.json5": `[1, 2]`,
      "num.json5": `{ $include: 3 }`,
      "missing.json5": `{ $include: "nope.json5" }`,
      ...chain,
    });
    const fails = (file: string, pattern: RegExp) =>
      assert.throws(() => loadJson5(join(dir, file), {}, dir), (e: Error) => e instanceof ProfileError && pattern.test(e.message), file);
    fails("a.json5", /cycle: a.json5 -> b.json5 -> a.json5/);
    fails("d0.json5", /deeper/);
    fails("bad.json5", /bad.json5/);
    fails("list.json5", /object/);
    fails("num.json5", /path or a list/);
    fails("missing.json5", /nope.json5: not found/);
  });

  test("never lets a file set an object's prototype", () => {
    const dir = tempDir();
    writeTree(dir, { "p.json5": `{ "__proto__": { polluted: true }, ok: 1 }` });
    const out = loadJson5(join(dir, "p.json5"), {}, dir);
    assert.deepEqual(out, { ok: 1 });
    assert.equal(({} as any).polluted, undefined);
    assert.deepEqual(merge({ a: { b: 1 } }, { a: { c: 2 } }), { a: { b: 1, c: 2 } });
  });
});

describe("loadProfile", () => {
  test("reads what the runner needs from the LG Home Agent's profile", () => {
    const dir = tempDir();
    homeAgents(dir, 19040);
    const p = loadProfile(join(dir, "internal/root"), { agentsDir: dir, env });
    assert.equal(p.id, "root");
    assert.equal(p.port, 19040);
    assert.equal(p.host, "127.0.0.1");
    assert.equal(p.token, "gw");
    assert.equal(p.chat, true);
    assert.equal(p.model, DEFAULT_MODEL);
    assert.equal(p.studio, false);
    assert.match(p.guide, /LG Home Agent/);
    assert.equal(p.plugin.name, "LG Home Agent");
    assert.deepEqual(p.plugin.tokens, { root: "t-root", probe: "t-probe", tester: "" });
    assert.equal(p.plugin.gatewayUrl, "http://gw");
    assert.equal(p.plugin.hubUrl, "");
    assert.deepEqual(p.plugin.tools, ["a2a_status", "a2a_control"]);
    assert.deepEqual(p.plugin.policies?.[0].deny, { devices: [ANNOUNCE], values: ["morning_tip"] });

    const lan = loadProfile(join(dir, "internal/root"), { agentsDir: dir, env: { ...env, OPENCLAW_BIND: "lan", AGENT_MODEL: "openrouter/anthropic/x" } });
    assert.equal(lan.host, "0.0.0.0");
    assert.equal(lan.model, "anthropic/x");
  });

  test("checks the id, the ports and the bind", () => {
    const dir = tempDir();
    homeAgents(dir, 19040);
    const write = (id: string, port: number, publicPort = port, bind = "loopback") =>
      writeTree(dir, {
        [`internal/${id}/openclaw.json5`]: `{ gateway: { port: ${port}, bind: "${bind}" }, plugins: { entries: { "home-a2a": { config: {
          agentId: "${id === "renamed" ? "other" : id}", role: "room", publicUrl: "http://127.0.0.1:${publicPort}/plugins/a2a", peers: {}, tokens: {} } } } } }`,
      });
    const fails = (id: string, pattern: RegExp, studio = false) =>
      assert.throws(() => loadProfile(join(dir, `internal/${id}`), { agentsDir: dir, env, studio }), (e: Error) => e instanceof ProfileError && pattern.test(e.message));
    write("renamed", 19500);
    fails("renamed", /not the folder name/);
    write("mismatch", 19500, 19501);
    fails("mismatch", /publicUrl port 19501 is not gateway.port 19500/);
    write("lowport", 18800);
    fails("lowport", /19400-24999/, true);
    assert.equal(loadProfile(join(dir, "internal/lowport"), { agentsDir: dir, env }).port, 18800); // platform agents may
    write("tailnet", 19500, 19500, "tailnet");
    fails("tailnet", /loopback or lan/);
    writeTree(dir, { "internal/noplugin/openclaw.json5": `{ gateway: { port: 19600 } }` });
    fails("noplugin", /home-a2a.config is missing/);
  });

  test("gives a Studio agent its own Hub token through ${AGENT_SELF_TOKEN:-}", () => {
    const dir = tempDir();
    homeAgents(dir, 19040);
    writeTree(dir, { "generated/study/openclaw.json5": studioProfile("study", 19520, ["input_boolean.study_lamp"]), "generated/study/AGENTS.md": "# study" });
    const p = loadProfile(join(dir, "generated/study"), { agentsDir: dir, env: { ...env, AGENT_SELF_TOKEN: "hub-token-1234567890" }, studio: true });
    assert.equal(p.plugin.token, "hub-token-1234567890");
    assert.equal(p.plugin.agentId, "study");
    assert.equal(p.studio, true);
    assert.equal(loadProfile(join(dir, "generated/study"), { agentsDir: dir, env, studio: true }).plugin.token, "");
  });
});

describe("loadLight", () => {
  test("reads an assistant or a routine and checks the routine", () => {
    const dir = tempDir();
    const routine = { id: "wake", kind: "routine", name: "기상 루틴", description: "", draft: "d1", routine: { at: "07:30", via: "root", requests: [{ device: "input_boolean.living_light", command: "TURN_ON" }] } };
    writeTree(dir, {
      "wake/agent.json": JSON.stringify(routine),
      "wake/AGENTS.md": "# wake",
      "coach/agent.json": JSON.stringify({ id: "coach", kind: "assistant", name: "", description: "d" }),
      "other/agent.json": JSON.stringify({ ...routine, id: "nope" }),
      "late/agent.json": JSON.stringify({ ...routine, id: "late", routine: { ...routine.routine, at: "25:00" } }),
      "odd/agent.json": JSON.stringify({ ...routine, id: "odd", routine: { ...routine.routine, requests: [{ device: "input_select.x", command: "TURN_ON" }] } }),
      "mail/agent.json": JSON.stringify({ id: "mail", kind: "assistant", name: "메일", tools: ["gmail_messages", "gmail_read"] }),
      "shell/agent.json": JSON.stringify({ id: "shell", kind: "assistant", name: "x", tools: "bash" }),
    });
    const wake = loadLight(join(dir, "wake"));
    assert.equal(wake.spec.routine?.at, "07:30");
    assert.equal(wake.guide, "# wake");
    assert.equal(loadLight(join(dir, "coach")).spec.name, "coach"); // no name: its id
    assert.deepEqual(loadLight(join(dir, "mail")).spec.tools, ["gmail_messages", "gmail_read"]);
    for (const bad of ["other", "late", "odd", "shell", "missing"]) assert.throws(() => loadLight(join(dir, bad)), ProfileError, bad);
  });
});
