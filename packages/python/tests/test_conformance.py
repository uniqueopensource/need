from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from needkit import Need, NeedError, TransportError, load_registry

ROOT = Path(__file__).parents[3]
SUITE = json.loads((ROOT / "conformance/policy.json").read_text("utf-8"))


@pytest.mark.parametrize("c", SUITE["cases"], ids=lambda c: c["name"])
def test_policy(c):
    seen, waits, script = [], [], list(c["script"])
    elapsed = 100_000.0

    def wait(seconds):
        nonlocal elapsed
        waits.append(seconds)
        elapsed += seconds * 1000 + c.get("waitExtraMs", 0)

    def secret(name):
        nonlocal elapsed
        elapsed += c.get("secretMs", 0)
        return secrets.get(name)

    def http(**req):
        nonlocal elapsed
        seen.append(req)
        assert script, "sent more requests than expected"
        r = script.pop(0)
        elapsed += r.get("elapsedMs", 0)
        if "transport" in r:
            raise TransportError(r["transport"]["kind"], "x", r["transport"]["sent"])
        return {"status": r["status"], "headers": r.get("headers", {}), "text": json.dumps(r["json"])}

    secrets = c.get("secrets", SUITE["secrets"])
    x = c["expect"]
    result = error = None
    try:
        n = Need(registry=SUITE["registry"], config=c["config"], secret=secret, transports={"http": http}, wait=wait, now=lambda: elapsed / 1000)
        options = {"idempotency_key": c["idempotencyKey"]} if "idempotencyKey" in c else {}
        if "deadlineMs" in c:
            options["deadline_ms"] = c["deadlineMs"]
        result = n.call(c["need"], c["input"], **options)
    except NeedError as e:
        error = e
    assert [urlsplit(r["url"]).hostname.split(".")[0] for r in seen] == x["hosts"]
    if "error" in x:
        assert error is not None
        assert (error.code, error.outcome) == (x["error"]["code"], x["error"]["outcome"])
        if "lacks" in x["error"]:
            assert x["error"]["lacks"] not in str(error)
    else:
        assert error is None, error
        assert (result.provider, result.output) == (x["provider"], x["output"])
    if "to" in x:
        assert [json.loads(r["body"])["to"] for r in seen] == x["to"]
    if "waits" in x:
        assert waits == x["waits"]
    if "timeoutsMs" in x:
        assert [r["timeout"] * 1000 for r in seen] == pytest.approx(x["timeoutsMs"])
        assert len((error or result).attempts) == len(seen)
    if "uncertainProvider" in x:
        assert error.provider == x["uncertainProvider"]
    keys = [r["headers"].get("idempotency-key") for r in seen]
    if x.get("sameKey"):
        assert keys[0] and len(set(keys)) == 1
    if "key" in x:
        assert keys[0] == x["key"]


def test_breaker_is_per_provider_and_job():
    case = SUITE["breaker"]

    def http(**req):
        if req["url"] == case["failing"]:
            return {"status": 500, "headers": {}, "text": "{}"}
        return {"status": 200, "headers": {}, "text": json.dumps({"ok": True, "id": "1"})}

    n = Need(registry=SUITE["registry"], config=case["config"], secret=SUITE["secrets"].get, transports={"http": http}, now=lambda: 0)
    for call in case["calls"]:
        result = n.call(call["need"], {"text": "hi"})
        assert [a["provider"] for a in result.attempts] == call["providers"]


@pytest.mark.parametrize("key", ["", "  \t", "test-key \n"])
def test_trimmed_key_in_status_and_plan(key):
    n = Need(registry=SUITE["registry"], config={"use": {"note.send": "a"}}, secret=lambda name: key)
    status = next(p for p in n.status("note.send") if p["provider"] == "a")
    plan = n.plan("note.send", {"text": "hi"})[0]
    assert status["missing"] == ([] if key.strip() else ["A_KEY"])
    assert plan["ready"] == bool(key.strip())
    if not plan["ready"]:
        assert plan["code"] == "missing_secret"


