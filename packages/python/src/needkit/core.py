from __future__ import annotations

import base64
import json
import random as _random
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

from .errors import NeedError, TransportError
from .schema import normalize, validate
from .template import MISSING, TemplateError, dumps, lookup, render, render_url, same, to_text
from .transports import exec_transport, http_transport, mcp_transport

LOCAL_HOST = re.compile(r"(localhost|127\.0\.0\.1|::1|[a-z0-9-]+\.localhost)", re.IGNORECASE)
DEFAULTS: dict[str, Any] = {"timeoutMs": 30_000, "retries": 2, "maxRetryAfterMs": 10_000, "maxBytes": 5_000_000, "breakerFailures": 5, "breakerMs": 30_000, "onUncertain": "stop"}
OPTIONS = {"timeout_ms": "timeoutMs", "deadline_ms": "deadlineMs", "retries": "retries", "max_retry_after_ms": "maxRetryAfterMs", "max_bytes": "maxBytes", "breaker_failures": "breakerFailures", "breaker_ms": "breakerMs", "on_uncertain": "onUncertain"}
CONFIG_KEYS = {"$schema", "use", "defaults", "providers", "aliases", "policy", "allow", "registry"}
TRANSIENT = {"timeout", "network", "provider_error", "rate_limited"}
HINT = {"auth_failed": "check the key and its permissions", "rate_limited": "the provider's rate limit was reached"}
_url_text = re.compile(r"[\x00-\x20\x7f\\]")
# Stands in for a secret in a plan. Its letters stay the same in a URL, a form and JSON, so it is always found again.
STAND_IN = "secret-hidden-by-need"


@dataclass
class Result:
    output: dict[str, Any]
    provider: str
    attempts: list[dict[str, Any]] = field(default_factory=list)
    duration_ms: float = 0


def _as_list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else [v]


def _bad(m: str) -> NeedError:
    return NeedError("bad_config", m)


def _valid_deadline(ms: Any) -> bool:
    return isinstance(ms, int) and not isinstance(ms, bool) and 1 <= ms <= 2_147_483_647


class _CallTimeout(NeedError):
    """An expired call budget stops failover, unlike a single transport timeout."""

    def __init__(self, name: str, pid: str, outcome: str = "not_done") -> None:
        super().__init__("timeout", "the call deadline expired", need=name, provider=pid, outcome=outcome)


def _suggest_needs(name: str, names: list[str], same_namespace: bool = True) -> list[str]:
    # Rank nearby names by edit distance, falling back to the same namespace.
    ranked: list[tuple[int, str]] = []
    for candidate in names:
        if abs(len(name) - len(candidate)) > 2:
            continue
        row = list(range(len(candidate) + 1))
        for i, ch in enumerate(name):
            next_row = [i + 1]
            for j, other in enumerate(candidate):
                next_row.append(min(row[j + 1] + 1, next_row[j] + 1, row[j] + int(ch != other)))
            row = next_row
        distance = row[-1]
        if distance <= 2:
            ranked.append((distance, candidate))
    if not ranked and same_namespace:
        return sorted(n for n in names if n.split(".")[0] == name.split(".")[0])[:3]
    return [candidate for _, candidate in sorted(ranked)[:3]]


