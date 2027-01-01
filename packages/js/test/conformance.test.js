import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Need } from "../src/core.js";
import { NeedError, TransportError } from "../src/errors.js";
import { testProvider } from "../src/lint.js";
import { bundleFolder, lintBundle, loadRegistry } from "../src/node.js";
import { fileURLToPath } from "node:url";

const suite = JSON.parse(readFileSync(new URL("../../../conformance/policy.json", import.meta.url), "utf8"));
for (const c of suite.cases) {
  test(`policy: ${c.name}`, async () => {
    const seen = [], waits = [], script = [...c.script];
    const http = async (req) => {
      seen.push(req);
      const r = script.shift();
      assert.ok(r, "sent more requests than expected");
      if (r.transport) throw new TransportError(r.transport.kind, "x", r.transport.sent);
      return { status: r.status, headers: r.headers ?? {}, text: JSON.stringify(r.json) };
    };
    const secrets = c.secrets ?? suite.secrets;
    let result, error;
    try {
      const n = new Need({ registry: suite.registry, config: c.config, secret: (s) => secrets[s], transports: { http }, wait: async (ms) => waits.push(ms / 1000) });
      result = await n.call(c.need, c.input, c.idempotencyKey ? { idempotencyKey: c.idempotencyKey } : {});
    } catch (e) { if (!(e instanceof NeedError)) throw e; error = e; }
    const x = c.expect;
    assert.deepEqual(seen.map((r) => new URL(r.url).hostname.split(".")[0]), x.hosts);
    if (x.error) {
      assert.ok(error, "expected an error");
      assert.deepEqual([error.code, error.outcome], [x.error.code, x.error.outcome]);
      if (x.error.lacks) assert.ok(!JSON.stringify(error).includes(x.error.lacks));
    } else {
      if (error) throw error;
      assert.equal(result.provider, x.provider); assert.deepEqual(result.output, x.output);
    }
    if (x.to) assert.deepEqual(seen.map((r) => JSON.parse(r.body).to), x.to);
    if (x.waits) assert.deepEqual(waits, x.waits);
    const keys = seen.map((r) => r.headers["idempotency-key"]);
    if (x.sameKey) { assert.ok(keys[0]); assert.equal(new Set(keys).size, 1); }
    if (x.key) assert.equal(keys[0], x.key);
  });
}

test("breaker: a success on another job neither resets nor shares the failure count", async () => {
  const { config, failing, calls } = suite.breaker;
  const http = async ({ url }) => url === failing
    ? { status: 500, headers: {}, text: "{}" }
    : { status: 200, headers: {}, text: JSON.stringify({ ok: true, id: "1" }) };
  const n = new Need({ registry: suite.registry, config, secret: (s) => suite.secrets[s], transports: { http }, now: () => 0 });
  for (const { need, providers } of calls) {
    const result = await n.call(need, { text: "hi" });
    assert.deepEqual(result.attempts.map((a) => a.provider), providers, need);
  }
});

test("status and plan use the trimmed key", async () => {
  for (const key of ["", "  \t", "test-key \n"]) {
    const n = new Need({ registry: suite.registry, config: { use: { "note.send": "a" } }, secret: async () => key });
    const status = (await n.status("note.send")).find((p) => p.provider === "a");
    const [plan] = await n.plan("note.send", { text: "hi" });
    assert.deepEqual(status.missing, key.trim() ? [] : ["A_KEY"]);
    assert.equal(plan.ready, Boolean(key.trim()));
    if (!plan.ready) assert.equal(plan.code, "missing_secret");
  }
});

for (const c of suite.status.cases) {
  test(`status: ${c.name}`, async () => {
    const n = new Need({ registry: { ...suite.registry, providers: suite.status.providers }, config: c.config });
    const actual = Object.fromEntries((await n.status(c.need)).map(({ provider, ready, missing }) => [provider, { ready, missing }]));
    assert.deepEqual(actual, c.expect);
  });
}

test("local registry: a missing folder fails, an empty one works", (t) => {
  const { folder, missing } = suite.localRegistry;
  const dir = mkdtempSync(join(tmpdir(), "need-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const config = { registry: { local: [folder] } };
  assert.throws(() => loadRegistry({ config, dir }), { name: "NeedError", ...missing });
  mkdirSync(join(dir, folder));
  assert.deepEqual(loadRegistry({ config, dir }), loadRegistry({ dir }));
});

test("local registry: report bad references and dropped inputs", (t) => {
  const { folder, invalidProvider, problems } = suite.localRegistry;
  const dir = mkdtempSync(join(tmpdir(), "need-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(join(dir, folder));
  const file = join(folder, "mine.json");
  writeFileSync(join(dir, file), JSON.stringify(invalidProvider));
  const config = { registry: { local: [folder] } };
  assert.throws(() => loadRegistry({ config, dir }), { code: "bad_config", message: file + ": " + problems.join("; ") });
});

for (const c of suite.suggestions) {
  test(`suggestions: ${c.need}`, async () => {
    const registry = { needs: Object.fromEntries(c.names.map((name) => [name, suite.registry.needs["note.send"]])), providers: {} };
    const n = new Need({ registry, transports: { http: async () => { assert.fail("unexpected request"); } } });
    const message = `there is no need called "${c.need}"` + (c.expected.length ? `. Did you mean ${c.expected.join(" or ")}?` : "");
    await assert.rejects(n.call(c.need, {}), { code: "unknown_need", outcome: "not_done", message });
  });
}

const registry = bundleFolder(fileURLToPath(new URL("../../../registry", import.meta.url)));
test("the registry has no lint problems", () => assert.deepEqual(lintBundle(registry), []));
for (const c of suite.generation) {
  test(`text.generate: ${c.name}`, async () => {
    const http = async () => ({ status: 200, headers: {}, text: JSON.stringify(c.body) });
    const n = new Need({ registry, secret: () => "test", transports: { http } });
    const output = await n.need("text.generate", { model: "m1", prompt: "Hi" }, { provider: c.provider });
    assert.deepEqual(output, c.output);
  });
}

for (const id of Object.keys(registry.providers)) {
  test(`provider: ${id}`, async () => { for (const r of await testProvider(id, registry)) assert.deepEqual(r.problems, [], `${r.need} test ${r.test}`); });
}