@pytest.mark.parametrize("c", SUITE["status"]["cases"], ids=lambda c: c["name"])
def test_status(c):
    n = Need(registry={**SUITE["registry"], "providers": SUITE["status"]["providers"]}, config=c["config"])
    actual = {p["provider"]: {"ready": p["ready"], "missing": p["missing"]} for p in n.status(c.get("need"))}
    assert actual == c["expect"]


def test_local_registry_folder(tmp_path):
    case = SUITE["localRegistry"]
    config = {"registry": {"local": [case["folder"]]}}
    with pytest.raises(NeedError) as e:
        load_registry(config, tmp_path)
    assert {"code": e.value.code, "outcome": e.value.outcome, "message": e.value.message} == case["missing"]

    (tmp_path / case["folder"]).mkdir()
    assert load_registry(config, tmp_path) == load_registry({}, tmp_path)


@pytest.mark.parametrize("c", SUITE["suggestions"], ids=lambda c: c["need"])
def test_suggestions(c):
    registry = {"needs": {name: SUITE["registry"]["needs"]["note.send"] for name in c["names"]}, "providers": {}}
    n = Need(registry=registry)
    message = f'there is no need called "{c["need"]}"'
    if c["expected"]:
        message += f". Did you mean {' or '.join(c['expected'])}?"
    with pytest.raises(NeedError) as e:
        n.call(c["need"], {})
    assert (e.value.code, e.value.outcome, e.value.message) == ("unknown_need", "not_done", message)


def load(folder):
    return {f.stem: {k: v for k, v in json.loads(f.read_text("utf-8")).items() if k != "$schema"} for f in sorted((ROOT / "registry" / folder).glob("*.json"))}


REGISTRY = {"needs": load("needs"), "providers": load("providers")}
TESTS = [(p, n, i, t) for p, d in REGISTRY["providers"].items() for n, how in d["implements"].items() for i, t in enumerate(how["tests"], 1)]


@pytest.mark.parametrize("c", SUITE["generation"], ids=lambda c: c["name"])
def test_generation_reason(c):
    def reply(**req):
        return {"status": 200, "headers": {}, "text": json.dumps(c["body"])}

    n = Need(registry=REGISTRY, secret=lambda _: "test", transports={"http": reply})
    assert n("text.generate", {"model": "m1", "prompt": "Hi"}, provider=c["provider"]) == c["output"]


@pytest.mark.parametrize(("pid", "name", "i", "t"), TESTS, ids=[f"{p}-{n}-{i}" for p, n, i, _ in TESTS])
def test_provider(pid, name, i, t):
    sent = {}

    def reply(**req):
        sent.update(req)
        r = t["response"]
        return {"status": r["status"], "headers": r.get("headers", {}), "text": json.dumps(r["json"]) if "json" in r else r.get("text", "")}

    declared = REGISTRY["providers"][pid].get("secrets", {})
    n = Need(registry=REGISTRY, config={"providers": {pid: {"settings": t.get("settings", {})}}, "policy": {"retries": 0}},
             secret=lambda s: t.get("secrets", {}).get(s, f"TEST_{s}" if s in declared else None), transports={"http": reply})
    if "error" in t:
        with pytest.raises(NeedError) as e:
            n(name, t["input"], provider=pid)
        assert e.value.code == t["error"]
    else:
        assert n(name, t["input"], provider=pid) == t["output"]
    want = t.get("request")
    if want:
        if "url" in want:
            assert sent["url"] == want["url"]
            assert sent["method"] == want.get("method", "POST")
        for k, v in want.get("headers", {}).items():
            assert sent["headers"][k.lower()] == v
        if "json" in want:
            assert json.loads(sent["body"]) == want["json"]
        if "form" in want:
            assert dict(parse_qsl(sent["body"], keep_blank_values=True)) == want["form"]
