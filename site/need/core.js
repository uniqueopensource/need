import { NeedError, TransportError } from "./errors.js";
import { MISSING, TemplateError, lookup, render, renderUrl, toText } from "./template.js";
import { normalize, validate } from "./schema.js";
import { httpTransport } from "./http.js";

const LOCAL_HOST = /^(localhost|127\.0\.0\.1|\[::1\]|[a-z0-9-]+\.localhost)$/i;
const DEFAULTS = { timeoutMs: 30_000, retries: 2, maxRetryAfterMs: 10_000, maxBytes: 5_000_000, breakerFailures: 5, breakerMs: 30_000, onUncertain: "stop" };
const POLICY_KEYS = new Set([...Object.keys(DEFAULTS), "deadlineMs"]);
const validDeadline = (ms) => Number.isInteger(ms) && ms > 0 && ms <= 2_147_483_647;
const CONFIG_KEYS = new Set(["$schema", "use", "defaults", "providers", "aliases", "policy", "allow", "registry"]);
const CALL_KEYS = new Set(["provider", "idempotencyKey", "signal", ...POLICY_KEYS]);
const TRANSIENT = new Set(["timeout", "network", "provider_error", "rate_limited"]);
const healthKey = (provider, need) => JSON.stringify([provider, need]);
const HINT = {
  auth_failed: "check the key and its permissions",
  rate_limited: "the provider's rate limit was reached",
};
const has = (o, k) => o != null && Object.prototype.hasOwnProperty.call(o, k);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const cancelled = (details, outcome = "not_done") => new NeedError("cancelled", "the call was cancelled", { ...details, outcome });
function checkAbort(signal, details, outcome) {
  if (signal?.aborted) throw cancelled(details, outcome);
}
// A call deadline stops failover, unlike an individual transport timeout.
class CallTimeout extends NeedError {
  constructor(details, outcome) {
    super("timeout", "the call deadline expired", { ...details, outcome });
  }
}

// Race only preparation and waits. The transport must report whether a write was sent.
async function untilStopped(signal, ms, run, details, outcome) {
  checkAbort(signal, details, outcome);
  if (ms <= 0) throw new CallTimeout(details, outcome);
  if (!signal && ms === Infinity) return run();
  let timer, abort;
  const stopped = new Promise((_, reject) => {
    abort = () => reject(cancelled(details, outcome));
    signal?.addEventListener("abort", abort, { once: true });
    if (ms !== Infinity) timer = setTimeout(() => reject(new CallTimeout(details, outcome)), ms);
  });
  try { return await Promise.race([stopped, run()]); }
  finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

// Rank nearby need names by edit distance; do not suggest unrelated names.
function suggestNeeds(name, names, sameNamespace = true) {
  const query = Array.from(String(name));
  const ranked = [];
  for (const name of names) {
    const target = Array.from(name);
    if (Math.abs(query.length - target.length) > 2) continue;
    let row = Array.from({ length: target.length + 1 }, (_, i) => i);
    for (const [i, ch] of query.entries()) {
      const next = [i + 1];
      for (const [j, candidate] of target.entries()) {
        next.push(Math.min(row[j + 1] + 1, next[j] + 1, row[j] + Number(ch !== candidate)));
      }
      row = next;
    }
    const distance = row[target.length];
    if (distance <= 2) ranked.push({ name, distance });
  }
  if (!ranked.length && sameNamespace) return names.filter((n) => n.split(".")[0] === String(name).split(".")[0]).sort().slice(0, 3);
  return ranked.sort((a, b) => a.distance - b.distance || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)).slice(0, 3).map((r) => r.name);
}

