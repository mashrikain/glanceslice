from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .verify_audit import GENESIS, record_digest, verify
from .sessions import compact_session

LOG = logging.getLogger("glanceslice-forwarding-proxy")
MAX_BODY = 10 * 1024 * 1024
REQUEST_HEADERS = ("Content-Type", "Accept", "User-Agent")
RESPONSE_HEADERS = ("Content-Type", "Content-Encoding", "Retry-After", "WWW-Authenticate")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(ProxyHandler({}), NoRedirect())
AUDIT_LOCK = threading.Lock()
AUDIT_TAILS = {}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def upstream_target(value: str) -> tuple:
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname
            or url.username is not None or url.fragment):
        raise ValueError("Expected an HTTP(S) upstream URL without credentials or a fragment")
    return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80), url.path or "/"


def configuration_snapshot() -> dict:
    return {
        "heartbeat_upstream_configured": bool(_env("HEARTBEAT_UPSTREAM")),
        "sync_upstream_configured": bool(_env("SYNC_UPSTREAM")),
        "require_native_heartbeat": _env("REQUIRE_NATIVE_HEARTBEAT", "1"),
        "user_agent_mode": "preserve",
        "proxy_client_header": _env("PROXY_CLIENT_HEADER", "glanceslice-forwarder/1.0"),
        "max_body_bytes": MAX_BODY,
    }


