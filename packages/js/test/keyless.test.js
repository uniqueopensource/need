import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const cli = fileURLToPath(new URL("../bin/need.js", import.meta.url));
const list = (...args) => execFileSync(process.execPath, [cli, "list", ...args], { encoding: "utf8" });

test("list filters individual providers and omits empty needs", () => {
  assert.match(list(), /openweather/);
  const text = list("--keyless");
  assert.match(text, /ollama \[no key\] \[local\]/);
  assert.doesNotMatch(text, /openweather|email\.send/);
  const { needs } = JSON.parse(list("--keyless", "--format", "json"));
  assert.deepEqual(needs.find(n => n.need === "weather.now").providers.map(p => p.provider), ["open-meteo"]);
  assert.ok(needs.every(n => n.providers.length));
});