def check_config(config: dict[str, Any], registry: dict[str, Any]) -> None:
    needs, providers = registry["needs"], registry["providers"]
    for k in config:
        if k not in CONFIG_KEYS:
            raise _bad(f'need.json has an unknown setting "{k}"')
    policy = config.get("policy", {})
    for k in policy:
        if k not in OPTIONS.values():
            raise _bad(f'need.json policy has an unknown setting "{k}"')
    if "deadlineMs" in policy and not _valid_deadline(policy["deadlineMs"]):
        raise _bad("need.json policy.deadlineMs must be an integer from 1 to 2147483647")
    for name, use in config.get("use", {}).items():
        if name not in needs:
            raise _bad(f'need.json uses "{name}", which is not a known need')
        ids = _as_list(use)
        if not ids:
            raise _bad(f'need.json lists no provider for "{name}"')
        for i in ids:
            if not isinstance(i, str) or i not in providers:
                raise _bad(f'need.json uses "{i}" for "{name}", which is not a known provider')
            if name not in providers[i]["implements"]:
                raise _bad(f'provider "{i}" cannot do "{name}"')
        if needs[name]["effect"] == "money" and len(ids) > 1:
            raise _bad(f'"{name}" moves money, so need.json must name exactly one provider for it')
    for i in config.get("providers", {}):
        if i not in providers:
            raise _bad(f'need.json configures "{i}", which is not a known provider')
    for group, entries in config.get("aliases", {}).items():
        if not isinstance(entries, dict):
            raise _bad(f"need.json aliases.{group} must be an object")
        for alias, addresses in entries.items():
            entry = f"need.json aliases.{group}.{alias}"
            if not isinstance(addresses, dict):
                raise _bad(f"{entry} must be an object")
            for pid in addresses:
                if pid not in providers:
                    raise _bad(f'{entry} uses "{pid}", which is not a known provider')
    for i in config.get("defaults", {}):
        if i not in needs:
            raise _bad(f'need.json sets defaults for "{i}", which is not a known need')


def _form(pairs: list[tuple[str, Any]]) -> str:
    # The same escaping as URLSearchParams in JavaScript.
    def enc(s: str) -> str:
        return quote_plus(s, safe="*").replace("~", "%7E")

    return "&".join(f"{enc(k)}={enc(to_text(one))}" for k, v in pairs for one in _as_list(v))


