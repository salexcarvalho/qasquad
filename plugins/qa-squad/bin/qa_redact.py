"""Secret patterns shared by `qa-cli` (evidence sanitizing) and the session commands (mask-check).

Only the Python standard library is used. The key/value patterns and the formatted CPF pattern are
the ones `qa-cli` has always used to sanitize evidence text; `STRICT_PATTERNS` adds token shapes
that never appear in legitimate evidence (JWTs, bearer tokens, private key blocks).
"""
from __future__ import annotations

import re

REDACTED_TEXT = "***REDACTED***"

SECRET_KV_PATTERNS = [
    re.compile(r"(authorization\s*:\s*bearer\s+)(\S+)", re.I),
    re.compile(r"(password\s*[:=]\s*)(\S+)", re.I),
    re.compile(r"(token\s*[:=]\s*)(\S+)", re.I),
    re.compile(r"(cookie\s*:\s*)(.+)", re.I),
    re.compile(r"(api[_-]?key\s*[:=]\s*)(\S+)", re.I),
]
SECRET_WHOLE_PATTERNS = [
    re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}"),  # CPF, formatted
    re.compile(r"(?<!\d)\d{11}(?!\d)"),  # CPF, unformatted
]

# Token shapes that are secrets wherever they appear. Each pattern is linear: no nested quantifiers.
STRICT_PATTERNS = {
    "jwt": re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"),
    "bearer-token": re.compile(r"\bBearer\s+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----"),
    "formatted-cpf": re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)"),
}


def sanitize_text(text: str):
    """Redact likely secrets from evidence text before it is published.

    Returns (clean_text, was_redacted). The rest of the line is kept so the evidence stays
    readable; only the captured secret value is replaced.
    """
    redacted = False

    def repl_kv(m: re.Match) -> str:
        nonlocal redacted
        redacted = True
        return m.group(1) + REDACTED_TEXT

    def repl_whole(_m: re.Match) -> str:
        nonlocal redacted
        redacted = True
        return REDACTED_TEXT

    for rx in SECRET_KV_PATTERNS:
        text = rx.sub(repl_kv, text)
    for rx in SECRET_WHOLE_PATTERNS:
        text = rx.sub(repl_whole, text)
    return text, redacted


def find_strict_secrets(text: str) -> list:
    """Return the names of the strict secret shapes found in `text` (never the values)."""
    return [name for name, rx in STRICT_PATTERNS.items() if rx.search(text)]


def redact_strict(text: str) -> str:
    """Replace every strict secret shape in `text` with the redaction marker (defense in depth)."""
    for rx in STRICT_PATTERNS.values():
        text = rx.sub(REDACTED_TEXT, text)
    return text