export function checkConfig(config, registry) {
  const bad = (m) => { throw new NeedError("bad_config", m); };
  for (const k of Object.keys(config)) if (!CONFIG_KEYS.has(k)) bad(`need.json has an unknown setting "${k}"`);
  for (const k of Object.keys(config.policy ?? {})) if (!POLICY_KEYS.has(k)) bad(`need.json policy has an unknown setting "${k}"`);
  if (has(config.policy, "deadlineMs") && !validDeadline(config.policy.deadlineMs)) bad("need.json policy.deadlineMs must be an integer from 1 to 2147483647");
  for (const [name, use] of Object.entries(config.use ?? {})) {
    if (!has(registry.needs, name)) bad(`need.json uses "${name}", which is not a known need`);
    const list = [].concat(use);
    if (!list.length) bad(`need.json lists no provider for "${name}"`);
    for (const id of list) {
      if (typeof id !== "string" || !has(registry.providers, id)) bad(`need.json uses "${id}" for "${name}", which is not a known provider`);
      if (!has(registry.providers[id].implements, name)) bad(`provider "${id}" cannot do "${name}"`);
    }
    if (registry.needs[name].effect === "money" && list.length > 1) bad(`"${name}" moves money, so need.json must name exactly one provider for it`);
  }
  for (const id of Object.keys(config.providers ?? {})) if (!has(registry.providers, id)) bad(`need.json configures "${id}", which is not a known provider`);
  for (const [group, entries] of Object.entries(config.aliases ?? {})) {
    if (!entries || typeof entries !== "object" || Array.isArray(entries)) bad(`need.json aliases.${group} must be an object`);
    for (const [name, addresses] of Object.entries(entries)) {
      const entry = `need.json aliases.${group}.${name}`;
      if (!addresses || typeof addresses !== "object" || Array.isArray(addresses)) bad(`${entry} must be an object`);
      for (const id of Object.keys(addresses)) if (!has(registry.providers, id)) bad(`${entry} uses "${id}", which is not a known provider`);
    }
  }
  for (const id of Object.keys(config.defaults ?? {})) if (!has(registry.needs, id)) bad(`need.json sets defaults for "${id}", which is not a known need`);
}

