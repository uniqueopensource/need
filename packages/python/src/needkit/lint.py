"""Semantic checks for local providers, matching packages/js/src/lint.js."""
from __future__ import annotations

import re
from typing import Any

from .template import TemplateError, references

CODES = {"rejected", "auth_failed", "rate_limited", "provider_error", "timeout"}


def _check_references(at: str, provider: dict[str, Any], how: dict[str, Any], inputs: dict[str, Any]) -> list[str]:
    used = references(how["request"])
    used_later = references(how.get("output"))
    references(how.get("errors", {}).get("message"))
    problems = []
    for ref in used:
        root, dot, rest = ref.partition(".")
        # Match JavaScript's diagnostic for a bare root such as {{input}}.
        key = rest.partition(".")[0] if dot else "undefined"
        if root == "input" and key not in inputs:
            problems.append(f'{at}: the need has no input "{key}"')
        elif root == "secret" and key not in provider.get("secrets", {}):
            problems.append(f'{at}: the secret "{key}" is not declared')
        elif root == "settings" and key not in provider.get("settings", {}):
            problems.append(f'{at}: the setting "{key}" is not declared')
        elif root not in ("input", "secret", "settings", "item"):
            problems.append(f'{at}: a request cannot read "{ref}"')

    read = {ref.split(".")[1] for ref in used + used_later if ref.startswith("input.")}
    ignored = how.get("ignores", [])
    for key in inputs:
        if key not in read and key not in ignored:
            problems.append(f'{at}: never uses the input "{key}". Send it, or list it in ignores')
        if key in read and key in ignored:
            problems.append(f'{at}: lists "{key}" in ignores but also uses it')
    for key in ignored + how.get("requires", []):
        if key not in inputs:
            problems.append(f'{at}: the need has no input "{key}"')
    return problems


def lint_provider(pid: str, provider: dict[str, Any], needs: dict[str, Any]) -> list[str]:
    problems = []
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", pid):
        problems.append("the file name must use small letters, digits and hyphens")
    for name, how in provider["implements"].items():
        at = f"{pid} {name}"
        if name not in needs:
            problems.append(f'{at}: there is no need called "{name}"')
            continue
        req = how["request"]
        if len(req.keys() & {"url", "exec", "mcp"}) != 1:
            problems.append(f"{at}: request needs exactly one of url, exec or mcp")
        if len(req.keys() & {"json", "form", "text"}) > 1:
            problems.append(f"{at}: request may hold only one of json, form or text")

        try:
            problems.extend(_check_references(at, provider, how, needs[name]["input"]["properties"]))
        except TemplateError as e:
            problems.append(f"{at}: {e}")
            continue

        output = how.get("output", {})
        for key in needs[name]["output"].get("required", []):
            if key not in output:
                problems.append(f'{at}: output needs "{key}"')
        for key in output:
            if key not in needs[name]["output"]["properties"]:
                problems.append(f'{at}: the need has no output "{key}"')
        for code in how.get("errors", {}).get("map", {}).values():
            if not isinstance(code, str) or code not in CODES:
                problems.append(f'{at}: errors.map uses the unknown code "{code}"')

        url = req.get("url", "")
        if url.startswith("http:"):
            problems.append(f"{at}: the address must use https")
        base = re.match(r"\{\{settings\.(\w+)", url, re.ASCII)
        if base and not provider.get("settings", {}).get(base[1], {}).get("url"):
            problems.append(f'{at}: mark the setting "{base[1]}" with "url": true')
        if not any("request" in test and not test.get("error") for test in how["tests"]):
            problems.append(f"{at}: needs at least one test that checks the request and the output")
    return problems
