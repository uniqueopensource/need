"""The Python command line interface."""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from . import NeedError, __version__, create_need
from .core import Need

HELP = """need - ask for a result, not an API

  need list [--keyless]              List providers, optionally only those needing no key
  need show <need>                   Show the inputs and outputs of a need
  need doctor                        Check need.json and show what is missing
  need plan <need> key=value ...     Show the request, but send nothing
  need call <need> key=value ...     Do it. Add --provider <id> to pick one

Use --idempotency-key <key> with plan or call to reuse a key for the same operation.
With plan or call, use text=@mail.txt for a UTF-8 file or text=@- for standard input.
Double the first @ for literal text (to=@@channel sends @channel). Values in --json stay literal.
For long or typed values use --json '{"amount": 500}'. Add --verbose to see each attempt."""


def usage(message: str) -> NeedError:
    return NeedError("usage", message)


def parse_args(argv: list[str]) -> tuple[list[str], dict[str, Any]]:
    rest: list[str] = []
    flags: dict[str, Any] = {}
    args = iter(argv)
    for a in args:
        if a == "--":
            rest.extend(args)
            break
        if not a.startswith("--"):
            rest.append(a)
        elif a in ("--verbose", "--help", "--version", "--keyless"):
            flags[a[2:]] = True
        elif a == "--idempotency-key":
            key = next(args, "")
            if not key.strip() or key.startswith("--"):
                raise usage("--idempotency-key needs a non-empty value")
            flags["idempotency_key"] = key
        elif a in ("--json", "--provider"):
            value = next(args, None)
            if value is None:
                raise usage(f"{a} needs a value")
            flags[a[2:]] = value
        else:
            raise usage(f"unknown option {a}")
    return rest, flags


def read_input(definition: dict[str, Any], pairs: list[str], raw_json: str | None) -> dict[str, Any]:
    value: dict[str, Any] = {}
    if raw_json:
        try:
            parsed = json.loads(raw_json)
        except ValueError as e:
            raise usage(f"--json is not valid JSON: {e}") from e
        if not isinstance(parsed, dict):
            raise usage("--json must be an object")
        value = parsed
    stdin: bytes | None = None
    for pair in pairs:
        k, sep, raw = pair.partition("=")
        if not sep or not k:
            raise usage(f'"{pair}" must look like key=value')
        if raw.startswith("@@"):
            raw = raw[1:]
        elif raw.startswith("@") and len(raw) > 1:
            path = raw[1:]
            try:
                if path == "-":
                    if stdin is None:
                        stdin = sys.stdin.buffer.read()
                    data = stdin
                else:
                    data = Path(path).read_bytes()
                raw = data.decode("utf-8-sig")
            except FileNotFoundError as e:
                raise usage(f'file "{path}" not found for {k}. Use @@ for a literal @') from e
            except (OSError, UnicodeError) as e:
                source = "standard input" if path == "-" else f'file "{path}"'
                raise usage(f"cannot read {source} as UTF-8 for {k}. Use @@ for a literal @") from e
        kind = definition.get("input", {}).get("properties", {}).get(k, {}).get("type")
        if kind in ("number", "integer"):
            try:
                number = float(raw)
                value[k] = (int(number) if number.is_integer() else number) if math.isfinite(number) else raw
            except (ValueError, OverflowError):
                value[k] = raw
        elif kind == "array":
            previous = value.get(k, [])
            value[k] = [*(previous if isinstance(previous, list) else [previous]), raw]
        else:
            value[k] = raw
    return value


def list_needs(n: Need, keyless: bool = False) -> None:
    needs, providers = n.registry["needs"], n.registry["providers"]
    width = max(map(len, needs))
    for name, definition in needs.items():
        labels = []
        for k, p in providers.items():
            if name not in p["implements"] or (keyless and p.get("secrets")):
                continue
            request = p["implements"][name]["request"]
            base = p.get("settings", {}).get("baseUrl", {}).get("default", "")
            local = "exec" in request or "mcp" in request or base.startswith("http://localhost:")
            labels.append(k + ("" if p.get("secrets") else " [no key]") + (" [local]" if local else ""))
        if not labels:
            continue
        choices = ", ".join(labels)
        print(f'{name:<{width}}  {definition["title"]}\n{" " * width}  {choices}')


