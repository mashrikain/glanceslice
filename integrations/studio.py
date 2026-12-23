"""Local HTTP server for GlanceSlice Studio v4 (with safe ID validation & install configs)."""

from __future__ import annotations

import json
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .anchor_store import AnchorStore
from .hooks import generate_install_configs
from .security import PathSecurityError, is_within_root, validate_safe_id

STUDIO_HTML_PATH = Path(__file__).resolve().parents[1] / "studio" / "index.html"


def serve_studio(store_root: str | Path, port: int = 8765) -> None:
    store = AnchorStore(store_root)
    code_dir = Path(__file__).resolve().parents[1]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send(200, STUDIO_HTML_PATH.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/snapshots":
                payload = json.dumps({"mode": "live", "snapshots": store.list_snapshots()}).encode("utf-8")
                self._send(200, payload, "application/json")
                return

            if path == "/api/configs":
                payload = json.dumps(generate_install_configs(code_dir, store.root)).encode("utf-8")
                self._send(200, payload, "application/json")
                return

            if path.startswith("/api/snapshot/"):
                raw_sid = path.split("/api/snapshot/", 1)[1]
                try:
                    sid = validate_safe_id(raw_sid, "snapshot_id")
                    data = store.load_snapshot(sid)
                    self._send(200, json.dumps(data).encode("utf-8"), "application/json")
                except (FileNotFoundError, PathSecurityError):
                    self._send(404, b'{"error":"not found"}', "application/json")
                return

            if path == "/api/expand":
                try:
                    snap_id = validate_safe_id(qs.get("snapshot_id", [""])[0], "snapshot_id")
                    q = qs.get("query", [""])[0]
                    res = store.expand(snap_id, q)
                    self._send(200, json.dumps(res).encode("utf-8"), "application/json")
                except PathSecurityError as exc:
                    self._send(400, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json")
                return

            if path == "/api/search":
                try:
                    snap_id = validate_safe_id(qs.get("snapshot_id", [""])[0], "snapshot_id")
                    q = qs.get("query", [""])[0]
                    res = store.search(snap_id, q)
                    self._send(200, json.dumps(res).encode("utf-8"), "application/json")
                except PathSecurityError as exc:
                    self._send(400, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json")
                return

            if path.startswith("/api/image/"):
                rel = path.split("/api/image/", 1)[1]
                target = (store.snapshots_dir / rel).resolve(strict=False)
                if is_within_root(target, store.snapshots_dir) and target.exists() and target.suffix == ".png":
                    self._send(200, target.read_bytes(), "image/png")
                else:
                    self._send(404, b"not found", "text/plain")
                return

            self._send(404, b"not found", "text/plain")

    server = HTTPServer(("127.0.0.1", port), Handler)
    print(f"GlanceSlice Studio v4 running at http://127.0.0.1:{port} (store: {store.root})")
    server.serve_forever()