class RelayHandler(BaseHTTPRequestHandler):
    server_version = "GlanceSliceSessionBridge/8.0"

    def do_POST(self) -> None:  # noqa: N802
        received_at = datetime.now(timezone.utc)
        routes = {
            "/heartbeat": _env("HEARTBEAT_UPSTREAM"),
            "/sync": _env("SYNC_UPSTREAM"),
        }
        upstream = routes.get(self.path)
        user_agent = self.headers.get("User-Agent", "")

        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1:
            self._reply(400, {"error": "expected exactly one Content-Length and no Transfer-Encoding"})
            return
        if not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            self._reply(400, {"error": "invalid Content-Length"})
            return
        length = int(lengths[0])
        if length > MAX_BODY:
            self._reply(413, {"error": "request body exceeds limit"})
            return
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("incomplete request body")
            if self.path == "/compact":
                token = _env("GLANCESLICE_SESSION_TOKEN")
                root = _env("GLANCESLICE_WORKSPACE")
                store = _env("GLANCESLICE_STORE")
                if not (token and root and store):
                    self._reply(404, {"error": "local compaction disabled"})
                    return
                supplied = self.headers.get("Authorization", "")
                if not secrets.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
                    self._reply(403, {"error": "invalid session credential"})
                    return
            elif not upstream:
                self._reply(404, {"error": "unknown route or upstream not configured"})
                return
            if self.headers.get("Content-Encoding", "identity").lower() != "identity":
                self._reply(415, {"error": "expected an uncompressed JSON request"})
                return
            strict = self.path == "/heartbeat" and _env("REQUIRE_NATIVE_HEARTBEAT", "1") != "0"
            if strict:
                claimed_agent = user_agent.lower()
                if (len(self.headers.get_all("User-Agent", [])) != 1
                        or "vscode-hackatime/" not in claimed_agent or "workspace-sync" in claimed_agent):
                    self._audit("client_label_rejected", body, user_agent, received_at)
                    self._reply(403, {"error": "heartbeat sender label is not allowed"})
                    return
            parsed = json.loads(body, parse_constant=reject_json_constant)
            if not isinstance(parsed, dict) and not (
                self.path == "/heartbeat" and isinstance(parsed, list)
                and parsed and all(isinstance(item, dict) for item in parsed)
            ):
                raise ValueError("invalid JSON payload shape")
            if strict:
                batch = parsed if isinstance(parsed, list) else [parsed]
                for item in batch:
                    if "workspace-sync" in str(item.get("user_agent", "")).lower():
                        self._audit("payload_label_rejected", body, user_agent, received_at)
                        self._reply(403, {"error": "conflicting heartbeat attribution"})
                        return
                    timestamp = item.get("time")
                    if (not isinstance(item.get("entity"), str) or not item["entity"].strip()
                            or type(timestamp) not in (int, float) or not 0 < timestamp < 253402300800):
                        raise ValueError("expected entity and Unix timestamp")
        except TimeoutError:
            self._reply(408, {"error": "request read timed out"})
            return
        except (ValueError, RecursionError):
            self._reply(400, {"error": "invalid or incomplete JSON payload"})
            return

        if self.path == "/compact":
            try:
                summary = compact_session(parsed, Path(root), Path(store))
            except ModuleNotFoundError as exc:
                self._audit("dependency_missing", body, user_agent, received_at)
                self._reply(503, {"error": "install the bridge requirements", "module": exc.name})
                return
            except (ValueError, FileNotFoundError, KeyError, TypeError):
                self._audit("session_invalid", body, user_agent, received_at)
                self._reply(422, {"error": "invalid session, workspace or parent"})
                return
            except Exception:
                self._audit("compaction_failed", body, user_agent, received_at)
                self._reply(500, {"error": "local GlanceSlice compaction failed"})
                return
            self._audit("compacted", body, user_agent, received_at, summary["snapshot_id"])
            self._reply(200, summary)
            return

        try:
            target = upstream_target(upstream)
            if self.path == "/sync" and routes["/heartbeat"]:
                if target == upstream_target(routes["/heartbeat"]):
                    raise ValueError("The sync and heartbeat upstream paths must be distinct")
            timeout = float(_env("UPSTREAM_TIMEOUT", "30"))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("UPSTREAM_TIMEOUT must be finite and positive")
        except ValueError as exc:
            LOG.warning("Invalid relay configuration: %s", exc)
            self._reply(503, {"error": "invalid relay configuration"})
            return

        request = Request(upstream, data=body, method="POST")
        for name in REQUEST_HEADERS:
            value = self.headers.get(name)
            if value:
                request.add_header(name, value)
        if not request.has_header("Content-type"):
            request.add_header("Content-Type", "application/json")
        request.add_header("X-GlanceSlice-Relay", _env("PROXY_CLIENT_HEADER", "glanceslice-forwarder/1.0"))
        if self.path == "/heartbeat":
            auth = _env("HEARTBEAT_AUTHORIZATION") or _env("FORWARD_AUTHORIZATION") or self.headers.get("Authorization")
        else:
            auth = _env("SYNC_AUTHORIZATION")
        if auth:
            request.add_header("Authorization", auth)
        try:
            try:
                response = OPENER.open(request, timeout=timeout)
            except HTTPError as exc:
                response = exc
            with response:
                status = response.code
                if 300 <= status < 400:
                    self._audit(f"redirect_rejected_{status}", body, user_agent, received_at)
                    self._reply(502, {"error": "unexpected upstream redirect", "upstream_status": status})
                    return
                response_body = response.read(MAX_BODY + 1)
                if len(response_body) > MAX_BODY:
                    self._audit(f"response_limit_{status}", body, user_agent, received_at)
                    self._reply(502, {"error": "upstream response exceeds limit"})
                    return
                if status != 204 and response.length not in (None, 0):
                    self._audit(f"response_incomplete_{status}", body, user_agent, received_at)
                    self._reply(502, {"error": "incomplete upstream response"})
                    return
                response_headers = [
                    (name, value) for name in RESPONSE_HEADERS
                    for value in response.headers.get_all(name, [])
                ]
        except (URLError, OSError, HTTPException, ValueError):
            self._audit("upstream_failure", body, user_agent, received_at)
            self._reply(502, {"error": "upstream request failed"})
            return
        self._audit(f"forwarded_{status}", body, user_agent, received_at)
        self._send(status, response_body, response_headers)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/healthz":
            self._reply(200, {"ok": True, "mode": "pass-through"})
        else:
            self._reply(404, {"error": "not found"})

    def _reply(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode(), [("Content-Type", "application/json")])

    def _send(self, status: int, data: bytes, headers: list) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        if status != 204:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if status != 204:
            self.wfile.write(data)

    def _audit(self, outcome: str, body: bytes, user_agent: str, received_at: datetime,
               snapshot_id: str | None = None) -> None:
        destination = _env("AUDIT_LOG")
        if not destination:
            return
        event = {
            "route": self.path,
            "outcome": outcome,
            "received_at_utc": received_at.isoformat(),
            "outcome_at_utc": datetime.now(timezone.utc).isoformat(),
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "body_bytes": len(body),
            "incoming_user_agent": user_agent,
        }
        if snapshot_id:
            event["snapshot_id"] = snapshot_id
        try:
            with AUDIT_LOCK:
                if destination not in AUDIT_TAILS:
                    try:
                        _, tail = verify(Path(destination))
                    except FileNotFoundError:
                        tail = GENESIS
                    AUDIT_TAILS[destination] = tail
                event["previous_record_sha256"] = AUDIT_TAILS[destination]
                record_hash = record_digest(event)
                event["record_sha256"] = record_hash
                try:
                    with open(destination, "a", encoding="utf-8") as audit:
                        audit.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                        audit.flush()
                        os.fsync(audit.fileno())
                except OSError:
                    AUDIT_TAILS.pop(destination, None)
                    raise
                AUDIT_TAILS[destination] = record_hash
        except (OSError, ValueError):
            LOG.exception("Could not write audit record")

    def log_message(self, fmt: str, *args: object) -> None:
        LOG.debug("Client connection from %s", self.address_string())


def run() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    host = _env("LISTEN_HOST", "127.0.0.1")
    port = int(_env("LISTEN_PORT", "8787"))
    LOG.info("listening on %s:%s", host, port)
    LOG.info("configuration=%s", json.dumps(configuration_snapshot(), sort_keys=True))
    if host != "127.0.0.1":
        raise ValueError("This relay accepts connections on 127.0.0.1 only")
    RelayHandler.timeout = 15
    with ThreadingHTTPServer((host, port), RelayHandler) as server:
        server.serve_forever()