def show(n: Need, name: str | None) -> None:
    if not name:
        raise usage("usage: need show <need>")
    definition = n.registry["needs"].get(name)
    if not definition:
        raise usage(f'there is no need called "{name}". Run: need list')
    effects = {"read": "reads only", "write": "does something once", "money": "moves money, so it never changes provider by itself"}
    print(f'{name} - {definition["title"]}\nEffect: {effects[definition["effect"]]}')
    for part in ("input", "output"):
        print(f"\n{part.title()}")
        for k, spec in definition[part]["properties"].items():
            kind = spec["type"]
            kind = "/".join(kind) if isinstance(kind, list) else kind
            required = "required  " if k in definition[part].get("required", []) else " " * 10
            print(f'  {k:<18}{kind:<9}{required}{spec.get("description", "")}')
    if definition["input"].get("anyOf"):
        print("  Needs " + " or ".join(" and ".join(o["required"]) for o in definition["input"]["anyOf"]))
    print("\nProviders")
    for k, p in n.registry["providers"].items():
        if name in p["implements"]:
            missing = [s for s, d in p.get("secrets", {}).items() if not d.get("optional")]
            missing += [f"setting {s}" for s, d in p.get("settings", {}).items() if d.get("required")]
            print(f'  {k:<18}{", ".join(missing) or "no key needed"}')


def doctor(n: Need) -> int:
    chosen_path = os.environ.get("NEED_CONFIG")
    path = Path(chosen_path) if chosen_path else Path.cwd() / "need.json"
    exists = path.exists()
    print(f"Using {path}" if exists else "There is no need.json here, so Need picks providers that are ready")
    bad = 0
    for name in (n.config.get("use", {}) if exists else n.registry["needs"]):
        all_status = {s["provider"]: s for s in n.status(name)}
        chosen = n.config.get("use", {}).get(name)
        if not chosen:
            chosen = [k for k, s in all_status.items() if s["ready"]]
        elif isinstance(chosen, str):
            chosen = [chosen]
        ready = any(all_status.get(k, {}).get("ready") for k in chosen)
        bad += int(exists and not ready)
        print(f'{"ok     " if ready else "missing"} {name}')
        for k in chosen:
            s = all_status[k]
            missing = " and ".join(
                f'add "{k}" to {m} in need.json' if m.startswith("allow.") else m if m.startswith("unknown setting ") else f"set {m}" for m in s["missing"]
            )
            print(f'          {k}: ' + ("ready" if s["ready"] else missing))
        fields = n.registry["needs"][name]["input"]["properties"]
        if name in n.config.get("use", {}) and any(s.get("x-alias") == "contacts" for s in fields.values()):
            for contact, addresses in n.config.get("aliases", {}).get("contacts", {}).items():
                for k in chosen:
                    if k not in addresses:
                        print(f'          warning: "{contact}" has no address for {k} in need.json')
    if bad:
        print(f"\n{bad} need(s) cannot run yet.")
    return int(bool(bad))


def plan(n: Need, name: str, value: dict[str, Any], provider: str | None, key: str | None) -> None:
    for p in n.plan(name, value, provider=provider, idempotency_key=key):
        if not p["ready"]:
            print(f'{p["provider"]}: not ready. {p["problem"]}\n')
            continue
        r = p["request"]
        target = f'{r["method"]} {r["url"]}' if r["kind"] == "http" else " ".join(r["command"])
        print(f'{p["provider"]}: {target}')
        for k, v in r.get("headers", {}).items():
            print(f"  {k}: {v}")
        body = r.get("body", r.get("stdin"))
        if body is None and "args" in r:
            body = json.dumps(r["args"], ensure_ascii=False, separators=(",", ":"))
        if body:
            print(f"\n  {body}")
        print()
    print("Nothing was sent.")


def event(e: dict[str, Any]) -> None:
    status = f' ({e["status"]})' if e.get("status") else ""
    print(f'{e["provider"]}: {e["code"]}{status} {e["durationMs"]} ms', file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args.pop(0) if args else "help"
    try:
        rest, flags = parse_args(args)
        if command in ("help", "--help", "-h") or flags.get("help"):
            print(HELP)
            return 0
        if command in ("version", "--version"):
            print(__version__)
            return 0
        if command not in ("list", "show", "doctor", "plan", "call"):
            raise usage(f'unknown command "{command}". Run: need help')
        if "idempotency_key" in flags and command not in ("plan", "call"):
            raise usage("--idempotency-key is only available for plan and call")
        if flags.get("keyless") and command != "list":
            raise usage("--keyless is only available for list")
        n = create_need(on_event=event if flags.get("verbose") and command == "call" else None)
        if command == "list":
            list_needs(n, flags.get("keyless", False))
        elif command == "show":
            show(n, rest[0] if rest else None)
        elif command == "doctor":
            return doctor(n)
        else:
            if not rest:
                raise usage(f"usage: need {command} <need> key=value ...")
            name, *pairs = rest
            value = read_input(n.registry["needs"].get(name, {}), pairs, flags.get("json"))
            provider = flags.get("provider")
            key = flags.get("idempotency_key")
            if command == "plan":
                plan(n, name, value, provider, key)
            else:
                result = n.call(name, value, provider=provider, idempotency_key=key)
                print(json.dumps(result.output, ensure_ascii=False, indent=2))
        return 0
    except NeedError as e:
        print(f"need: {e.message}", file=sys.stderr)
        if e.outcome == "unknown":
            print("The result is unclear. Do not repeat this before you check.", file=sys.stderr)
        return 2 if e.code == "usage" else 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
