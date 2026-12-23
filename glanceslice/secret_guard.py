"""Deterministic secret & credential redactor for GlanceSlice v3.

Scans source code, `.env` configs, transcripts, and tool logs before rendering
PNG images or writing Plane C blobs. Replaces secrets with stable, traceable
tokens `<REDACTED:kind:xxxx>` (4-hex SHA-256 tag) so debugging relationships
(same key vs different key) remain intact without leaking actual credentials.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
from pathlib import Path

SENSITIVE_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "secrets.json",
    ".npmrc",
    ".pypirc",
}

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str], bool]] = [
    # (kind, regex, group_1_is_prefix_to_keep)
    ("pem_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), False),
    ("openai_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b"), False),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"), False),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), False),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{24,}\b"), False),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"), False),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), False),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"), False),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{18,}\b"), False),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), False),
    ("bearer_header", re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?bearer\s+)([A-Za-z0-9._\-+/=]{16,})"), True),
    ("env_secret_assign", re.compile(r"(?i)\b((?:api_?key|secret_?key|access_?token|auth_?token|password|passwd|db_?url|database_?url|private_?key|client_?secret)\s*[:=]\s*[\"']?)([^\s\"',;]{10,})"), True),
]


@dataclasses.dataclass
class RedactionReport:
    text: str
    total_redactions: int
    counts_by_kind: dict[str, int]


def is_sensitive_filename(path: str | Path) -> bool:
    name = Path(path).name.lower()
    if name in SENSITIVE_FILENAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    if name.endswith((".pem", ".key", ".pfx", ".p12")):
        return True
    return False


def _token_tag(kind: str, raw_secret: str) -> str:
    h4 = hashlib.sha256(raw_secret.encode("utf-8", errors="ignore")).hexdigest()[:4]
    return f"<REDACTED:{kind}:{h4}>"


def redact_secrets(text: str, *, enabled: bool = True) -> RedactionReport:
    if not enabled or not text:
        return RedactionReport(text=text, total_redactions=0, counts_by_kind={})

    cur = text
    counts: dict[str, int] = {}
    for kind, pattern, keep_prefix in _SECRET_PATTERNS:
        def _repl(m: re.Match[str], _k: str = kind, _kp: bool = keep_prefix) -> str:
            counts[_k] = counts.get(_k, 0) + 1
            if _kp:
                prefix = m.group(1)
                secret_val = m.group(2)
                if secret_val.startswith("<REDACTED:"):
                    counts[_k] -= 1
                    return m.group(0)
                return prefix + _token_tag(_k, secret_val)
            raw = m.group(0)
            return _token_tag(_k, raw)

        cur = pattern.sub(_repl, cur)

    counts = {k: v for k, v in counts.items() if v > 0}
    return RedactionReport(
        text=cur,
        total_redactions=sum(counts.values()),
        counts_by_kind=counts,
    )
