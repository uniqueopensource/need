#!/usr/bin/env node
import { existsSync, lstatSync, readFileSync, writeFileSync, chmodSync } from "node:fs";
import { buffer } from "node:stream/consumers";
import { createInterface } from "node:readline/promises";
import { basename, join } from "node:path";
import { createNeed, loadConfig, loadRegistry, updateRegistry, newKeys, signBytes, readJson } from "../src/node.js";
import { lintProvider, testProvider } from "../src/lint.js";
import { NeedError } from "../src/errors.js";

const { version } = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
const HELP = `need ${version} - ask for a result, not an API

Use it
  need demo                          Watch a failover on this computer. No account needed
  need init [need[=provider] ...]               Create need.json and .env.example
  need list [--keyless]              List providers, optionally only those needing no key
  need show <need>                   Show the inputs and outputs of a need
  need doctor                        Check need.json and show what is missing
  need plan <need> key=value ...     Show the request, but send nothing
  need call <need> key=value ...     Do it. Add --provider <id> to pick one
  need mcp [--allow-money]           Offer your needs to AI agents as an MCP server

Add a provider
  need check <file.json> ...         Lint a provider file and run its tests

Registry
  need update                        Get a signed registry update
  need keygen <file>                 Make a signing key
  need sign <bundle> <key file>      Sign a registry bundle

Use --format json with list or doctor for machine-readable status.
Use --idempotency-key <key> with plan or call to reuse a key for the same operation.
With plan or call, use text=@mail.txt for a UTF-8 file or text=@- for standard input.
Double the first @ for literal text (to=@@channel sends @channel). Values in --json stay literal.
For long or typed values use --json '{"amount": 500}'. Add --verbose to see each attempt.`;

const out = (s = "") => process.stdout.write(`${s}\n`);
process.stdout.on("error", (e) => { if (e.code === "EPIPE") process.exit(0); throw e; }); // for example: need list | head
const usage = (m) => new NeedError("usage", m);

function parseArgs(argv) {
  const flags = {}, rest = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--") { rest.push(...argv.slice(i + 1)); break; }
    if (!a.startsWith("--")) { rest.push(a); continue; }
    const name = a.slice(2);
    if (["verbose", "allow-money", "help", "version", "force", "keyless"].includes(name)) flags[name] = true;
    else if (name === "idempotency-key") {
      const key = argv[++i];
      if (!key?.trim() || key.startsWith("--")) throw usage("--idempotency-key needs a non-empty value");
      flags.idempotencyKey = key;
    }
    else if (["json", "provider", "format"].includes(name)) { if (argv[i + 1] === undefined) throw usage(`${a} needs a value`); flags[name] = argv[++i]; }
    else throw usage(`unknown option ${a}`);
  }
  return { flags, rest };
}

/** Read key=value pairs, using the need's own types. */
async function readInput(def, pairs, json) {
  let stdin;
  let input = {};
  if (json) {
    try { input = JSON.parse(json); } catch (e) { throw usage(`--json is not valid JSON: ${e.message}`); }
    if (input === null || typeof input !== "object" || Array.isArray(input)) throw usage("--json must be an object");
  }
  for (const p of pairs) {
    const i = p.indexOf("=");
    if (i < 1) throw usage(`"${p}" must look like key=value`);
    const k = p.slice(0, i);
    let raw = p.slice(i + 1);
    if (raw.startsWith("@@")) raw = raw.slice(1);
    else if (raw.startsWith("@") && raw.length > 1) {
      const path = raw.slice(1);
      try {
        const bytes = path === "-" ? (stdin ??= await buffer(process.stdin)) : readFileSync(path);
        raw = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      } catch (e) {
        if (e.code === "ENOENT") throw usage(`file "${path}" not found for ${k}. Use @@ for a literal @`);
        const source = path === "-" ? "standard input" : `file "${path}"`;
        throw usage(`cannot read ${source} as UTF-8 for ${k}. Use @@ for a literal @`);
      }
    }
    const type = def?.input.properties[k]?.type;
    if (type === "integer" || type === "number") input[k] = raw.trim() !== "" && Number.isFinite(Number(raw)) ? Number(raw) : raw;
    else if (type === "array") input[k] = [].concat(input[k] ?? [], raw);
    else input[k] = raw;
  }
  return input;
}

