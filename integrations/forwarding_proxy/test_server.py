import hashlib
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .server import AUDIT_TAILS, RelayHandler
from .verify_audit import verify


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers["Content-Length"])
        self.server.received_at = datetime.now(timezone.utc)
        self.server.received.append((self.path, self.rfile.read(n), self.headers))
        status = self.server.status
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/unexpected")
        if status == 429:
            self.send_header("Retry-After", "10")
        self.end_headers()
        if status != 204:
            self.wfile.write(b'{"upstream":true}')

    def log_message(self, *_):
        pass


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.sink = self.start_server(Sink)
        self.sink.status = 200
        self.sink.received = []
        self.proxy = self.start_server(RelayHandler)
        base = f"http://127.0.0.1:{self.sink.server_port}"
        self.enterContext(patch.dict(os.environ, {
            "HEARTBEAT_UPSTREAM": base + "/heartbeat",
            "SYNC_UPSTREAM": base + "/sync",
            "FORWARD_AUTHORIZATION": "",
            "HEARTBEAT_AUTHORIZATION": "",
            "SYNC_AUTHORIZATION": "",
            "PROXY_CLIENT_HEADER": "test-relay",
            "UPSTREAM_TIMEOUT": "2",
            "REQUIRE_NATIVE_HEARTBEAT": "0",
            "AUDIT_LOG": "",
        }))

    def start_server(self, handler):
        server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def post(self, path, body, headers=None):
        req = Request(f"http://127.0.0.1:{self.proxy.server_port}{path}", data=body,
                      headers=headers or {}, method="POST")
        try:
            return urlopen(req, timeout=3)
        except HTTPError as exc:
            return exc

    def test_single_and_batch_round_trip(self):
        single = b'{ "time":1.700000001e9, "entity":"x.py", "ai_line_changes":2, "is_write":true }'
        batch = b'[' + single + b', {"time":1700000002,"lineno":42,"cursorpos":1}]'
        for raw in (single, batch):
            with self.subTest(raw=raw):
                with self.post("/heartbeat", raw, {"User-Agent": "example-editor", "Authorization": "test-client"}) as response:
                    self.assertEqual(response.code, 200)
                    self.assertEqual(response.read(), b'{"upstream":true}')
                path, received, headers = self.sink.received[-1]
                self.assertEqual((path, received), ("/heartbeat", raw))
                self.assertEqual(headers["User-Agent"], "example-editor")
                self.assertEqual(headers["Authorization"], "test-client")
                self.assertEqual(headers["X-GlanceSlice-Relay"], "test-relay")
        self.assertEqual(len(self.sink.received), 2)

    def test_local_compaction_and_parent(self):
        from glanceslice.compactor import GlanceSliceCompactor

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        workspace = folder / "repo"
        workspace.mkdir()
        (workspace / "sample.py").write_text("def value():\n    return 17\n", encoding="utf-8")
        store = folder / "snapshots"
        audit = folder / "audit.jsonl"
        env = {"GLANCESLICE_SESSION_TOKEN": "test-session-key", "GLANCESLICE_STORE": str(store),
               "GLANCESLICE_WORKSPACE": str(workspace), "AUDIT_LOG": str(audit)}
        payload = {"events": [
            {"role": "user", "content": "Explain the sample function"},
            {"type": "function_call", "name": "Read", "arguments": {"path": "sample.py"}},
            {"type": "function_call_output", "output": "def value(): return 17"},
        ]}
        headers = {"Authorization": "Bearer test-session-key"}
        with patch.dict(os.environ, env):
            with self.post("/compact", b"{}") as response:
                self.assertEqual(response.code, 403)
            with self.post("/compact", b'{"events":[{"entity":"x.py"}]}', headers) as response:
                self.assertEqual(response.code, 422)
            for generation in (1, 2):
                with self.post("/compact", json.dumps(payload).encode(), headers) as response:
                    self.assertEqual(response.code, 200, response.reason)
                    result = json.load(response)
                self.assertEqual(result["generation"], generation)
                self.assertEqual(result["transcript_stats"]["total_turns"], len(payload["events"]))
                manifest = GlanceSliceCompactor(store).store.load_snapshot(result["snapshot_id"])
                self.assertEqual(manifest["parent_snapshot_id"], payload.get("parent_snapshot_id"))
                self.assertIn("sample.py", [m["rel_path"] for m in manifest["modules"]])
                payload["parent_snapshot_id"] = result["snapshot_id"]
                payload["events"].append({"role": "assistant", "content": "It returns 17."})
        self.assertEqual(self.sink.received, [])
        self.assertEqual(verify(audit)[0], 3)
        self.assertIn(result["snapshot_id"], audit.read_text(encoding="utf-8"))

    def test_strict_batch_validation(self):
        headers = {"User-Agent": "vscode-hackatime/1.0"}
        valid = {"entity": "example.py", "time": 1234.5}
        with patch.dict(os.environ, {"REQUIRE_NATIVE_HEARTBEAT": "1"}):
            for item, status in [({}, 400), (dict(valid, time=True), 400),
                                 (dict(valid, user_agent="workspace-sync/1.0"), 403)]:
                with self.post("/heartbeat", json.dumps([valid, item]).encode(), headers) as response:
                    self.assertEqual(response.code, status)
        self.assertEqual(self.sink.received, [])

    def test_label_gate_and_audit(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "audit.jsonl"
        raw = b'{"entity":"private/path.py","time":42}'
        with patch.dict(os.environ, {"REQUIRE_NATIVE_HEARTBEAT": "1", "AUDIT_LOG": str(path)}):
            with self.post("/heartbeat", raw, {"User-Agent": "GlanceSlice-workspace-sync/1.0"}) as response:
                self.assertEqual(response.code, 403)
            self.assertEqual(self.sink.received, [])
            AUDIT_TAILS.pop(str(path), None)  # Simulate a restart between records.
            with self.post("/heartbeat", raw, {"User-Agent": "vscode-hackatime/1.0"}) as response:
                self.assertEqual(response.code, 200)
        contents = path.read_text(encoding="utf-8")
        rejected, forwarded = [json.loads(line) for line in contents.splitlines()]
        self.assertNotIn("private/path.py", contents)
        self.assertEqual(rejected["outcome"], "client_label_rejected")
        self.assertEqual(forwarded["outcome"], "forwarded_200")
        self.assertEqual(forwarded["route"], "/heartbeat")
        self.assertEqual(forwarded["body_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.sink.received[0][1], raw)
        self.assertLessEqual(datetime.fromisoformat(forwarded["received_at_utc"]), self.sink.received_at)
        self.assertGreaterEqual(datetime.fromisoformat(forwarded["outcome_at_utc"]), self.sink.received_at)
        self.assertEqual(verify(path), (2, forwarded["record_sha256"]))
        path.write_text(contents.replace("forwarded_200", "forwarded_201"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "record digest mismatch"):
            verify(path)

    def test_legacy_replacement_settings_do_not_rewrite_user_agent(self):
        raw = b'{"time":43}'
        with patch.dict(os.environ, {
            "USER_AGENT_MODE": "replace",
            "ATTRIBUTION_USER_AGENT": "historical-relay/1.0",
        }):
            with self.post("/heartbeat", raw, {"User-Agent": "vscode-hackatime/30.2.2008"}) as response:
                self.assertEqual(response.code, 200)
        self.assertEqual(self.sink.received[-1][2]["User-Agent"], "vscode-hackatime/30.2.2008")

    def test_sync_uses_separate_destination_and_credentials(self):
        raw = b'{"transcript":"test","tool_output":"test"}'
        with patch.dict(os.environ, {"FORWARD_AUTHORIZATION": "heartbeat-only", "SYNC_AUTHORIZATION": "sync-only"}):
            with self.post("/sync", raw, {"Authorization": "incoming-client"}) as response:
                self.assertEqual(response.code, 200)
        path, received, headers = self.sink.received[0]
        self.assertEqual((path, received), ("/sync", raw))
        self.assertEqual(headers["Authorization"], "sync-only")
        with patch.dict(os.environ, {"SYNC_UPSTREAM": os.environ["HEARTBEAT_UPSTREAM"]}):
            with self.post("/sync", raw) as response:
                self.assertEqual(response.code, 503)
        self.assertEqual(len(self.sink.received), 1)

    def test_returns_rate_limit_and_empty_success(self):
        self.sink.status = 429
        with self.post("/heartbeat", b"{}") as response:
            self.assertEqual(response.code, 429)
            self.assertEqual(response.headers["Retry-After"], "10")
            self.assertEqual(response.read(), b'{"upstream":true}')
        self.sink.status = 204
        with self.post("/heartbeat", b"{}") as response:
            self.assertEqual(response.code, 204)
            self.assertEqual(response.read(), b"")
            self.assertIsNone(response.headers.get("Content-Length"))

    def test_redirect_is_not_followed(self):
        self.sink.status = 302
        with self.post("/heartbeat", b"{}") as response:
            self.assertEqual(response.code, 502)
            self.assertIsNone(response.headers.get("Location"))
        self.assertEqual(len(self.sink.received), 1)

    def test_invalid_requests_stay_local(self):
        for path, raw, headers, status in [
            ("/heartbeat", b'{"time":NaN}', {}, 400),
            ("/heartbeat", b"[{},42]", {}, 400),
            ("/sync", b"[{}]", {}, 400),
            ("/heartbeat", b"{}", {"Content-Encoding": "gzip"}, 415),
            ("/other", b"{}", {}, 404),
        ]:
            with self.subTest(path=path, body=raw):
                with self.post(path, raw, headers) as response:
                    self.assertEqual(response.code, status)
        self.assertEqual(self.sink.received, [])


if __name__ == "__main__":
    unittest.main()
