"""Manual test cases (`<session>/manual_case.json`, schema `qa-squad/manual-case/1`).

A manual case is the list of steps a person performs by hand and the result they expect, linked to
one recorded session. Only the Python standard library is used. This module holds the pure part
(shape, limits, reading); writing a case into a session folder (with SHA256SUMS and the secret
check) is done by `qa_editor.py`, and `qa_session.validate_session` calls `file_errors` so a stored
case is validated with its session (spec 006, FR-020 to FR-024).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import qa_jsonschema

SCHEMA_ID = "qa-squad/manual-case/1"
SCHEMA_FILE = Path(__file__).resolve().parent / "templates" / "manual-case-1.schema.json"
MANUAL_CASE_FILE = "manual_case.json"
DEF_CASE = "manualCase"
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Control characters other than tab and line feed (a carriage return is refused too).
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

MAX_BYTES = 256 * 1024
MAX_STEPS = 200
LIMITS = {"title": 200, "description": 2000, "action": 1000, "expected": 1000, "expected_result": 2000}
CASE_KEYS = frozenset({"title", "description", "steps", "expected_result"})
STEP_KEYS = frozenset({"action", "expected", "step_ref"})


class ManualCaseError(Exception):
    """A manual case problem that the caller reports to the user (the message is safe to show)."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_schema() -> dict:
    return qa_jsonschema.load_schema(SCHEMA_FILE)


# ------------------------------------------------------------------------------ text rules
def _text(value, field: str, key: str, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ManualCaseError(f"{field}: must be a string")
    text = value.strip()
    if required and not text:
        raise ManualCaseError(f"{field}: must not be empty")
    if len(text) > LIMITS[key]:
        raise ManualCaseError(f"{field}: at most {LIMITS[key]} characters")
    if CONTROL_RE.search(text):
        raise ManualCaseError(f"{field}: control characters are not allowed")
    return text


def _step(raw, position: int, steps_count) -> dict:
    where = f"steps[{position}]"
    if not isinstance(raw, dict) or set(raw) - STEP_KEYS:
        raise ManualCaseError(f"{where}: expected an object with action, expected and step_ref only")
    step = {"action": _text(raw.get("action"), f"{where}.action", "action", required=True)}
    expected = _text(raw.get("expected"), f"{where}.expected", "expected")
    if expected:
        step["expected"] = expected
    ref = raw.get("step_ref")
    if ref is not None:
        if isinstance(ref, bool) or not isinstance(ref, int) or ref < 0:
            raise ManualCaseError(f"{where}.step_ref: must be a non-negative integer or null")
        if steps_count is not None and ref >= steps_count:
            raise ManualCaseError(f"{where}.step_ref: the session has {steps_count} steps")
        step["step_ref"] = ref
    return step


def build(payload, session_id: str, steps_count=None, previous=None) -> dict:
    """Return the stored document for the fields a person typed; raise ManualCaseError otherwise."""
    if not isinstance(payload, dict) or set(payload) - CASE_KEYS:
        raise ManualCaseError("a manual case holds title, description, steps and expected_result only")
    if SESSION_ID_RE.fullmatch(str(session_id)) is None:
        raise ManualCaseError("invalid session id")
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= MAX_STEPS:
        raise ManualCaseError(f"steps: give 1 to {MAX_STEPS} steps")
    doc = {
        "schema": SCHEMA_ID, "session": session_id,
        "title": _text(payload.get("title"), "title", "title", required=True),
        "steps": [_step(item, index, steps_count) for index, item in enumerate(raw_steps)],
        "expected_result": _text(payload.get("expected_result"), "expected_result", "expected_result", required=True),
        "created_at": (previous or {}).get("created_at") or now(), "updated_at": now(),
    }
    description = _text(payload.get("description"), "description", "description")
    if description:
        doc["description"] = description
    return doc


def texts_of(doc: dict) -> list:
    """Every free-text field of a case, for the secret scan done before it is stored."""
    out = [doc.get("title", ""), doc.get("description", ""), doc.get("expected_result", "")]
    for step in doc.get("steps", []):
        out += [step.get("action", ""), step.get("expected", "")]
    return [text for text in out if text]


# ------------------------------------------------------------------------------ validation
def document_errors(doc, session_id: str, steps_count=None) -> list:
    """Every problem of a stored document: schema, link to the session and the same limits as `build`."""
    errors = qa_jsonschema.validate_def(load_schema(), doc, DEF_CASE)
    if errors:
        return errors
    if doc["session"] != session_id:
        return [f"$.session: must equal the session id ({session_id})"]
    try:
        rebuilt = build({k: doc[k] for k in CASE_KEYS if k in doc}, session_id, steps_count)
    except ManualCaseError as exc:
        return [str(exc)]
    return [] if rebuilt["steps"] == doc["steps"] else ["$.steps: not in the canonical form"]


def read(root: Path):
    """The stored case of a session folder, or None when there is none. Raises ManualCaseError if unreadable."""
    path = Path(root) / MANUAL_CASE_FILE
    if path.is_symlink():
        raise ManualCaseError(f"{MANUAL_CASE_FILE}: symbolic links are not allowed")
    if not path.is_file():
        return None
    if path.stat().st_size > MAX_BYTES:
        raise ManualCaseError(f"{MANUAL_CASE_FILE}: larger than {MAX_BYTES} bytes")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManualCaseError(f"{MANUAL_CASE_FILE}: not readable JSON ({exc})") from None
    return doc


def file_errors(root: Path, session_id: str, steps_count) -> list:
    """Problems of `<root>/manual_case.json`; empty when it is absent or valid."""
    try:
        doc = read(root)
    except ManualCaseError as exc:
        return [str(exc)]
    if doc is None:
        return []
    return [f"{MANUAL_CASE_FILE} {e}" for e in document_errors(doc, session_id, steps_count)]


def summary(root: Path):
    """What `suite show` prints for a session: the case title and number of steps, or None."""
    try:
        doc = read(root)
    except ManualCaseError:
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("steps"), list):
        return None
    return {"title": str(doc.get("title", ""))[:200], "steps": len(doc["steps"])}