function basicSecrets(secrets) {
  const all = new Set();
  for (const s of Object.values(secrets)) {
    if (s.length < 4) continue;
    all.add(s);
    all.add(encodeURIComponent(s));
  }
  return [...all].sort((a, b) => b.length - a.length);
}
// Stands in for a secret in a plan. Its letters stay the same in a URL, a form and JSON, so it is always found again.
const STAND_IN = "secret-hidden-by-need";
/** A harmless value for each secret. One that is a whole web address becomes an address at the provider's own host. */
function standIns(p, need, wanted) {
  const whole = /^\{\{\s*secret\.(\w+)/.exec(p.implements[need].request.url ?? "")?.[1];
  return Object.fromEntries(wanted.map((k) => [k, k === whole ? `https://${p.hosts?.[0] ?? ""}/${STAND_IN}` : STAND_IN]));
}
const redact = (text, hidden) => hidden.reduce((t, s) => t.split(s).join("[secret]"), text);

function parseBody(text) {
  if (!text) return {};
  try { return JSON.parse(text); } catch { return text; }
}

export class Need {
  /**
   * @param {object} o
   * @param {object} o.registry   the registry bundle
   * @param {object} [o.config]   the contents of need.json
   * @param {(name:string)=>any} [o.secret]  returns a secret by name, or undefined. May be async.
   * @param {object} [o.transports]  replaces the http, exec or mcp transport
   * @param {(e:object)=>void} [o.onEvent]  called for each attempt. Never receives inputs or secrets.
   */
  constructor({ registry, config = {}, secret = () => undefined, transports = {}, onEvent, now = Date.now, wait = sleep, random = Math.random }) {
    checkConfig(config, registry);
    Object.assign(this, { registry, config, secret, onEvent, now, wait, random });
    this.transports = { http: httpTransport, ...transports };
    this.health = new Map();
    this.need = this.need.bind(this);
  }

  /** Do it, and return only the output. */
  async need(name, input = {}, options = {}) {
    return (await this.call(name, input, options)).output;
  }

  /** Do it, and return { output, provider, attempts, durationMs }. */
  async call(name, input = {}, options = {}) {
    const started = this.now();
    const { signal, deadlineMs = this.config.policy?.deadlineMs } = options;
    if (deadlineMs !== undefined && !validDeadline(deadlineMs)) throw new NeedError("invalid_input", "deadlineMs must be an integer from 1 to 2147483647", { need: name });
    // Retry-After dates use wall time. Measure a call's budget with a monotonic clock.
    const clock = this.now === Date.now ? () => performance.now() : this.now;
    const end = deadlineMs === undefined ? undefined : clock() + deadlineMs;
    const left = () => end === undefined ? Infinity : end - clock();
    const { def, value, candidates, policy } = await untilStopped(signal, left(), () => this.#prepare(name, input, options), { need: name });
    const attempts = [];
    const key = options.idempotencyKey ?? (def.effect === "read" ? undefined : globalThis.crypto.randomUUID());
    let last, unclear, stopped = false;
    const usable = candidates.filter((id) => !this.#isOpen(healthKey(id, def.id)));
    for (const id of usable.length ? usable : candidates) {
      try {
        const output = await this.#tryProvider(def, id, value, { policy, key, attempts, signal, left });
        return { output, provider: id, attempts, durationMs: this.now() - started };
      } catch (err) {
        if (!(err instanceof NeedError)) throw err;
        last = err;
        if (err.code === "cancelled" || err instanceof CallTimeout) {
          stopped = true;
          if (unclear) { err.outcome = "unknown"; err.provider = unclear.provider; }
          break;
        }
        if (err.outcome === "unknown") unclear ??= err;
        if (def.effect === "money") break;
        if (def.effect === "write" && err.outcome !== "not_done" && !(err.outcome === "unknown" && policy.onUncertain === "failover")) break;
      }
    }
    if (!stopped) last = unclear ?? last;
    last.attempts = attempts;
    if (last.outcome === "unknown") {
      last.message += `. It may already have been done, so check ${last.provider} before you try again`;
    } else if (!stopped && candidates.length > 1 && last.outcome === "not_done") {
      const tried = [...new Map(attempts.map((a) => [a.provider, a.code])).entries()].map(([p, c]) => `${p}: ${c}`).join(", ");
      throw new NeedError("all_failed", `no provider could do "${name}" (${tried}). Last problem: ${last.message}`, { need: name, provider: last.provider, status: last.status, attempts });
    }
    throw last;
  }

  /** Show the exact request each provider would get, with secrets hidden. Sends nothing. */
  async plan(name, input = {}, options = {}) {
    const { def, value, candidates } = await this.#prepare(name, input, options);
    const key = options.idempotencyKey ?? "<new key per call>";
    const out = [];
    for (const id of candidates) {
      try {
        const known = await this.#credentials(def, id);
        this.#build(def, id, value, key, known, true); // finds every problem a real call would have
        // The plan itself is built from stand-ins, so no real secret can be in it, whatever its letters are.
        const { request, hidden } = this.#build(def, id, value, key, standIns(this.registry.providers[id], def.id, Object.keys(known)), true);
        out.push({ provider: id, ready: true, request: JSON.parse(redact(JSON.stringify(request), hidden)) });
      } catch (err) {
        if (!(err instanceof NeedError)) throw err;
        out.push({ provider: id, ready: false, problem: err.message, code: err.code });
      }
    }
    return out;
  }

  async #trimmedSecret(name) {
    const value = await this.secret(name);
    return value ? String(value).trim() : "";
  }

  /** Which providers can do a need, and what each one still lacks. */
  async status(name) {
    const out = [];
    for (const [id, p] of Object.entries(this.registry.providers)) {
      if (name ? !has(p.implements, name) : false) continue;
      const missing = [];
      for (const [s, d] of Object.entries(p.secrets ?? {})) if (!d.optional && !(await this.#trimmedSecret(s))) missing.push(s);
      const settings = this.config.providers?.[id]?.settings ?? {};
      for (const [s, d] of Object.entries(p.settings ?? {})) if (d.required && !has(settings, s)) missing.push(`setting ${s}`);
      for (const s of Object.keys(settings)) {
        if (has(p.settings, s)) continue;
        const near = suggestNeeds(s, Object.keys(p.settings ?? {}), false);
        missing.push(`unknown setting "${s}"${near.length ? `. Did you mean ${near.join(" or ")}?` : ""}`);
      }
      const kinds = new Set(Object.entries(p.implements).filter(([need]) => !name || name === need).map(([, how]) => how.request.exec ? "exec" : how.request.mcp ? "mcp" : "http"));
      for (const kind of kinds) if (kind !== "http" && !(this.config.allow?.[kind] ?? []).includes(id)) missing.push(`allow.${kind}`);
      out.push({ provider: id, needs: Object.keys(p.implements), ready: missing.length === 0, missing, keyless: !Object.values(p.secrets ?? {}).some((d) => !d.optional) });
    }
    return out;
  }

  async #prepare(name, input, options) {
    const def = has(this.registry.needs, name) ? { id: name, ...this.registry.needs[name] } : null;
    if (!def) {
      const near = suggestNeeds(name, Object.keys(this.registry.needs));
      throw new NeedError("unknown_need", `there is no need called "${name}"${near.length ? `. Did you mean ${near.join(" or ")}?` : ""}`, { need: name });
    }
    for (const k of Object.keys(options)) if (!CALL_KEYS.has(k)) throw new NeedError("invalid_input", `unknown option "${k}"`, { need: name });
    if (input === null || typeof input !== "object" || Array.isArray(input)) throw new NeedError("invalid_input", "the input must be an object", { need: name });
    const value = normalize(def.input, { ...this.config.defaults?.[name], ...input });
    const errors = validate(def.input, value);
    if (errors.length) throw new NeedError("invalid_input", `${name}: ${errors.join("; ")}`, { need: name, errors });

    const policy = { ...DEFAULTS, ...(def.timeoutMs ? { timeoutMs: def.timeoutMs } : {}), ...this.config.policy };
    for (const k of POLICY_KEYS) if (options[k] !== undefined) policy[k] = options[k];
    let candidates;
    if (options.provider) {
      candidates = [options.provider];
      if (!has(this.registry.providers, options.provider) || !has(this.registry.providers[options.provider].implements, name)) {
        throw new NeedError("not_configured", `provider "${options.provider}" cannot do "${name}"`, { need: name });
      }
    } else if (has(this.config.use, name)) candidates = [].concat(this.config.use[name]);
    else candidates = await this.#choose(def);
    return { def, value, candidates, policy };
  }

  /** With nothing in need.json: any ready provider may read, but only a single clear choice may act. */
  async #choose(def) {
    const all = await this.status(def.id);
    const ready = all.filter((p) => p.ready);
    if (def.effect === "read" && ready.length) return [...ready.filter((p) => !p.keyless), ...ready.filter((p) => p.keyless)].map((p) => p.provider);
    const keyed = ready.filter((p) => !p.keyless);
    if (keyed.length === 1) return [keyed[0].provider];
    const why = keyed.length > 1
      ? `${keyed.map((p) => p.provider).join(" and ")} are all ready. Choose one in need.json under "use"`
      : `set the key for one of: ${all.map((p) => `${p.provider}${p.missing.length ? ` (${p.missing.join(", ")})` : ""}`).join("; ")}`;
    throw new NeedError("not_configured", `no provider is chosen for "${def.id}": ${why}`, { need: def.id });
  }

  async #credentials(def, id) {
    const known = {};
    const missing = [];
    for (const [name, d] of Object.entries(this.registry.providers[id].secrets ?? {})) {
      const v = await this.#trimmedSecret(name);
      if (v) known[name] = v;
      else if (!d.optional) missing.push(name);
    }
    if (missing.length) throw new NeedError("missing_secret", `${id} needs ${missing.join(" and ")}`, { need: def.id, provider: id });
    return known;
  }

  #build(def, id, input, key, known, dry = false) {
    const p = this.registry.providers[id];
    const how = p.implements[def.id];
    const details = { need: def.id, provider: id };

    const settings = {};
    const given = this.config.providers?.[id]?.settings ?? {};
    for (const k of Object.keys(given)) if (!has(p.settings, k)) throw new NeedError("bad_config", `${id} has no setting "${k}"`, details);
    for (const [k, d] of Object.entries(p.settings ?? {})) {
      const v = has(given, k) ? given[k] : d.default;
      if (v !== undefined) settings[k] = v;
      else if (d.required) throw new NeedError("not_configured", `${id} needs the setting "${k}" in need.json`, details);
    }

    // Names such as "Ravi" stand for a different address at each provider.
    const values = { ...input };
    const ownTarget = new Set();
    for (const [field, s] of Object.entries(def.input.properties)) {
      if (!s["x-alias"] || !has(values, field)) continue;
      const table = this.config.aliases?.[s["x-alias"]] ?? {};
      const map = (v) => {
        if (!has(table, v)) return v;
        if (!has(table[v], id)) throw new NeedError("unsupported_input", `"${v}" has no address for ${id} in need.json`, details);
        if (table[v][id] === true) { ownTarget.add(field); return v; }
        return table[v][id];
      };
      values[field] = Array.isArray(values[field]) ? values[field].map(map) : map(values[field]);
    }
    for (const field of how.ignores ?? []) {
      if (has(values, field) && !ownTarget.has(field)) throw new NeedError("unsupported_input", `${id} cannot use "${field}"`, details);
    }
    for (const field of how.requires ?? []) {
      if (!has(values, field)) throw new NeedError("unsupported_input", `${id} also needs "${field}"`, details);
    }

    const ctx = { input: values, settings, secret: known };
    const hidden = basicSecrets(known);
    try {
      const request = this.#request(p, how, ctx, key);
      const basic = /^Basic (.+)$/.exec(request.headers?.authorization ?? "");
      if (basic) hidden.unshift(basic[1]); // the key is still readable behind base64
      if (!dry && request.kind !== "http" && !(this.config.allow?.[request.kind] ?? []).includes(id)) {
        throw new NeedError("not_allowed", `${id} runs a program on this computer. To permit it, add "${id}" to allow.${request.kind} in need.json`, details);
      }
      return { p, how, ctx, request, hidden };
    } catch (err) {
      if (err instanceof TemplateError) throw new NeedError("unsupported_input", `${id}: ${redact(err.message, hidden)}`, details);
      throw err;
    }
  }

  #request(p, how, ctx, key) {
    const r = how.request;
    if (r.exec || r.mcp) {
      const src = r.exec ?? r.mcp;
      const command = render(src.command, ctx).map(toText);
      if (r.exec) { const stdin = render(src.stdin ?? MISSING, ctx); return { kind: "exec", command, ...(typeof stdin === "string" ? { stdin } : {}) }; }
      return { kind: "mcp", command, tool: src.tool, args: render(src.arguments ?? {}, ctx) };
    }
    let url;
    try { url = new URL(renderUrl(r.url, ctx)); } catch (e) { if (e instanceof TemplateError) throw e; throw new TemplateError("the address is not a valid URL"); }
    const query = render(r.query ?? {}, ctx);
    for (const [k, v] of Object.entries(query)) for (const one of [].concat(v)) url.searchParams.append(k, toText(one));

    const hosts = (p.hosts ?? []).map((h) => h.toLowerCase());
    for (const [k, d] of Object.entries(p.settings ?? {})) {
      if (d.url && ctx.settings[k]) { try { hosts.push(new URL(ctx.settings[k]).host.toLowerCase()); } catch { throw new TemplateError(`the setting "${k}" is not a valid URL`); } }
    }
    if (url.username || url.password) throw new TemplateError("the address may not hold a user name or password");
    if (!hosts.includes(url.host.toLowerCase())) throw new TemplateError(`requests may not go to ${url.host}`);
    if (url.protocol !== "https:" && !(url.protocol === "http:" && LOCAL_HOST.test(url.hostname))) {
      const chosen = Object.entries(p.settings ?? {}).some(([k, d]) => d.url && ctx.settings[k] !== d.default && r.url.startsWith(`{{settings.${k}}}`));
      if (!(url.protocol === "http:" && chosen)) throw new TemplateError("requests must use https");
    }

    const headers = { accept: "application/json", "user-agent": "need/1.0 (+https://github.com/uniqueopensource/need)" };
    for (const [k, v] of Object.entries(render(r.headers ?? {}, ctx))) headers[k.toLowerCase()] = toText(v);
    if (r.basic) headers.authorization = render(`Basic ${"{{v | base64}}"}`, { v: `${render(r.basic.user, ctx)}:${render(r.basic.password, ctx)}` });
    let body;
    if (r.json !== undefined) { body = JSON.stringify(render(r.json, ctx)); headers["content-type"] ??= "application/json"; }
    else if (r.form !== undefined) {
      const form = new URLSearchParams();
      for (const [k, v] of Object.entries(render(r.form, ctx))) for (const one of [].concat(v)) form.append(k, toText(one));
      body = form.toString(); headers["content-type"] ??= "application/x-www-form-urlencoded";
    } else if (r.text !== undefined) {
      const t = render(r.text, ctx);
      body = t === MISSING ? "" : toText(t); headers["content-type"] ??= "text/plain; charset=utf-8";
    }
    if (how.idempotencyHeader && key) headers[how.idempotencyHeader.toLowerCase()] = key;
    for (const [k, v] of Object.entries(headers)) if (/[\r\n\0]/.test(v)) throw new TemplateError(`the header "${k}" may not hold a line break`);
    return { kind: "http", method: r.method ?? "POST", url: url.href, headers, ...(body !== undefined ? { body } : {}) };
  }

  async #tryProvider(def, id, input, { policy, key, attempts, signal, left }) {
    const details = { need: def.id, provider: id };
    let built;
    try { built = this.#build(def, id, input, key, await untilStopped(signal, left(), () => this.#credentials(def, id), details)); } catch (err) {
      if (err instanceof CallTimeout) throw err;
      if (err instanceof NeedError) this.#record(attempts, { need: def.id, provider: id, code: err.code, durationMs: 0 });
      throw err;
    }
    const health = healthKey(id, def.id);
    let maybeDone = false;
    for (let n = 0; ; n++) {
      const t0 = this.now();
      const remaining = left();
      if (remaining <= 0) throw new CallTimeout(details, maybeDone ? "unknown" : "not_done");
      const timeoutMs = remaining < policy.timeoutMs ? remaining : policy.timeoutMs;
      let failure;
      try {
        checkAbort(signal, details, maybeDone ? "unknown" : "not_done");
        const output = await this.#once(def, built, timeoutMs, policy.maxBytes, details, signal);
        this.#record(attempts, { need: def.id, provider: id, code: "ok", durationMs: this.now() - t0 });
        this.health.delete(health);
        return output;
      } catch (err) {
        if (!(err instanceof NeedError)) throw err;
        failure = err;
        if (def.effect === "read") failure.outcome = "not_done"; // asking twice changes nothing
      }
      this.#record(attempts, { need: def.id, provider: id, code: failure.code, status: failure.status, durationMs: this.now() - t0 });
      if (TRANSIENT.has(failure.code)) this.#fail(health, policy);
      if (failure.outcome === "unknown") maybeDone = true;
      // One unclear attempt stays unclear, even when a later attempt is plainly refused.
      if (maybeDone && failure.outcome === "not_done") failure.outcome = "unknown";
      if (signal?.aborted && failure.code !== "cancelled") throw cancelled(details, failure.outcome);
      if (failure.code === "cancelled" || failure.outcome === "done") throw failure;
      if (left() <= 0) throw new CallTimeout(details, failure.outcome);

      const safe = def.effect === "read" || failure.outcome === "not_done" || Boolean(built.how.idempotencyHeader);
      const delay = failure.retryAfterMs ?? Math.min(5000, 250 * 2 ** n) * (0.5 + this.random() / 2);
      if (!TRANSIENT.has(failure.code) || !safe || n >= policy.retries || delay > policy.maxRetryAfterMs || delay >= left()) throw failure;
      if ((signal || remaining !== Infinity) && this.wait === sleep) {
        let timer;
        try {
          await untilStopped(signal, left(), () => new Promise((r) => { timer = setTimeout(r, delay); }), details, failure.outcome);
        } finally { clearTimeout(timer); }
      } else {
        await untilStopped(signal, left(), () => this.wait(delay), details, failure.outcome);
      }
    }
  }

  async #once(def, { how, ctx, request, hidden }, timeoutMs, maxBytes, details, signal) {
    const { kind, ...req } = request;
    const fail = (code, message, extra) => {
      const e = new NeedError(code, redact(message, hidden), { ...details, ...extra });
      if (extra?.retryAfterMs !== undefined) e.retryAfterMs = extra.retryAfterMs;
      return e;
    };
    if (!this.transports[kind]) throw fail("not_allowed", `${details.provider} needs the "${kind}" transport, which is not available here`);
    let res;
    try {
      res = await this.transports[kind]({ ...req, timeoutMs, maxBytes, ...(signal ? { signal } : {}) });
    } catch (err) {
      if (!(err instanceof TransportError)) throw err;
      const code = err.kind === "cancelled" ? "cancelled" : err.kind === "timeout" ? "timeout" : err.kind === "too_large" ? "bad_output" : "network";
      throw fail(code, `${details.provider}: ${err.message}`, { outcome: err.sent ? "unknown" : "not_done" });
    }
    const body = res.body ?? parseBody(res.text);
    const headers = Object.fromEntries(Object.entries(res.headers ?? {}).map(([k, v]) => [k.toLowerCase(), v]));
    const seen = { ...ctx, body, headers, status: res.status, maps: how.maps, secret: undefined };
    const ok = kind === "exec" ? res.status === 0 : res.status >= 200 && res.status < 300;
    const met = !how.success || lookup(seen, how.success.path) === how.success.equals;

    if (!ok || !met) {
      let code, outcome = "not_done";
      const s = res.status;
      if (kind === "exec" && !ok) { code = "provider_error"; outcome = "unknown"; }
      else if (ok) code = "rejected";
      else if (s === 401 || s === 403) code = "auth_failed";
      else if (s === 429) code = "rate_limited";
      else if (s === 408) { code = "timeout"; outcome = "unknown"; }
      else if (s >= 500 || s < 400) { code = "provider_error"; outcome = "unknown"; }
      else code = "rejected";
      const given = how.errors ? lookup(seen, how.errors.code ?? "") : MISSING;
      if (given !== MISSING && has(how.errors.map, toText(given))) { code = how.errors.map[toText(given)]; outcome = code === "provider_error" ? "unknown" : "not_done"; }
      let said = how.errors?.message ? render(how.errors.message, seen) : MISSING;
      if (said === MISSING) said = typeof body === "string" ? body : HINT[code] ?? "";
      said = toText(said).replace(/\s+/g, " ").trim().slice(0, 500);
      const ra = headers["retry-after"];
      let retryAfterMs;
      if (ra !== undefined) retryAfterMs = /^\d+(\.\d+)?$/.test(ra) ? Number(ra) * 1000 : Number.isNaN(Date.parse(ra)) ? undefined : Math.max(0, Date.parse(ra) - this.now());
      const what = kind === "http" ? (ok ? "refused the request" : `answered ${s}`) : kind === "exec" ? `exited with code ${s}` : "reported a failure";
      throw fail(code, `${details.provider} ${what}${said ? `: ${said}` : ""}`, { outcome, status: s, ...(retryAfterMs !== undefined ? { retryAfterMs } : {}) });
    }

    let output;
    try { output = render(how.output ?? {}, seen); } catch (err) {
      if (!(err instanceof TemplateError)) throw err;
      throw fail("bad_output", `${details.provider} replied in a form this version of Need does not know: ${err.message}`, { outcome: "done", status: res.status });
    }
    const errors = validate(def.output, output, "output");
    if (errors.length) throw fail("bad_output", `${details.provider} replied in a form this version of Need does not know: ${errors.join("; ")}`, { outcome: "done", status: res.status, errors });
    return output;
  }

  #record(attempts, a) {
    if (a.status === undefined) delete a.status;
    const { need, ...rest } = a;
    attempts.push(rest);
    try { this.onEvent?.({ type: "attempt", ...a }); } catch { /* a broken listener must not change the result */ }
  }
  #isOpen(key) { return (this.health.get(key)?.until ?? 0) > this.now(); }
  #fail(key, policy) {
    const h = this.health.get(key) ?? { count: 0, until: 0 };
    h.count++;
    if (h.count >= policy.breakerFailures) h.until = this.now() + policy.breakerMs;
    this.health.set(key, h);
  }
}
