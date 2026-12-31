from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

import needkit
from needkit import Need, NeedError, create_need
from needkit._ed25519 import check_signature, verify

HI = {"to": "x", "text": "hi"}


@pytest.fixture
def serve():
    servers = []

    def start(action):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                action(self, body)

            def log_message(self, *a):
                pass

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servers.append(s)
        return f"http://127.0.0.1:{s.server_port}"

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def chat(url, **policy):
    return create_need({"use": {"message.send": "mattermost"}, "providers": {"mattermost": {"settings": {"baseUrl": url}}}, "policy": {"retries": 0, **policy}}, secret=lambda s: "hook-secret")


def answer(h, status=200, body=b"ok", headers=()):
    h.send_response(status)
    for k, v in headers:
        h.send_header(k, v)
    h.send_header("content-length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


def fails(call, code, outcome):
    with pytest.raises(NeedError) as e:
        call()
    assert (e.value.code, e.value.outcome) == (code, outcome), str(e.value)


def test_real_request(serve):
    got = []
    url = serve(lambda h, b: (got.append((h.path, b.decode())), answer(h)))
    assert chat(url)("message.send", {"to": "x", "text": "नमस्ते"}) == {}
    assert got == [("/hooks/hook-secret", '{"channel":"x","text":"नमस्ते"}')]


def test_refused():
    fails(lambda: chat("http://127.0.0.1:9")("message.send", HI), "network", "not_done")


def test_timeout(serve):
    url = serve(lambda h, b: time.sleep(0.5))
    fails(lambda: chat(url, timeoutMs=80)("message.send", HI), "timeout", "unknown")


def test_call_deadline_limits_a_pending_write(serve):
    url = serve(lambda h, b: time.sleep(0.5))
    fails(lambda: chat(url)("message.send", HI, deadline_ms=100), "timeout", "unknown")


def test_slow_drip_also_times_out(serve):
    def drip(h, b):
        h.send_response(200)
        h.end_headers()
        for _ in range(30):
            try:
                h.wfile.write(b"a")
                h.wfile.flush()
            except OSError:
                return
            time.sleep(0.03)

    t = time.monotonic()
    fails(lambda: chat(serve(drip), timeoutMs=150)("message.send", HI), "timeout", "unknown")
    assert time.monotonic() - t < 0.6


def test_dropped(serve):
    fails(lambda: chat(serve(lambda h, b: h.connection.close()))("message.send", HI), "network", "unknown")


def test_redirect_is_not_followed(serve):
    stolen = []
    thief = serve(lambda h, b: (stolen.append(1), answer(h)))
    url = serve(lambda h, b: answer(h, 307, b"", [("location", thief)]))
    fails(lambda: chat(url)("message.send", HI), "provider_error", "unknown")
    assert not stolen


def test_huge_reply(serve):
    fails(lambda: chat(serve(lambda h, b: answer(h, body=b"x" * 5000)), maxBytes=1000)("message.send", HI), "bad_output", "unknown")


@pytest.mark.parametrize("url", ["https://evil.example/x", "http://discord.com/api", "https://discord.com@evil.example/", "https://discord.com.evil.example/", "https://discord.com:444/", "not a url", "https://discord.com\\@evil.example/", "https://discord.com:x/"])
def test_secret_cannot_change_host(url):
    n = create_need({"use": {"message.send": "discord"}}, secret=lambda s: url, transports={"http": lambda **k: pytest.fail("sent")})
    fails(lambda: n("message.send", {"text": "hi"}), "unsupported_input", "not_done")


def test_plan_looks_the_same_whatever_the_key_is():
    registry = create_need({}).registry
    for pid, p in registry["providers"].items():
        for name, how in p["implements"].items():
            t, plans = how["tests"][0], set()
            for key in ("plain-key-1", "k9", 'pa"ss\\word', "a b+c/d=e!'()*~", "ключ"):
                def secret(s, key=key, p=p):
                    return f"https://{p['hosts'][0]}/{quote(key, safe='')}/" if s.endswith("WEBHOOK_URL") else key

                r = create_need({"providers": {pid: {"settings": t.get("settings", {})}}}, secret=secret).plan(name, t["input"], provider=pid)[0]
                if r["ready"]:
                    plans.add(json.dumps(r, ensure_ascii=False))
                else:
                    assert key not in r["problem"]
            assert len(plans) == 1, f"{pid} {name}: {plans}"


@pytest.mark.parametrize("project", ["../../user", "a/..", "a//b", "./x"])
def test_input_cannot_change_path(project):
    n = create_need({"use": {"issue.create": "github"}}, secret=lambda s: "tok", transports={"http": lambda **k: pytest.fail("sent")})
    fails(lambda: n("issue.create", {"project": project, "title": "t"}), "unsupported_input", "not_done")


def local(request, output):
    reg = needkit.load_registry({}, needkit.Path.cwd())
    reg["providers"]["mine"] = {"name": "Mine", "implements": {"message.send": {"request": request, "output": output, "tests": []}}}
    return Need(registry=reg, config={"use": {"message.send": "mine"}, "allow": {"exec": ["mine"], "mcp": ["mine"]}})


def test_exec_uses_no_shell():
    n = local({"exec": {"command": [sys.executable, "-c", "import sys,json;print(json.dumps({'id':sys.argv[1]}))", "{{input.text}}"]}}, {"id": "{{body.id}}"})
    assert n("message.send", {"text": "$(id); `x`"}) == {"id": "$(id); `x`"}
    n.config["allow"] = {}
    fails(lambda: n("message.send", {"text": "x"}), "not_allowed", "not_done")


SERVER = """
import sys, json
up = False
for l in sys.stdin:
    m = json.loads(l)
    def s(**o): print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **o}), flush=True)
    if m["method"] == "server/discover":
        s(result={"supportedVersions": ["2026-07-28"]}) if MODERN else s(error={"code": -32601, "message": "no"})
    elif m["method"] == "initialize": up = True; s(result={"protocolVersion": "2025-11-25"})
    elif m["method"] == "tools/call":
        if not MODERN and not up: s(error={"code": 1, "message": "not started"})
        elif m["params"]["arguments"]["text"] == "fail": s(result={"isError": True, "content": [{"type": "text", "text": "broken"}]})
        else: s(result={"content": [], "structuredContent": {"id": m["params"]["arguments"]["text"] + str("_meta" in m["params"])}})
"""


@pytest.mark.parametrize("modern", [True, False])
def test_mcp_client(modern):
    n = local({"mcp": {"command": [sys.executable, "-c", SERVER.replace("MODERN", str(modern))], "tool": "say", "arguments": {"text": "{{input.text}}"}}}, {"id": "{{body.data.id}}"})
    assert n("message.send", {"text": "yo"}) == {"id": f"yo{modern}"}
    fails(lambda: n("message.send", {"text": "fail"}), "provider_error", "unknown")


def test_ed25519():
    # RFC 8032, section 7.1, test 3
    pub = bytes.fromhex("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025")
    sig = bytes.fromhex("6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a")
    assert verify(pub, bytes.fromhex("af82"), sig)
    assert not verify(pub, bytes.fromhex("af83"), sig)
    assert not verify(pub, bytes.fromhex("af82"), sig[:-1] + b"\x7f")
    assert not check_signature(b"x", "not base64!", "zz")
    crypto = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    for i in range(12):
        k = crypto.Ed25519PrivateKey.generate()
        raw = k.public_key().public_bytes_raw()
        m = bytes([i]) * i
        assert verify(raw, m, k.sign(m))
        assert not verify(raw, m + b"!", k.sign(m))


def test_need_json_and_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(needkit, "_shared", None)
    (tmp_path / "need.json").write_text(json.dumps({"use": {"message.send": "slack"}}))
    (tmp_path / ".env").write_text("export SLACK_BOT_TOKEN='xoxb-9' # mine\n")
    n = create_need()
    assert n.status("message.send")[-2]["ready"] or any(p["provider"] == "slack" and p["ready"] for p in n.status("message.send"))
    (tmp_path / "need.json").write_text(json.dumps({"usee": {}}))
    fails(create_need, "bad_config", "not_done")


def test_async(monkeypatch):
    n = create_need({"use": {"message.send": "slack"}}, secret=lambda s: "k", transports={"http": lambda **k: {"status": 200, "text": '{"ok":true,"ts":"1"}'}})
    monkeypatch.setattr(needkit, "_shared", n)
    assert asyncio.run(needkit.aneed("message.send", HI)) == {"id": "1"}


def test_threads_share_one_client():
    n = create_need({"use": {"message.send": "slack"}}, secret=lambda s: "k", transports={"http": lambda **k: {"status": 200, "text": '{"ok":true}'}})
    done = []
    threads = [threading.Thread(target=lambda: done.append(n("message.send", HI))) for _ in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(done) == 40


def test_import_is_light():
    out = subprocess.run([sys.executable, "-X", "importtime", "-c", "import needkit"], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(needkit.Path(needkit.__file__).parents[1])}, check=True)
    assert "cryptography" not in out.stderr


def test_long_strange_input_is_quick():
    from needkit.template import TemplateError, render

    long, t = " " * 200_000, time.monotonic()
    for v in (f"{long}<", f'"{long}"{long}x', f"a{long}<b"):
        render("{{v | addr_email}}", {"v": v})
        render("{{v | addr_name}}", {"v": v})
    with pytest.raises(TemplateError):
        render("{{v | number}}", {"v": "1" * 200_000 + "x"})
    render("{{" + long, {})
    assert time.monotonic() - t < 1
    assert render("{{v | addr_name}}", {"v": ' "Rao, Asha" <a@x.com> '}) == "Rao, Asha"


def test_env_file_forms(tmp_path):
    (tmp_path / ".env").write_text("A=1 # note\nexport B = 'x # y' # z\n# C=3\nD=\nE=a#b\nF=\"q\n")
    assert needkit._env_file(tmp_path / ".env") == {"A": "1", "B": "x # y", "D": "", "E": "a#b", "F": '"q'}


def test_env_file_quotes_in_comments(tmp_path):
    path = tmp_path / ".env"
    path.write_text("""A="abc" # say "hi"
B='x # y' # say 'hi'
C=abc # say "hi"
D="a#b"
E="{"a":1}"
F='it's fine'
G="{"b":2}" # note "ignored"
""")
    assert needkit._env_file(path) == {"A": "abc", "B": "x # y", "C": "abc", "D": "a#b", "E": '{"a":1}', "F": "it's fine", "G": '{"b":2}'}