function keyless(provider) {
  return !Object.keys(provider.secrets ?? {}).length;
}

function label(id, provider, need) {
  const request = provider.implements[need].request;
  const local = request.exec || request.mcp || provider.settings?.baseUrl?.default?.startsWith("http://localhost:");
  return id + (keyless(provider) ? " [no key]" : "") + (local ? " [local]" : "");
}

const commands = {
  async demo() { const { runDemo } = await import("../src/demo.js"); await runDemo({ registry: loadRegistry() }); },
  async list({ flags }) {
    if (flags.format === "json") {
      const n = createNeed();
      const needs = [];
      for (const [need, definition] of Object.entries(n.registry.needs)) {
        const providers = (await n.status(need))
          .filter(({ provider }) => !flags.keyless || keyless(n.registry.providers[provider]))
          .map(({ provider, ready, missing }) => ({ provider, ready, missing }));
        if (flags.keyless && !providers.length) continue;
        needs.push({ need, title: definition.title, ready: providers.some((p) => p.ready), providers });
      }
      out(JSON.stringify({ needs }, null, 2));
      return;
    }
    const reg = loadRegistry(loadConfig());
    const w = Math.max(...Object.keys(reg.needs).map((n) => n.length));
    for (const [id, d] of Object.entries(reg.needs)) {
      const choices = Object.entries(reg.providers)
        .filter(([, p]) => p.implements[id] && (!flags.keyless || keyless(p)))
        .map(([k, p]) => label(k, p, id));
      if (choices.length) out(`${id.padEnd(w)}  ${d.title}\n${" ".repeat(w)}  ${choices.join(", ")}`);
    }
  },
  async show({ rest: [id] }) {
    const reg = loadRegistry(loadConfig()); const d = reg.needs[id];
    if (!d) throw usage(id ? `there is no need called "${id}". Run: need list` : "usage: need show <need>");
    out(`${id} - ${d.title}\nEffect: ${{ read: "reads only", write: "does something once", money: "moves money, so it never changes provider by itself" }[d.effect]}`);
    for (const part of ["input", "output"]) {
      out(`\n${part === "input" ? "Input" : "Output"}`);
      for (const [k, s] of Object.entries(d[part].properties)) out(`  ${k.padEnd(18)}${[].concat(s.type).join("/").padEnd(9)}${d[part].required?.includes(k) ? "required  " : "          "}${s.description ?? ""}`);
    }
    if (d.input.anyOf) out(`  Needs ${d.input.anyOf.map((o) => o.required.join(" and ")).join(" or ")}`);
    out("\nProviders");
    for (const [k, p] of Object.entries(reg.providers)) if (p.implements[id]) out(`  ${k.padEnd(18)}${[...Object.entries(p.secrets ?? {}).filter(([, s]) => !s.optional).map(([s]) => s), ...Object.entries(p.settings ?? {}).filter(([, s]) => s.required).map(([s]) => `setting ${s}`)].join(", ") || "no key needed"}`);
  },
  async init({ rest, flags }) {
    // Keep an existing project template by default and list the keys to add.
    const keep = !flags.force && Boolean(lstatSync(".env.example", { throwIfNoEntry: false }));
    for (const file of keep ? ["need.json"] : ["need.json", ".env.example"]) {
      const current = lstatSync(file, { throwIfNoEntry: false });
      if (!current) continue;
      if (!flags.force) throw usage(`${file} already exists. Add --force to replace it`);
      if (!current.isFile() || current.nlink > 1) throw usage(`refusing to overwrite a link or non-file: ${file}`);
    }
    const reg = loadRegistry();
    const choices = [];
    for (const spec of rest.length ? rest : ["currency.rate", "weather.now"]) {
      const [id, provider, ...extra] = spec.split("=");
      if (!Object.hasOwn(reg.needs, id)) throw usage(`there is no need called "${id}". Run: need list`);
      const all = Object.entries(reg.providers).filter(([, p]) => p.implements[id]).map(([k]) => k);
      if (extra.length || (provider !== undefined && !all.includes(provider))) {
        throw usage(`choose a provider for ${id}: ${all.join(", ")}. Use: need init ${id}=<provider>`);
      }
      if (provider !== undefined) {
        choices.push([id, reg.needs[id].effect === "money" ? provider : [provider]]);
      } else if (reg.needs[id].effect === "money") {
        const help = `choose a provider for ${id}: ${all.join(", ")}. Use: need init ${id}=<provider>`;
        if (!process.stdin.isTTY || !process.stdout.isTTY || !all.length) throw usage(help);
        const rl = createInterface({ input: process.stdin, output: process.stdout });
        let answer;
        try {
          answer = (await rl.question(`${help}\nProvider: `)).trim();
        } finally {
          rl.close();
        }
        if (!all.includes(answer)) throw usage(help);
        choices.push([id, answer]);
      } else {
        choices.push([id, all.slice(0, 2)]);
      }
    }
    const use = Object.fromEntries(choices);
    const keys = new Map();
    for (const id of Object.values(use).flat()) {
      for (const [key, spec] of Object.entries(reg.providers[id].secrets ?? {})) {
        if (!keys.has(key)) keys.set(key, spec.description);
      }
    }
    const example = [...keys].map(([key, description]) =>
      `# ${description.replace(/[\r\n]+/g, " ")}\n${key}=\n`).join("\n");
    const flag = flags.force ? "w" : "wx";
    writeFileSync("need.json", `${JSON.stringify({ use }, null, 2)}\n`, { flag });
    if (!keep) writeFileSync(".env.example", example, { flag });
    if (keep && keys.size) out(`Kept your .env.example. Add these keys to it: ${[...keys.keys()].join(", ")}`);
    out(`Created need.json${keep ? "" : " and .env.example"} for ${Object.keys(use).join(", ")}.\nEdit the provider names if you like, put keys in .env, then run: need doctor`);
  },
  async doctor({ flags }) {
    const { path } = loadConfig();
    const n = createNeed();
    const json = flags.format === "json", needs = [];
    if (!json) out(path ? `Using ${path}` : "There is no need.json here, so Need picks providers that are ready");
    let bad = 0;
    for (const id of path ? Object.keys(n.config.use ?? {}) : Object.keys(n.registry.needs)) {
      const all = await n.status(id);
      const chosen = n.config.use?.[id] ? [].concat(n.config.use[id]) : all.filter((p) => p.ready).map((p) => p.provider);
      const ready = chosen.filter((c) => all.find((p) => p.provider === c)?.ready);
      if (path && !ready.length) bad++;
      const warnings = [];
      if (n.config.use?.[id] && Object.values(n.registry.needs[id].input.properties).some((s) => s["x-alias"] === "contacts")) {
        for (const [name, addresses] of Object.entries(n.config.aliases?.contacts ?? {})) {
          for (const c of chosen) if (!Object.hasOwn(addresses, c)) warnings.push(`"${name}" has no address for ${c} in need.json`);
        }
      }
      if (json) {
        if (flags.keyless && !providers.length) continue;
        needs.push({ need: id, ready: ready.length > 0, chosen, ...(warnings.length ? { warnings } : {}), providers: all.map(({ provider, ready, missing }) => ({ provider, ready, missing })) });
        continue;
      }
      out(`${ready.length ? "ok     " : "missing"} ${id}`);
      for (const c of chosen) { const s = all.find((p) => p.provider === c); if (s && !s.ready) out(`          ${c}: ${s.missing.map((m) => m.startsWith("allow.") ? `add "${c}" to ${m} in need.json` : m.startsWith("unknown setting ") ? m : `set ${m}`).join(" and ")}`); else out(`          ${c}: ready`); }
      for (const warning of warnings) out(`          warning: ${warning}`);
    }
    if (json) out(JSON.stringify({ configured: Boolean(path), missing: bad, needs }, null, 2));
    if (bad) { if (!json) out(`\n${bad} need(s) cannot run yet.`); process.exitCode = 1; }
  },
  async plan({ rest: [id, ...pairs], flags }) {
    if (!id) throw usage("usage: need plan <need> key=value ...");
    const n = createNeed();
    const input = await readInput(n.registry.needs[id], pairs, flags.json);
    for (const p of await n.plan(id, input, { provider: flags.provider, idempotencyKey: flags.idempotencyKey })) {
      if (!p.ready) { out(`${p.provider}: not ready. ${p.problem}\n`); continue; }
      const r = p.request;
      out(`${p.provider}: ${r.kind === "http" ? `${r.method} ${r.url}` : r.command.join(" ")}`);
      for (const [k, v] of Object.entries(r.headers ?? {})) out(`  ${k}: ${v}`);
      const b = r.body ?? r.stdin ?? (r.args && JSON.stringify(r.args));
      if (b) out(`\n  ${b}`);
      out();
    }
    out("Nothing was sent.");
  },
  async call({ rest: [id, ...pairs], flags }) {
    if (!id) throw usage("usage: need call <need> key=value ...");
    const n = createNeed({ onEvent: flags.verbose ? (e) => process.stderr.write(`${e.provider}: ${e.code}${e.status ? ` (${e.status})` : ""} ${e.durationMs} ms\n`) : undefined });
    const input = await readInput(n.registry.needs[id], pairs, flags.json);
    const r = await n.call(id, input, { provider: flags.provider, idempotencyKey: flags.idempotencyKey });
    out(JSON.stringify(r.output, null, 2));
  },
  async check({ rest }) {
    if (!rest.length) throw usage("usage: need check <file.json> ...");
    const reg = loadRegistry();
    let count = 0, bad = 0;
    for (const f of rest) {
      const id = basename(f, ".json"); const { $schema, ...p } = readJson(f);
      let problems = lintProvider(id, p, reg.needs, reg.schemas.provider);
      if (!problems.length) { reg.providers[id] = p; for (const r of await testProvider(id, reg)) { count++; problems.push(...r.problems.map((x) => `${r.need} test ${r.test}: ${x}`)); } }
      for (const x of problems) out(`${f}: ${x}`);
      if (problems.length) bad++;
    }
    out(bad ? `${bad} of ${rest.length} file(s) have problems` : `${rest.length} file(s) are correct, and ${count} test(s) passed`);
    if (bad) process.exitCode = 1;
  },
  async update() { const r = await updateRegistry(loadConfig()); out(r.changed ? `Updated the registry from ${r.before} to ${r.serial}` : `The registry is up to date (${r.serial})`); },
  async keygen({ rest: [file] }) {
    if (!file) throw usage("usage: need keygen <file>");
    if (existsSync(file)) throw usage(`${file} already exists`);
    const k = newKeys(); writeFileSync(file, k.privateKey, { mode: 0o600 }); try { chmodSync(file, 0o600); } catch { /* Windows */ }
    out(`Saved the private key in ${file}. Keep it secret, and never commit it.\nPublic key for need.json: ${k.publicKey}`);
  },
  async sign({ rest: [bundle, key] }) {
    if (!bundle || !key) throw usage("usage: need sign <bundle> <key file>");
    writeFileSync(`${bundle}.sig`, `${signBytes(readFileSync(bundle), readFileSync(key, "utf8"))}\n`); out(`Wrote ${bundle}.sig`);
  },
  async mcp({ flags }) { const { serveMcp } = await import("../src/mcp-server.js"); await serveMcp(createNeed(), { version, allowMoney: flags["allow-money"] }); },
};

try {
  const [name, ...argv] = process.argv.slice(2);
  const args = parseArgs(argv);
  if (!name || name === "help" || name === "--help" || name === "-h" || args.flags.help) out(HELP);
  else if (name === "--version" || name === "version") out(version);
  else if (!Object.prototype.hasOwnProperty.call(commands, name)) throw usage(`unknown command "${name}". Run: need help`);
  else {
    if (args.flags.idempotencyKey !== undefined && !["plan", "call"].includes(name)) {
      throw usage("--idempotency-key is only available for plan and call");
    }
    if (args.flags.format !== undefined && (!["list", "doctor"].includes(name) || !["json", "text"].includes(args.flags.format))) {
      throw usage("--format must be json or text, and is only available for list and doctor");
    }
    if (args.flags.keyless && name !== "list") throw usage("--keyless is only available for list");
    await commands[name](args);
  }
} catch (e) {
  if (!(e instanceof NeedError)) throw e;
  process.stderr.write(`need: ${e.message}\n`);
  if (e.outcome === "unknown") process.stderr.write("The result is unclear. Do not repeat this before you check.\n");
  process.exitCode = e.code === "usage" ? 2 : 1;
}