class Need:
    """Ask for a result, not an API.

    registry:   the registry bundle
    config:     the contents of need.json
    secret:     returns a secret by name, or None
    transports: replaces the "http", "exec" or "mcp" transport
    on_event:   called for each attempt. It never receives inputs or secrets
    """

    def __init__(self, *, registry: dict[str, Any], config: dict[str, Any] | None = None, secret: Callable[[str], str | None] = lambda name: None,
                 transports: dict[str, Callable[..., dict[str, Any]]] | None = None, on_event: Callable[[dict[str, Any]], None] | None = None,
                 now: Callable[[], float] = time.monotonic, wait: Callable[[float], None] = time.sleep, random: Callable[[], float] = _random.random) -> None:
        self.config = config or {}
        check_config(self.config, registry)
        self.registry, self.secret, self.on_event = registry, secret, on_event
        self.transports: dict[str, Callable[..., dict[str, Any]]] = {"http": http_transport, "exec": exec_transport, "mcp": mcp_transport, **(transports or {})}
        self._now, self._wait, self._random = now, wait, random
        self._health: dict[tuple[str, str], list[float]] = {}
        self._lock = threading.Lock()

    def __call__(self, name: str, input: dict[str, Any] | None = None, /, **options: Any) -> dict[str, Any]:
        """Do it, and return only the output."""
        return self.call(name, input, **options).output

    def call(self, name: str, input: dict[str, Any] | None = None, /, **options: Any) -> Result:
        """Do it, and return the output with the provider and every attempt."""
        started = self._now()
        definition, value, candidates, policy = self._prepare(name, input, options)
        deadline: float | None = started + policy["deadlineMs"] / 1000 if "deadlineMs" in policy else None

        def left() -> float:
            if deadline is None:
                return float("inf")
            # A wait equal to the remainder must not fit because of float noise.
            remaining = deadline - self._now()
            return min(remaining, round(remaining, 6))

        effect = definition["effect"]
        attempts: list[dict[str, Any]] = []
        key = options.get("idempotency_key") or (None if effect == "read" else str(uuid.uuid4()))
        last: NeedError | None = None
        unclear: NeedError | None = None
        for pid in [c for c in candidates if not self._is_open(c, name)] or candidates:
            try:
                output = self._try_provider(name, definition, pid, value, policy, key, attempts, left)
                return Result(output, pid, attempts, round((self._now() - started) * 1000, 3))
            except _CallTimeout as e:
                if unclear:
                    e.outcome, e.provider = "unknown", unclear.provider
                last, unclear = e, None
                break
            except NeedError as e:
                last = e
                if e.outcome == "unknown":
                    unclear = unclear or e
                if effect == "money":
                    break
                if effect == "write" and e.outcome != "not_done" and not (e.outcome == "unknown" and policy["onUncertain"] == "failover"):
                    break
        error = unclear or last
        assert error
        error.attempts = attempts
        if error.outcome == "unknown":
            error.message += f". It may already have been done, so check {error.provider} before you try again"
        elif not isinstance(error, _CallTimeout) and len(candidates) > 1 and error.outcome == "not_done":
            tried = ", ".join(f"{p}: {c}" for p, c in {a["provider"]: a["code"] for a in attempts}.items())
            raise NeedError("all_failed", f'no provider could do "{name}" ({tried}). Last problem: {error.message}', need=name, provider=error.provider, status=error.status, attempts=attempts) from error
        raise error

    def plan(self, name: str, input: dict[str, Any] | None = None, /, **options: Any) -> list[dict[str, Any]]:
        """Show the exact request each provider would get, with secrets hidden. Sends nothing."""
        definition, value, candidates, _ = self._prepare(name, input, options)
        key = options.get("idempotency_key") or "<new key per call>"
        out: list[dict[str, Any]] = []
        for pid in candidates:
            try:
                known = self._credentials(name, pid)
                self._build(name, definition, pid, value, key, known, dry=True)  # finds every problem a real call would have
                # The plan itself is built from stand-ins, so no real secret can be in it, whatever its letters are.
                shown = _stand_ins(self.registry["providers"][pid], name, list(known))
                _, _, request, hidden = self._build(name, definition, pid, value, key, shown, dry=True)
                out.append({"provider": pid, "ready": True, "request": json.loads(_redact(json.dumps(request, ensure_ascii=False), hidden))})
            except NeedError as e:
                out.append({"provider": pid, "ready": False, "problem": e.message, "code": e.code})
        return out

    def _trimmed_secret(self, name: str) -> str:
        value = self.secret(name)
        return str(value).strip() if value else ""

    def status(self, name: str | None = None) -> list[dict[str, Any]]:
        """Which providers can do a need, and what each one still lacks."""
        out = []
        for pid, p in self.registry["providers"].items():
            if name and name not in p["implements"]:
                continue
            missing = [s for s, d in p.get("secrets", {}).items() if not d.get("optional") and not self._trimmed_secret(s)]
            settings = self.config.get("providers", {}).get(pid, {}).get("settings", {})
            missing += [f"setting {s}" for s, d in p.get("settings", {}).items() if d.get("required") and s not in settings]
            for s in settings:
                if s not in p.get("settings", {}):
                    near = _suggest_needs(s, list(p.get("settings", {})), False)
                    missing.append(f'unknown setting "{s}"' + (f". Did you mean {' or '.join(near)}?" if near else ""))
            kinds = dict.fromkeys("exec" if "exec" in how["request"] else "mcp" if "mcp" in how["request"] else "http" for need, how in p["implements"].items() if not name or name == need)
            missing += [f"allow.{kind}" for kind in kinds if kind != "http" and pid not in self.config.get("allow", {}).get(kind, [])]
            out.append({"provider": pid, "needs": list(p["implements"]), "ready": not missing, "missing": missing, "keyless": all(d.get("optional") for d in p.get("secrets", {}).values())})
        return out

    def _prepare(self, name: str, input: dict[str, Any] | None, options: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str], dict[str, Any]]:
        definition = self.registry["needs"].get(name)
        if definition is None:
            near = _suggest_needs(str(name), list(self.registry["needs"]))
            raise NeedError("unknown_need", f'there is no need called "{name}"' + (f". Did you mean {' or '.join(near)}?" if near else ""), need=name)
        for k in options:
            if k not in OPTIONS and k not in ("provider", "idempotency_key"):
                raise NeedError("invalid_input", f'unknown option "{k}"', need=name)
        if input is not None and not isinstance(input, dict):
            raise NeedError("invalid_input", "the input must be an object", need=name)
        value = normalize(definition["input"], {**self.config.get("defaults", {}).get(name, {}), **(input or {})})
        errors = validate(definition["input"], value)
        if errors:
            raise NeedError("invalid_input", f"{name}: {'; '.join(errors)}", need=name, errors=errors)
        policy = {**DEFAULTS, **({"timeoutMs": definition["timeoutMs"]} if "timeoutMs" in definition else {}), **self.config.get("policy", {})}
        policy.update({OPTIONS[k]: v for k, v in options.items() if k in OPTIONS and v is not None})
        if "deadlineMs" in policy and not _valid_deadline(policy["deadlineMs"]):
            raise NeedError("invalid_input", "deadline_ms must be an integer from 1 to 2147483647", need=name)
        provider = options.get("provider")
        if provider:
            if name not in self.registry["providers"].get(provider, {}).get("implements", {}):
                raise NeedError("not_configured", f'provider "{provider}" cannot do "{name}"', need=name)
            candidates = [provider]
        elif name in self.config.get("use", {}):
            candidates = _as_list(self.config["use"][name])
        else:
            candidates = self._choose(name, definition)
        return definition, value, candidates, policy

    def _choose(self, name: str, definition: dict[str, Any]) -> list[str]:
        """With nothing in need.json: any ready provider may read, but only a single clear choice may act."""
        every = self.status(name)
        ready = [p for p in every if p["ready"]]
        keyed = [p["provider"] for p in ready if not p["keyless"]]
        if definition["effect"] == "read" and ready:
            return keyed + [p["provider"] for p in ready if p["keyless"]]
        if len(keyed) == 1:
            return keyed
        if keyed:
            why = f'{" and ".join(keyed)} are all ready. Choose one in need.json under "use"'
        else:
            why = "set the key for one of: " + "; ".join(p["provider"] + (f" ({', '.join(p['missing'])})" if p["missing"] else "") for p in every)
        raise NeedError("not_configured", f'no provider is chosen for "{name}": {why}', need=name)

    def _credentials(self, name: str, pid: str) -> dict[str, str]:
        known: dict[str, str] = {}
        missing = []
        for s, d in self.registry["providers"][pid].get("secrets", {}).items():
            v = self._trimmed_secret(s)
            if v:
                known[s] = v
            elif not d.get("optional"):
                missing.append(s)
        if missing:
            raise NeedError("missing_secret", f"{pid} needs {' and '.join(missing)}", need=name, provider=pid)
        return known

    def _build(self, name: str, definition: dict[str, Any], pid: str, value: dict[str, Any], key: str | None, known: dict[str, str], dry: bool = False) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
        p = self.registry["providers"][pid]
        how = p["implements"][name]

        def fail(code: str, message: str) -> NeedError:
            return NeedError(code, message, need=name, provider=pid)

        settings: dict[str, Any] = {}
        given = self.config.get("providers", {}).get(pid, {}).get("settings", {})
        for k in given:
            if k not in p.get("settings", {}):
                raise fail("bad_config", f'{pid} has no setting "{k}"')
        for k, d in p.get("settings", {}).items():
            v = given.get(k, d.get("default"))
            if v is not None:
                settings[k] = v
            elif d.get("required"):
                raise fail("not_configured", f'{pid} needs the setting "{k}" in need.json')

        # Names such as "Ravi" stand for a different address at each provider.
        values = dict(value)
        own_target = set()
        for f, s in definition["input"]["properties"].items():
            if "x-alias" not in s or f not in values:
                continue
            table = self.config.get("aliases", {}).get(s["x-alias"], {})
            done = []
            for v in _as_list(values[f]):
                if v in table:
                    if pid not in table[v]:
                        raise fail("unsupported_input", f'"{v}" has no address for {pid} in need.json')
                    if table[v][pid] is True:
                        own_target.add(f)
                    else:
                        v = table[v][pid]
                done.append(v)
            values[f] = done if isinstance(values[f], list) else done[0]
        for f in how.get("ignores", []):
            if f in values and f not in own_target:
                raise fail("unsupported_input", f'{pid} cannot use "{f}"')
        for f in how.get("requires", []):
            if f not in values:
                raise fail("unsupported_input", f'{pid} also needs "{f}"')

        ctx = {"input": values, "settings": settings, "secret": known}
        hidden = sorted({t for s in known.values() if len(s) >= 4 for t in (s, quote(s, safe="!'()*"))}, key=len, reverse=True)
        try:
            request = self._request(p, how, ctx, key)
        except TemplateError as e:
            raise fail("unsupported_input", f"{pid}: {_redact(str(e), hidden)}") from e
        auth = request.get("headers", {}).get("authorization", "")
        if auth.startswith("Basic "):
            hidden.insert(0, auth[6:])  # the key is still readable behind base64
        kind = request["kind"]
        if not dry and kind != "http" and pid not in self.config.get("allow", {}).get(kind, []):
            raise fail("not_allowed", f'{pid} runs a program on this computer. To permit it, add "{pid}" to allow.{kind} in need.json')
        return how, ctx, request, hidden

    def _request(self, p: dict[str, Any], how: dict[str, Any], ctx: dict[str, Any], key: str | None) -> dict[str, Any]:
        r = how["request"]
        if "exec" in r:
            stdin = render(r["exec"].get("stdin", MISSING), ctx)
            return {"kind": "exec", "command": [to_text(c) for c in render(r["exec"]["command"], ctx)], **({"stdin": stdin} if isinstance(stdin, str) else {})}
        if "mcp" in r:
            return {"kind": "mcp", "command": [to_text(c) for c in render(r["mcp"]["command"], ctx)], "tool": r["mcp"]["tool"], "args": render(r["mcp"].get("arguments", {}), ctx)}
        url = render_url(r["url"], ctx)
        if _url_text.search(url):
            raise TemplateError("the address is not a valid URL")
        url = url.split("#")[0]
        query = _form(list(render(r.get("query", {}), ctx).items()))
        if query:
            url += ("&" if "?" in url else "?") + query
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as e:
            raise TemplateError("the address is not a valid URL") from e
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise TemplateError("the address is not a valid URL")
        if "@" in parts.netloc:
            raise TemplateError("the address may not hold a user name or password")

        def host_of(u: Any) -> str:
            return f"{u.hostname}{f':{u.port}' if u.port and u.port != {'http': 80, 'https': 443}.get(u.scheme) else ''}"

        hosts = [h.lower() for h in p.get("hosts", [])]
        for k, d in p.get("settings", {}).items():
            if d.get("url") and ctx["settings"].get(k):
                try:
                    hosts.append(host_of(urlsplit(str(ctx["settings"][k]))))
                except ValueError as e:
                    raise TemplateError(f'the setting "{k}" is not a valid URL') from e
        if host_of(parts) not in hosts:
            raise TemplateError(f"requests may not go to {parts.hostname}{f':{port}' if port else ''}")
        if parts.scheme == "http" and not LOCAL_HOST.fullmatch(parts.hostname):
            chosen = any(d.get("url") and ctx["settings"].get(k) != d.get("default") and r["url"].startswith("{{settings." + k + "}}") for k, d in p.get("settings", {}).items())
            if not chosen:
                raise TemplateError("requests must use https")

        headers = {"accept": "application/json", "user-agent": "need/1.0 (+https://github.com/uniqueopensource/need)"}
        headers.update({k.lower(): to_text(v) for k, v in render(r.get("headers", {}), ctx).items()})
        if "basic" in r:
            pair = ":".join(str(render(r["basic"][part], ctx)) for part in ("user", "password"))
            headers["authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        body = None
        if "json" in r:
            body = dumps(render(r["json"], ctx))
            headers.setdefault("content-type", "application/json")
        elif "form" in r:
            body = _form(list(render(r["form"], ctx).items()))
            headers.setdefault("content-type", "application/x-www-form-urlencoded")
        elif "text" in r:
            t = render(r["text"], ctx)
            body = "" if t is MISSING else to_text(t)
            headers.setdefault("content-type", "text/plain; charset=utf-8")
        if how.get("idempotencyHeader") and key:
            headers[how["idempotencyHeader"].lower()] = key
        for k, v in headers.items():
            if re.search(r"[\r\n\0]", v):
                raise TemplateError(f'the header "{k}" may not hold a line break')
        return {"kind": "http", "method": r.get("method", "POST"), "url": url, "headers": headers, **({"body": body} if body is not None else {})}

    def _try_provider(self, name: str, definition: dict[str, Any], pid: str, value: dict[str, Any], policy: dict[str, Any],
                      key: str | None, attempts: list[dict[str, Any]], left: Callable[[], float]) -> dict[str, Any]:
        effect = definition["effect"]
        if left() <= 0:
            raise _CallTimeout(name, pid)
        try:
            built = self._build(name, definition, pid, value, key, self._credentials(name, pid))
        except NeedError as e:
            self._record(attempts, name, {"provider": pid, "code": e.code, "durationMs": 0})
            raise
        maybe_done = False
        n = 0
        while True:
            t0 = self._now()
            remaining = left()
            if remaining <= 0:
                raise _CallTimeout(name, pid, "unknown" if maybe_done else "not_done")
            timeout = min(policy["timeoutMs"] / 1000, remaining)
            try:
                output = self._once(name, definition, pid, built, timeout, policy["maxBytes"])
                self._record(attempts, name, {"provider": pid, "code": "ok", "durationMs": round((self._now() - t0) * 1000, 3)})
                with self._lock:
                    self._health.pop((pid, name), None)
                return output
            except NeedError as e:
                if effect == "read":
                    e.outcome = "not_done"  # asking twice changes nothing
                self._record(attempts, name, {"provider": pid, "code": e.code, **({"status": e.status} if e.status is not None else {}), "durationMs": round((self._now() - t0) * 1000, 3)})
                if e.code in TRANSIENT:
                    self._fail(pid, name, policy)
                if e.outcome == "unknown":
                    maybe_done = True
                # One unclear attempt stays unclear, even when a later attempt is plainly refused.
                if maybe_done and e.outcome == "not_done":
                    e.outcome = "unknown"
                if left() <= 0 and e.outcome != "done":
                    raise _CallTimeout(name, pid, e.outcome) from e
                safe = effect == "read" or e.outcome == "not_done" or bool(built[0].get("idempotencyHeader"))
                delay = e.retry_after if e.retry_after is not None else min(5.0, 0.25 * 2**n) * (0.5 + self._random() / 2)
                if e.code not in TRANSIENT or not safe or n >= policy["retries"] or delay * 1000 > policy["maxRetryAfterMs"]:
                    raise
                if delay >= left():
                    raise
            self._wait(delay)
            n += 1

    def _once(self, name: str, definition: dict[str, Any], pid: str, built: tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str]], timeout: float, max_bytes: int) -> dict[str, Any]:
        how, ctx, request, hidden = built
        kind = request["kind"]

        def fail(code: str, message: str, **more: Any) -> NeedError:
            return NeedError(code, _redact(message, hidden), need=name, provider=pid, **more)

        try:
            res = self.transports[kind](**{k: v for k, v in request.items() if k != "kind"}, timeout=timeout, max_bytes=max_bytes)
        except TransportError as e:
            code = {"timeout": "timeout", "too_large": "bad_output"}.get(e.kind, "network")
            raise fail(code, f"{pid}: {e}", outcome="unknown" if e.sent else "not_done") from e
        body = res["body"] if "body" in res else _parse_body(res.get("text", ""))
        headers = {k.lower(): v for k, v in (res.get("headers") or {}).items()}
        s = res["status"]
        seen = {"input": ctx["input"], "settings": ctx["settings"], "body": body, "headers": headers, "status": s, "maps": how.get("maps")}
        ok = s == 0 if kind == "exec" else 200 <= s < 300
        met = "success" not in how or same(lookup(seen, how["success"]["path"]), how["success"]["equals"])

        if not ok or not met:
            code, outcome = "rejected", "not_done"
            if kind == "exec" and not ok:
                code, outcome = "provider_error", "unknown"
            elif ok:
                pass
            elif s in (401, 403):
                code = "auth_failed"
            elif s == 429:
                code = "rate_limited"
            elif s == 408:
                code, outcome = "timeout", "unknown"
            elif s >= 500 or s < 400:
                code, outcome = "provider_error", "unknown"
            errors = how.get("errors", {})
            given = lookup(seen, errors["code"]) if errors.get("code") else MISSING
            if given is not MISSING and to_text(given) in errors.get("map", {}):
                code = errors["map"][to_text(given)]
                outcome = "unknown" if code == "provider_error" else "not_done"
            said = render(errors["message"], seen) if errors.get("message") else MISSING
            if said is MISSING:
                said = body if isinstance(body, str) else HINT.get(code, "")
            said = re.sub(r"\s+", " ", to_text(said)).strip()[:500]
            what = (("refused the request" if ok else f"answered {s}") if kind == "http" else f"exited with code {s}" if kind == "exec" else "reported a failure")
            error = fail(code, f"{pid} {what}{f': {said}' if said else ''}", outcome=outcome, status=s)
            error.retry_after = _retry_after(headers.get("retry-after"))
            raise error

        unknown_form = f"{pid} replied in a form this version of Need does not know"
        try:
            output = render(how.get("output", {}), seen)
        except TemplateError as e:
            raise fail("bad_output", f"{unknown_form}: {e}", outcome="done", status=s) from e
        problems = validate(definition["output"], output, "output")
        if problems:
            raise fail("bad_output", f"{unknown_form}: {'; '.join(problems)}", outcome="done", status=s, errors=problems)
        return dict(output)

    def _record(self, attempts: list[dict[str, Any]], name: str, attempt: dict[str, Any]) -> None:
        attempts.append(attempt)
        if self.on_event:
            try:
                self.on_event({"type": "attempt", "need": name, **attempt})
            except Exception:  # noqa: BLE001, S110 - a broken listener must not change the result
                pass

    def _is_open(self, pid: str, name: str) -> bool:
        with self._lock:
            return self._health.get((pid, name), [0, 0])[1] > self._now()

    def _fail(self, pid: str, name: str, policy: dict[str, Any]) -> None:
        with self._lock:
            h = self._health.setdefault((pid, name), [0, 0])
            h[0] += 1
            if h[0] >= policy["breakerFailures"]:
                h[1] = self._now() + policy["breakerMs"] / 1000


def _stand_ins(provider: dict[str, Any], name: str, wanted: list[str]) -> dict[str, str]:
    """A harmless value for each secret. One that is a whole web address becomes an address at the provider's own host."""
    whole = re.match(r"\{\{\s*secret\.(\w+)", provider["implements"][name]["request"].get("url", ""))
    host = next(iter(provider.get("hosts", [])), "")
    return {k: f"https://{host}/{STAND_IN}" if whole and whole[1] == k else STAND_IN for k in wanted}


def _redact(text: str, hidden: list[str]) -> str:
    for s in hidden:
        text = text.replace(s, "[secret]")
    return text


def _parse_body(text: str) -> Any:
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return text


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", value, re.ASCII):
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError):
        return None
