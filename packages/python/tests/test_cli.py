from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import needkit

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / "packages/js/bin/need.js"
SOURCE = ROOT / "packages/python/src"


class CliTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dir = Path(self.folder.name)
        registry = needkit.load_registry({}, self.dir)
        keys = {k for p in registry["providers"].values() for k in p.get("secrets", {})}
        self.env = {k: v for k, v in os.environ.items() if k not in keys and k != "NEED_CONFIG"}
        self.env["PYTHONPATH"] = str(SOURCE)

    def run_cli(self, *args, javascript=False, stdin=None):
        command = ["node", str(CLI)] if javascript else [sys.executable, "-m", "needkit.cli"]
        return subprocess.run([*command, *args], cwd=self.dir, env=self.env, input=stdin, capture_output=True, text=True, encoding="utf-8")

    def equal_commands(self, *args, status=0, stdin=None):
        python = self.run_cli(*args, stdin=stdin)
        self.assertEqual(python.returncode, status, python.stderr)
        # The Python tests also run on machines without Node.
        if shutil.which("node"):
            javascript = self.run_cli(*args, javascript=True, stdin=stdin)
            self.assertEqual(javascript.returncode, status, javascript.stderr)
            self.assertEqual(python.stdout, javascript.stdout)
        return python

    def test_list_and_show(self):
        self.assertIn("currency.rate", self.equal_commands("list").stdout)
        self.assertIn("Effect: reads only", self.equal_commands("show", "currency.rate").stdout)
        self.equal_commands("show", "unknown", status=2)

    def test_keyless_list(self):
        full = self.equal_commands("list").stdout
        self.assertIn("openweather", full)
        self.assertIn("open-meteo [no key]", full)
        filtered = self.equal_commands("list", "--keyless").stdout
        self.assertIn("frankfurter [no key]", filtered)
        self.assertIn("ollama [no key] [local]", filtered)
        self.assertNotIn("openweather", filtered)
        self.assertNotIn("email.send", filtered)
        self.equal_commands("doctor", "--keyless", status=2)

    def test_doctor_and_plan(self):
        (self.dir / "need.json").write_text(json.dumps({"use": {"message.send": "slack"}}), encoding="utf-8")
        self.assertIn("SLACK_BOT_TOKEN", self.equal_commands("doctor", status=1).stdout)
        (self.dir / ".env").write_text("SLACK_BOT_TOKEN=fake-secret\n", encoding="utf-8")
        self.assertIn("slack: ready", self.equal_commands("doctor").stdout)
        result = self.equal_commands("plan", "message.send", "to=C1", "text=a=b")
        self.assertIn("Nothing was sent.", result.stdout)
        self.assertNotIn("fake-secret", result.stdout)
        self.assertIn('"text":"a=b"', result.stdout)
        self.equal_commands("plan", "message.send", "--json", '{"to":"C1","text":"hello"}', "--provider", "slack")

    def test_plan_input_sources(self):
        self.env["SLACK_BOT_TOKEN"] = "fake-secret"
        args = ("plan", "message.send", "--provider", "slack", "to=@@channel")
        message = '@hello="world"\r\nsecond line\n'
        (self.dir / "my mail.txt").write_bytes(message.encode("utf-8-sig"))
        plan = self.equal_commands(*args, "text=@my mail.txt")
        self.assertIn('"channel":"@channel"', plan.stdout)
        self.assertIn('"text":' + json.dumps(message), plan.stdout)
        shared = self.equal_commands("plan", "message.send", "--provider", "slack", "to=@-", "text=@-", stdin="C1")
        self.assertIn('"channel":"C1"', shared.stdout)
        self.assertIn('"text":"C1"', shared.stdout)
        literal = self.equal_commands(*args, "--json", '{"text":"@missing.txt"}')
        self.assertIn('"text":"@missing.txt"', literal.stdout)
        (self.dir / "bad.txt").write_bytes(b"\xff")
        self.assertIn("UTF-8", self.equal_commands(*args, "text=@bad.txt", status=2).stderr)

    def test_contact_providers(self):
        path = self.dir / "need.json"
        path.write_text(json.dumps({"aliases": {"contacts": {"Ravi": {"slak": "private-address"}}}}), encoding="utf-8")
        bad = self.run_cli("doctor")
        self.assertNotEqual(bad.returncode, 0)
        self.assertRegex(bad.stderr, r"aliases\.contacts\.Ravi.*slak.*not a known provider")
        self.assertNotIn("private-address", bad.stderr)

        path.write_text(json.dumps({
            "use": {"message.send": ["slack", "discord"]},
            "aliases": {"contacts": {"Ravi": {"discord": True}, "Team": {"slack": "private-address", "discord": True}}},
        }), encoding="utf-8")
        self.env["SLACK_BOT_TOKEN"] = "fake-secret"
        text = self.equal_commands("doctor").stdout
        self.assertIn("slack: ready", text)
        self.assertIn('"Ravi" has no address for slack in need.json', text)
        self.assertEqual(text.count("has no address"), 1)
        self.assertNotIn("private-address", text)

    def test_doctor_unknown_provider_settings(self):
        config = {"use": {"email.send": "mailgun"},
                  "providers": {"mailgun": {"settings": {"domain": "example.com", "domian": "not-a-secret"}}}}
        path = self.dir / "need.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        (self.dir / ".env").write_text("MAILGUN_API_KEY=fake-secret\n", encoding="utf-8")
        bad = self.equal_commands("doctor", status=1)
        self.assertIn('mailgun: unknown setting "domian". Did you mean domain?', bad.stdout)
        self.assertNotIn("not-a-secret", bad.stdout)
        del config["providers"]["mailgun"]["settings"]["domian"]
        path.write_text(json.dumps(config), encoding="utf-8")
        self.assertIn("mailgun: ready", self.equal_commands("doctor").stdout)

    def test_doctor_local_permission(self):
        config = {"use": {"message.send": "mine"}, "registry": {"local": ["p"]}, "aliases": {"contacts": {"Team": {"mine": True}}}}
        (self.dir / "p").mkdir()
        (self.dir / "p" / "mine.json").write_text(json.dumps({
            "name": "Mine", "docs": "https://example.com",
            "implements": {"message.send": {
                "ignores": ["to"], "request": {"exec": {"command": ["example", "{{input.text}}"]}},
                "tests": [{"input": {"text": "hi"}, "request": {"command": ["example", "hi"]},
                           "response": {"status": 200}, "output": {}}],
            }},
        }), encoding="utf-8")
        path = self.dir / "need.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        result = self.equal_commands("doctor", status=1)
        self.assertIn('mine: add "mine" to allow.exec in need.json', result.stdout)
        config["allow"] = {"exec": ["mine"]}
        path.write_text(json.dumps(config), encoding="utf-8")
        self.assertIn("mine: ready", self.equal_commands("doctor").stdout)

    def test_call(self):
        requests = []
        keys = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                keys.append(self.headers.get("Idempotency-Key"))
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.dir / "need.json").write_text(json.dumps({
            "use": {"message.send": "mattermost"},
            "providers": {"mattermost": {"settings": {"baseUrl": f"http://127.0.0.1:{server.server_port}"}}},
        }), encoding="utf-8")
        (self.dir / ".env").write_text("MATTERMOST_HOOK_ID=fake-secret\n", encoding="utf-8")
        result = self.equal_commands("call", "message.send", "to=C1", "text=hello")
        self.assertEqual(json.loads(result.stdout), {})
        self.assertTrue(requests)
        self.assertTrue(all(r == {"channel": "C1", "text": "hello"} for r in requests))
        self.assertTrue(all(key is None for key in keys))

        requests.clear()
        missing = self.equal_commands("call", "message.send", "to=C1", "text=@missing.txt", status=2)
        self.assertIn('file "missing.txt" not found for text', missing.stderr)
        self.assertEqual(requests, [])
        (self.dir / "mail.txt").write_bytes(b"one\r\ntwo\n")
        self.equal_commands("call", "message.send", "to=C1", "text=@mail.txt")
        self.equal_commands("call", "message.send", "to=@@channel", "text=@-", stdin="@from stdin")
        count = 2 if shutil.which("node") else 1
        self.assertEqual(requests, [{"channel": "C1", "text": "one\r\ntwo\n"}] * count
                         + [{"channel": "@channel", "text": "@from stdin"}] * count)

        # A local provider that supports idempotency, using the same loopback server.
        provider = json.loads((ROOT / "registry/providers/mattermost.json").read_text(encoding="utf-8"))
        provider["implements"]["message.send"]["idempotencyHeader"] = "Idempotency-Key"
        (self.dir / "p").mkdir()
        (self.dir / "p" / "localhook.json").write_text(json.dumps(provider), encoding="utf-8")
        (self.dir / "need.json").write_text(json.dumps({
            "registry": {"local": ["p"]}, "use": {"message.send": "localhook"},
            "providers": {"localhook": {"settings": {"baseUrl": f"http://127.0.0.1:{server.server_port}"}}},
        }), encoding="utf-8")
        keys.clear()
        args = ("message.send", "to=C1", "text=hello", "--idempotency-key")
        self.assertIn("idempotency-key: order-12", self.equal_commands("plan", *args, "order-12").stdout)
        for values in [(), ("",), ("  ",), ("--verbose",)]:
            self.assertIn("--idempotency-key needs", self.equal_commands("call", *args, *values, status=2).stderr)
        self.assertEqual(keys, [])
        self.equal_commands("call", *args, "order-12")
        self.assertEqual(keys, ["order-12"] * (2 if shutil.which("node") else 1))

    def test_usage(self):
        for args in [("nope",), ("plan",), ("call",), ("plan", "currency.rate", "oops"), ("list", "--unknown")]:
            self.equal_commands(*args, status=2)
        self.assertIn("need list", self.run_cli("--help").stdout)
