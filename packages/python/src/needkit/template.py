"""The provider template language: data in, data out. No code runs, ever."""
from __future__ import annotations

import base64
import json
import math
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import quote


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()
EXPR = re.compile(r"\{\{([^{}]+)\}\}")
NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_:-]+")
INDEX = re.compile(r"[0-9]+")


class TemplateError(Exception):
    pass


class SafePath:
    def __init__(self, text: str, raw: bool = False) -> None:
        self.text, self.raw = text, raw


def lookup(ctx: Any, path: str) -> Any:
    v = ctx
    for key in path.split("."):
        if isinstance(v, dict):
            if key not in v:
                return MISSING
            v = v[key]
        elif isinstance(v, list):
            if not INDEX.fullmatch(key) or int(key) >= len(v):
                return MISSING
            v = v[int(key)]
        else:
            return MISSING
    return MISSING if v is None else v


def dumps(v: Any) -> str:
    """JSON text exactly as JavaScript writes it."""
    if isinstance(v, bool) or v is None or isinstance(v, (int, str)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, float):
        return to_text(v) if math.isfinite(v) else "null"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(dumps(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(str(k), ensure_ascii=False) + ":" + dumps(x) for k, x in v.items()) + "}"
    raise TemplateError(f"cannot turn {type(v).__name__} into JSON")


def to_text(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v == 0:
            return "0"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        if 1e-6 <= abs(v) < 1e21:
            return format(Decimal(repr(v)), "f")
        return re.sub(r"e([+-])0*(\d)", r"e\1\2", repr(v))
    return dumps(v)


def _number(v: Any) -> int | float:
    s = to_text(v).strip()
    if not NUMBER.fullmatch(s):
        raise TemplateError(f'"{s[:40]}" is not a number')
    f = float(s)
    return int(f) if f.is_integer() and abs(f) < 2**53 else f


def _get(v: Any, arg: str | None, ctx: Any) -> Any:
    key = lookup(ctx, arg or "")
    return MISSING if key is MISSING else lookup({"v": v}, f"v.{to_text(key)}")


def _address(v: Any) -> tuple[str, str]:
    """Split "Asha <asha@example.com>". Plain string steps, so a strange input cannot make it slow."""
    text = to_text(v).strip()
    at = text.rfind("<")
    email = text[at + 1 : -1].strip() if at >= 0 and text.endswith(">") else ""
    if not email:
        return text, ""
    name = text[:at].strip()
    if len(name) > 1 and name[0] == name[-1] == '"':
        name = name[1:-1].strip()
    return email, name


def _token(v: Any) -> SafePath:
    if not TOKEN.fullmatch(to_text(v)):
        raise TemplateError("the token holds a character that is not allowed")
    return SafePath(to_text(v), raw=True)


FILTERS: dict[str, Callable[[Any, str | None, Any], Any]] = {
    "string": lambda v, a, c: to_text(v),
    "number": lambda v, a, c: _number(v),
    "lower": lambda v, a, c: to_text(v).lower(),
    "upper": lambda v, a, c: to_text(v).upper(),
    "trim": lambda v, a, c: to_text(v).strip(),
    "json": lambda v, a, c: dumps(v),
    "base64": lambda v, a, c: base64.b64encode(to_text(v).encode()).decode(),
    "join": lambda v, a, c: (a if a is not None else ",").join(to_text(x) for x in v) if isinstance(v, list) else to_text(v),
    "remove": lambda v, a, c: to_text(v).replace(a, "") if a else to_text(v),
    "first": lambda v, a, c: (v[0] if v else MISSING) if isinstance(v, list) else v,
    "get": _get,
    "addr_email": lambda v, a, c: _address(v)[0],
    "addr_name": lambda v, a, c: _address(v)[1] or MISSING,
    "path": lambda v, a, c: SafePath(to_text(v)),
    "token": lambda v, a, c: _token(v),
}


def _parse(expr: str) -> tuple[str, list[tuple[str, str | None]]]:
    path, *rest = [s.strip() for s in expr.split("|")]
    filters: list[tuple[str, str | None]] = []
    for f in rest:
        name, colon, arg = f.partition(":")
        filters.append((name.strip() if colon else name, arg if colon else None))
    return path, filters


def references(node: Any) -> list[str]:
    """Collect template paths in first-use order, including paths read by filters."""
    paths: dict[str, None] = {}

    def visit(value: Any) -> None:
        if isinstance(value, str):
            for match in EXPR.finditer(value):
                path, filters = _parse(match[1])
                paths[path] = None
                for name, arg in filters:
                    if name in ("get", "else") and arg:
                        paths[arg] = None
                    if name not in ("default", "else") and name not in FILTERS:
                        raise TemplateError(f'unknown filter "{name}"')
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in ("$if", "$each", "$where"):
                    if key == "$where":
                        item = item.get("path") if isinstance(item, dict) else None
                    if not isinstance(item, str):
                        raise TemplateError(f"{key} needs a path")
                    paths[item] = None
                elif key != "$join":
                    visit(item)

    visit(node)
    return list(paths)


def _evaluate(expr: str, ctx: Any) -> Any:
    path, filters = _parse(expr)
    v = lookup(ctx, path)
    for name, arg in filters:
        if name == "default":
            if v is MISSING:
                v = arg or ""
        elif name == "else":
            if v is MISSING:
                v = lookup(ctx, arg or "")
        elif name not in FILTERS:
            raise TemplateError(f'unknown filter "{name}"')
        elif v is not MISSING:
            v = FILTERS[name](v, arg, ctx)
    return v


def same(a: Any, b: Any) -> bool:
    """Equality without Python's True == 1."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def render(node: Any, ctx: Any) -> Any:
    """Render a value. Object keys and list items whose value is missing are left out."""
    if isinstance(node, str):
        whole = EXPR.fullmatch(node)
        if whole:
            v = _evaluate(whole.group(1), ctx)
            return v.text if isinstance(v, SafePath) else v
        missing = False

        def fill(m: re.Match[str]) -> str:
            nonlocal missing
            v = _evaluate(m.group(1), ctx)
            if v is MISSING:
                missing = True
                return ""
            return v.text if isinstance(v, SafePath) else to_text(v)

        out = EXPR.sub(fill, node)
        return MISSING if missing else out
    if isinstance(node, list):
        return [v for v in (render(n, ctx) for n in node) if v is not MISSING]
    if not isinstance(node, dict):
        return node

    if "$if" in node:
        v = lookup(ctx, node["$if"])
        if v is MISSING or v is False or v == "" or v == []:
            return MISSING
        if "$then" in node:
            return render(node["$then"], ctx)
    if "$first" in node:
        for n in node["$first"]:
            v = render(n, ctx)
            if v is not MISSING:
                return v
        return MISSING
    if "$each" in node:
        items = lookup(ctx, node["$each"])
        if items is MISSING:
            return MISSING
        if not isinstance(items, list):
            raise TemplateError(f'"{node["$each"]}" is not a list')
        where = node.get("$where")
        if where:
            items = [i for i in items if same(lookup({**ctx, "item": i}, where["path"]), where["equals"])]
        done = [v for v in (render(node["$as"], {**ctx, "item": i}) for i in items) if v is not MISSING]
        if "$join" not in node:
            return done
        return node["$join"].join(to_text(v) for v in done) if done else MISSING
    rendered = {k: render(n, ctx) for k, n in node.items() if k != "$if"}
    return {k: v for k, v in rendered.items() if v is not MISSING}


def _segment(s: str) -> str:
    if s in ("", ".", ".."):
        raise TemplateError('a value used in a URL path may not be empty, "." or ".."')
    return quote(s, safe="!'()*")


def render_url(tpl: str, ctx: Any) -> str:
    """Render a URL. Values are percent-encoded, except one that starts the URL (a base address)."""

    def fill(m: re.Match[str]) -> str:
        v = _evaluate(m.group(1), ctx)
        if v is MISSING:
            raise TemplateError(f'the URL needs "{_parse(m.group(1))[0]}", which has no value')
        if m.start() == 0:
            return to_text(v).rstrip("/")
        if isinstance(v, SafePath):
            return v.text if v.raw else "/".join(_segment(s) for s in v.text.split("/"))
        return _segment(to_text(v))

    return EXPR.sub(fill, tpl)
