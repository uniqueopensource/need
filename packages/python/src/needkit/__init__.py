"""Ask for a result, not an API."""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from importlib import resources
from pathlib import Path
from typing import Any

from .core import Need, Result
from .errors import NeedError, TransportError
from .lint import lint_provider
from .schema import validate

__all__ = ["Need", "NeedError", "Result", "TransportError", "aneed", "create_need", "need"]
__version__ = "1.0.0rc2"


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except OSError as e:
        raise NeedError("bad_config", f"cannot read {path} ({type(e).__name__})") from e
    except ValueError as e:
        raise NeedError("bad_config", f"{path} is not valid JSON: {e}") from e


def _env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text("utf-8-sig").splitlines():
        m = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)", line.strip())
        if m:
            v = m.group(2).strip()
            quoted = re.match(r"^([\"'])(.*?)\1\s*(?:#|$)", v)
            out[m.group(1)] = quoted.group(2) if quoted else re.split(r"\s#", v, maxsplit=1)[0].strip()
    return out


def load_registry(config: dict[str, Any], folder: Path) -> dict[str, Any]:
    bundle: dict[str, Any] = json.loads((resources.files(__package__) / "registry.json").read_text("utf-8"))
    updated = folder / ".need" / "registry.json"
    key = config.get("registry", {}).get("publicKey")
    if key and updated.exists():
        from ._ed25519 import check_signature

        data = updated.read_bytes()
        if not check_signature(data, updated.with_name("registry.json.sig").read_text(), key):
            raise NeedError("bad_config", f'{updated} does not match its signature. Delete the .need folder and run "need update"')
        newer = json.loads(data)
        if newer["serial"] > bundle["serial"]:
            bundle = newer
    if bundle["format"] != 1:
        raise NeedError("bad_config", "this registry needs a newer version of Need")
    for local in config.get("registry", {}).get("local", []):
        try:
            files = sorted(file for file in (folder / local).iterdir() if file.name.endswith(".json"))
        except (OSError, ValueError) as e:
            raise NeedError("bad_config", f'cannot read local provider folder "{local}"') from e
        for file in files:
            p = _read(file)
            if isinstance(p, dict):
                p.pop("$schema", None)
            problems = validate(bundle["schemas"]["provider"], p, file.stem)
            if not problems:
                problems = lint_provider(file.stem, p, bundle["needs"])
            if problems:
                raise NeedError("bad_config", f"{Path(local) / file.name}: {'; '.join(problems)}")
            bundle["providers"][file.stem] = p
    return bundle


def create_need(config: dict[str, Any] | str | Path | None = None, **options: Any) -> Need:
    """Make a Need from need.json, .env and the installed registry."""
    folder = Path.cwd()
    if not isinstance(config, dict):
        chosen = config or os.environ.get("NEED_CONFIG")
        path = Path(chosen) if chosen else folder / "need.json"
        if chosen and not path.exists():
            raise NeedError("bad_config", f"cannot find {path}")
        folder = path.resolve().parent
        config = _read(path) if path.exists() else {}
    registry = options.pop("registry", None) or load_registry(config if isinstance(config, dict) else {}, folder)
    if "schemas" in registry:
        errors = validate(registry["schemas"]["config"], config, "need.json")
        if errors:
            raise NeedError("bad_config", "; ".join(errors))
    file = _env_file(folder / ".env")
    options.setdefault("secret", lambda name: os.environ.get(name) or file.get(name))
    return Need(registry=registry, config=config, **options)


_shared: Need | None = None
_lock = threading.Lock()


def need(name: str, input: dict[str, Any] | None = None, /, **options: Any) -> dict[str, Any]:
    """Do something by name: need("message.send", {"to": "Ravi", "text": "Order ready"})."""
    global _shared
    with _lock:
        if _shared is None:
            _shared = create_need()
    return _shared(name, input, **options)


async def aneed(name: str, input: dict[str, Any] | None = None, /, **options: Any) -> dict[str, Any]:
    """The same as need(), for async code. The call runs in a worker thread."""
    return await asyncio.to_thread(need, name, input, **options)
