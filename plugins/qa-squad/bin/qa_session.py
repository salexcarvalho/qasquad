"""Recorded sessions (`qa-squad/session/1`): import, validate, inspect and mask-check.

Only the Python standard library is used. The on-disk contract is defined by
docs/specs/002-session-format/spec.md and the JSON Schema shipped next to this module
(`templates/session-1.schema.json`, a byte-identical copy of docs/schemas/session-1.schema.json).

Nothing here depends on `qa-cli` globals: every function receives the directories it works on, so
the same code serves the CLI, the tests and the later daemon and MCP server.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

import qa_jsonschema
import qa_manual
import qa_redact

SCHEMA_ID = "qa-squad/session/1"
SCHEMA_FILE = Path(__file__).resolve().parent / "templates" / "session-1.schema.json"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

META_FILE = "meta.json"
STEPS_FILE = "steps.json"
HAR_FILE = "network.har"
CONSOLE_FILE = "console.jsonl"
VIDEO_FILE = "video.webm"
SUMS_FILE = "SHA256SUMS"
FRAMES_DIR = "frames"

REQUIRED_FILES = (META_FILE, STEPS_FILE, HAR_FILE, CONSOLE_FILE)
MANUAL_CASE_FILE = qa_manual.MANUAL_CASE_FILE
OPTIONAL_FILES = (VIDEO_FILE, "report.md", "rrweb.json", SUMS_FILE, MANUAL_CASE_FILE)
FRAME_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
FRAME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

ELEMENT_STEP_TYPES = frozenset(
    {"click", "doubleClick", "hover", "change", "keyDown", "keyUp", "scroll", "waitForElement"}
)

DEFAULT_MAX_BYTES = 500 * 1024 * 1024
MAX_FILES = 5000
COPY_CHUNK = 1024 * 1024

MASKED = "<masked>"
REDACTED = "<redacted>"
REDACTED_QUERY = "%3Credacted%3E"
SAFE_VALUE_PREFIXES = (MASKED, REDACTED, REDACTED_QUERY, qa_redact.REDACTED_TEXT)

SENSITIVE_HEADERS = frozenset({
    "authorization", "cookie", "set-cookie", "proxy-authorization", "x-api-key",
    "x-csrf-token", "x-xsrf-token", "x-access-token", "x-amz-security-token",
})
SENSITIVE_HEADER_PREFIX = "x-auth-"
SENSITIVE_QUERY_NAMES = frozenset({
    "token", "access_token", "id_token", "refresh_token", "key", "api_key", "apikey", "signature",
    "sig", "secret", "password", "passwd", "auth", "authorization", "session", "sessionid",
})
SENSITIVE_QUERY_SUFFIXES = ("token", "secret", "password")
SENSITIVE_BODY_KEYS = ("password", "token", "secret", "authorization")
SENSITIVE_FIELD_HINTS = ("password", "passwd", "passcode", "secret", "otp", "cvv", "cvc", "ssn", "token")

TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$"
)
EXCERPT_LIMIT = 2000
MAX_REQUEST_ROWS = 20


class SessionError(Exception):
    """A user-facing failure: the message is printed as is."""


class SessionConflict(SessionError):
    """The session already exists with different content."""


# ------------------------------------------------------------------------------ small helpers
def parse_ts(value: str):
    """Parse the UTC ISO 8601 timestamps of the schema (Python 3.9 `fromisoformat` cannot)."""
    m = TS_RE.match(value or "")
    if not m:
        return None
    year, month, day, hour, minute, second, frac, zone = m.groups()
    micro = int((frac or "0").ljust(6, "0"))
    tz = dt.timezone.utc if zone == "Z" else dt.timezone(
        dt.timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6])) * (1 if zone[0] == "+" else -1)
    )
    return dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second), micro, tz)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(COPY_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def list_session_files(root: Path) -> list:
    """Relative POSIX names of every regular file under `root`, sorted."""
    names = []
    for current, _dirs, files in os.walk(root):
        for name in files:
            names.append((Path(current) / name).relative_to(root).as_posix())
    return sorted(names)


def file_digests(root: Path) -> dict:
    return {name: sha256_file(root / name) for name in list_session_files(root)}


def write_checksums(root: Path) -> None:
    """(Re)write SHA256SUMS in `sha256sum` format for every other file of the session."""
    digests = file_digests(root)
    digests.pop(SUMS_FILE, None)
    lines = [f"{digest}  {name}" for name, digest in sorted(digests.items())]
    (root / SUMS_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_schema() -> dict:
    return qa_jsonschema.load_schema(SCHEMA_FILE)


def read_json(path: Path, label: str, errors: list):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"{label}: required file is missing")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        errors.append(f"{label}: invalid JSON ({exc})")
    return None


def read_console(path: Path, errors: list) -> list:
    """Parse console.jsonl; each entry is (line_number, object)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        errors.append(f"{CONSOLE_FILE}: required file is missing")
        return []
    except UnicodeDecodeError as exc:
        errors.append(f"{CONSOLE_FILE}: not valid UTF-8 ({exc})")
        return []
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append((number, json.loads(line)))
        except json.JSONDecodeError as exc:
            errors.append(f"{CONSOLE_FILE} line {number}: invalid JSON ({exc})")
    return out


# ------------------------------------------------------------------------------ checksums
def parse_checksums(text: str) -> tuple:
    """Return ({name: digest}, [errors]) for a SHA256SUMS text."""
    sums, errors = {}, []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        digest, sep, name = line.partition("  ")
        if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or not name:
            errors.append(f"{SUMS_FILE} line {number}: malformed entry")
        elif name in sums:
            errors.append(f"{SUMS_FILE} line {number}: duplicate entry for {name}")
        else:
            sums[name] = digest
    return sums, errors


def verify_checksums(root: Path) -> list:
    path = root / SUMS_FILE
    if not path.exists():
        return [f"{SUMS_FILE}: required file is missing"]
    sums, errors = parse_checksums(path.read_text(encoding="utf-8"))
    present = set(list_session_files(root)) - {SUMS_FILE}
    for name, digest in sums.items():
        if name not in present:
            errors.append(f"{SUMS_FILE}: lists {name}, which is not in the session")
        elif sha256_file(root / name) != digest:
            errors.append(f"{name}: checksum mismatch")
    for name in sorted(present - set(sums)):
        errors.append(f"{name}: not listed in {SUMS_FILE}")
    return errors


# ------------------------------------------------------------------------------ validation
def _schema_errors(schema: dict, value, name: str, label: str) -> list:
    return [f"{label}{e[1:]}" for e in qa_jsonschema.validate_def(schema, value, name)]


def _check_schema_version(meta, steps_doc, errors: list) -> bool:
    """Refuse other schema versions with one clear message; True when a version problem exists."""
    found = [d.get("schema") for d in (meta, steps_doc) if isinstance(d, dict) and "schema" in d]
    other = [v for v in found if v != SCHEMA_ID]
    if other:
        errors.append(
            f"unsupported schema version {other[0]!r}: this qa-cli reads only {SCHEMA_ID!r}"
        )
    return bool(other)


def _step_errors(steps: list) -> list:
    errors = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        if step.get("type") in ELEMENT_STEP_TYPES:
            for field in ("selectors", "role", "name"):
                if field not in step:
                    errors.append(f"$.steps[{index}].{field}: required for {step['type']} steps")
        for a_index, assertion in enumerate(step.get("assertions") or []):
            if isinstance(assertion, dict) and assertion.get("source") == "ai" \
                    and assertion.get("confirmed") is not False:
                errors.append(
                    f"$.steps[{index}].assertions[{a_index}].confirmed: must be false for source 'ai'"
                )
    return errors


def _reference_errors(steps_count: int, console: list, har: dict) -> list:
    errors = []
    for number, entry in console:
        ref = entry.get("step_ref") if isinstance(entry, dict) else None
        if isinstance(ref, int) and ref >= steps_count:
            errors.append(f"{CONSOLE_FILE} line {number}: step_ref {ref} is out of range")
    entries = ((har or {}).get("log") or {}).get("entries") or []
    for index, entry in enumerate(entries):
        ref = entry.get("_qa_step_ref") if isinstance(entry, dict) else None
        if isinstance(ref, int) and ref >= steps_count:
            errors.append(f"$.log.entries[{index}]._qa_step_ref: {ref} is out of range")
    return errors


def _video_errors(root: Path, meta: dict, steps: list) -> list:
    errors = []
    has_video = bool((meta.get("capture") or {}).get("video"))
    if has_video and not (root / VIDEO_FILE).exists():
        errors.append(f"{VIDEO_FILE}: meta.capture.video is true but the file is missing")
    if not has_video:
        for index, step in enumerate(steps):
            if isinstance(step, dict) and step.get("video_offset_ms") is not None:
                errors.append(f"$.steps[{index}].video_offset_ms: must be null when capture.video is false")
    return errors


def symlink_errors(root: Path) -> list:
    """One error per symbolic link inside a session folder (files and folders alike)."""
    errors = []
    for current, dirs, files in os.walk(root, followlinks=False):
        for entry in sorted(dirs + files):
            path = Path(current) / entry
            if path.is_symlink():
                errors.append(f"{path.relative_to(root).as_posix()}: symbolic links are not allowed in a session")
    return errors


def is_contained_file(root: Path, path: Path) -> bool:
    """True for a regular file that is not a symlink and resolves inside `root`."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def validate_session(root: Path, require_checksums: bool = False) -> list:
    """Return every problem found in a session folder; an empty list means valid."""
    links = symlink_errors(root)
    if links:
        return links
    schema = load_schema()
    errors: list = []
    meta = read_json(root / META_FILE, META_FILE, errors)
    steps_doc = read_json(root / STEPS_FILE, STEPS_FILE, errors)
    har = read_json(root / HAR_FILE, HAR_FILE, errors)
    console = read_console(root / CONSOLE_FILE, errors)
    if _check_schema_version(meta, steps_doc, errors):
        return errors
    if meta is not None:
        errors += _schema_errors(schema, meta, "meta", META_FILE)
    if steps_doc is not None:
        errors += _schema_errors(schema, steps_doc, "steps", STEPS_FILE)
    if har is not None:
        errors += _schema_errors(schema, har, "har", HAR_FILE)
    for number, entry in console:
        errors += [f"{CONSOLE_FILE} line {number}{e[1:]}"
                   for e in qa_jsonschema.validate_def(schema, entry, "consoleEntry")]
    if errors:
        return errors
    steps = steps_doc["steps"]
    errors += _step_errors(steps) + _reference_errors(len(steps), console, har)
    errors += _video_errors(root, meta, steps)
    errors += qa_manual.file_errors(root, meta["id"], len(steps))
    if require_checksums or (root / SUMS_FILE).exists():
        errors += verify_checksums(root)
    return errors


# ------------------------------------------------------------------------------ mask-check
def is_sensitive_header(name: str) -> bool:
    lowered = (name or "").lower()
    return lowered in SENSITIVE_HEADERS or lowered.startswith(SENSITIVE_HEADER_PREFIX)


def is_sensitive_query_name(name: str) -> bool:
    lowered = (name or "").lower()
    return lowered in SENSITIVE_QUERY_NAMES or lowered.endswith(SENSITIVE_QUERY_SUFFIXES)


def is_safe_value(value) -> bool:
    return isinstance(value, str) and value.startswith(SAFE_VALUE_PREFIXES)


def _is_secret_assignment(value: str) -> bool:
    """A captured `key: value` is a secret unless it is already masked or a plain word."""
    return not is_safe_value(value) and not value.strip(".,;:'\"").isalpha()


def text_rules(text) -> list:
    """Names of the secret shapes found in free text (never the values)."""
    if not isinstance(text, str) or not text:
        return []
    rules = list(qa_redact.find_strict_secrets(text))
    if any(_is_secret_assignment(m.group(2)) for rx in qa_redact.SECRET_KV_PATTERNS for m in rx.finditer(text)):
        rules.append("secret-assignment")
    return rules


def _finding(file: str, where: str, rule: str) -> dict:
    return {"file": file, "where": where, "rule": rule}


def _header_findings(headers, where: str) -> list:
    out = []
    for index, header in enumerate(headers or []):
        if isinstance(header, dict) and is_sensitive_header(header.get("name")) \
                and header.get("value") != REDACTED:
            out.append(_finding(HAR_FILE, f"{where}.headers[{index}]", "unredacted-header"))
    return out


def _url_query_pairs(url, query_list) -> list:
    pairs = [(q.get("name"), q.get("value")) for q in (query_list or []) if isinstance(q, dict)]
    if isinstance(url, str) and "?" in url:
        query = url.split("?", 1)[1].split("#", 1)[0]
        for part in query.split("&"):
            name, _, value = part.partition("=")
            pairs.append((name, value))
    return pairs


def _query_findings(url, where: str, query_list, file: str = HAR_FILE) -> list:
    return [
        _finding(file, f"{where}.query", "unredacted-query-parameter")
        for name, value in _url_query_pairs(url, query_list)
        if is_sensitive_query_name(unquote_plus(str(name or "")))
        and not is_safe_value(unquote_plus(str(value or "")))
    ]


def _userinfo_findings(url, where: str, file: str) -> list:
    """Flag `scheme://user:pass@host` URLs: the credentials sit in the authority part."""
    if not isinstance(url, str):
        return []
    try:
        netloc = urlsplit(url).netloc
    except ValueError:
        return []
    return [_finding(file, where, "url-userinfo")] if "@" in netloc else []


def _url_findings(url, where: str, file: str, query_list=None) -> list:
    return _query_findings(url, where, query_list, file) + _userinfo_findings(url, where, file)


def _walk_body(node, where: str) -> list:
    out = []
    if isinstance(node, dict):
        for key, value in node.items():
            sensitive = any(s in str(key).lower() for s in SENSITIVE_BODY_KEYS)
            if sensitive and isinstance(value, (str, int, float)) and not is_safe_value(value):
                out.append(_finding(HAR_FILE, where, "unmasked-body-field"))
            else:
                out += _walk_body(value, where)
    elif isinstance(node, list):
        for item in node:
            out += _walk_body(item, where)
    return out


def _body_findings(text, where: str) -> list:
    if not isinstance(text, str) or not text:
        return []
    out = [_finding(HAR_FILE, where, rule) for rule in qa_redact.find_strict_secrets(text)]
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return out  # free text: the secret shapes above are all that can be checked
    return out + _walk_body(parsed, where)


def _har_entry_findings(entry: dict, index: int) -> list:
    where = f"entries[{index}]"
    request, response = entry.get("request") or {}, entry.get("response") or {}
    out = _header_findings(request.get("headers"), f"{where}.request")
    out += _header_findings(response.get("headers"), f"{where}.response")
    out += _url_findings(request.get("url"), f"{where}.request", HAR_FILE, request.get("queryString"))
    for side, node in (("request", request), ("response", response)):
        if any(isinstance(c, dict) and not is_safe_value(c.get("value")) for c in node.get("cookies") or []):
            out.append(_finding(HAR_FILE, f"{where}.{side}", "unredacted-cookie"))
    out += _body_findings((request.get("postData") or {}).get("text"), f"{where}.request.body")
    out += _body_findings((response.get("content") or {}).get("text"), f"{where}.response.body")
    return out


def _field_hint_text(step: dict) -> str:
    selectors = [s for group in step.get("selectors") or [] if isinstance(group, list)
                 for s in group if isinstance(s, str)]
    return " ".join([str(step.get("name") or "")] + selectors).lower()


def _step_value_findings(step: dict, index: int) -> list:
    where = f"steps[{index}]"
    value = step.get("value")
    out = [_finding(STEPS_FILE, where, rule) for rule in text_rules(value)]
    out += _url_findings(step.get("url"), where, STEPS_FILE)
    if step.get("masked") is True and value != MASKED:
        out.append(_finding(STEPS_FILE, where, "masked-step-with-value"))
    hint_text = _field_hint_text(step)
    typed = step.get("type") == "change" and isinstance(value, str) and value != MASKED
    if typed and ("type=password" in hint_text or any(h in hint_text for h in SENSITIVE_FIELD_HINTS)):
        out.append(_finding(STEPS_FILE, where, "sensitive-field-value"))
    return out


def _console_findings(number: int, entry: dict) -> list:
    where = f"line {number}"
    out = []
    for field in ("text", "stack"):
        out += [_finding(CONSOLE_FILE, where, rule) for rule in text_rules(entry.get(field))]
    url = entry.get("url")
    out += _url_findings(url, where, CONSOLE_FILE)
    return out


def scan_masking(root: Path) -> list:
    """Rescan a stored session for secrets that were not masked or redacted at the source."""
    errors: list = []
    steps_doc = read_json(root / STEPS_FILE, STEPS_FILE, errors) or {}
    har = read_json(root / HAR_FILE, HAR_FILE, errors) or {}
    console = read_console(root / CONSOLE_FILE, errors)
    meta = read_json(root / META_FILE, META_FILE, errors) or {}
    findings = _url_findings(meta.get("start_url"), "meta.start_url", META_FILE)
    for index, step in enumerate(steps_doc.get("steps") or []):
        if isinstance(step, dict):
            findings += _step_value_findings(step, index)
    for index, entry in enumerate(((har.get("log") or {}).get("entries")) or []):
        if isinstance(entry, dict):
            findings += _har_entry_findings(entry, index)
    for number, entry in console:
        if isinstance(entry, dict):
            findings += _console_findings(number, entry)
    return findings


# ------------------------------------------------------------------------------ import
def is_allowed_member(name: str) -> bool:
    """Whether a relative POSIX member name may exist inside a session folder."""
    if name in REQUIRED_FILES or name in OPTIONAL_FILES:
        return True
    prefix = FRAMES_DIR + "/"
    if not name.startswith(prefix):
        return False
    leaf = name[len(prefix):]
    return bool(FRAME_NAME_RE.match(leaf)) and leaf.lower().endswith(FRAME_EXTENSIONS)


def safe_member_name(raw: str) -> str:
    """Return a ZIP member name unchanged or refuse it (absolute, parent, backslash, drive, NUL)."""
    unsafe = (not raw or "\\" in raw or "\x00" in raw or raw.startswith("/")
              or re.match(r"^[A-Za-z]:", raw) is not None
              or any(p in ("", ".", "..") for p in raw.split("/")))
    if unsafe:
        raise SessionError(f"unsafe path in archive: {raw!r}")
    return raw


def _detect_prefix(names: list) -> str:
    """Return the single top-level folder wrapping the session, or an empty string."""
    if META_FILE in names:
        return ""
    tops = {n.split("/", 1)[0] for n in names if "/" in n}
    if len(tops) == 1:
        top = next(iter(tops))
        if f"{top}/{META_FILE}" in names:
            return top + "/"
    return ""


def _copy_limited(src, dest: Path, budget: list, label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as out:
        for chunk in iter(lambda: src.read(COPY_CHUNK), b""):
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise SessionError(f"session is larger than the allowed size while reading {label}")
            out.write(chunk)


def extract_zip(zip_path: Path, dest: Path, max_bytes: int) -> None:
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise SessionError(f"not a readable ZIP archive: {exc}") from exc
    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise SessionError(f"archive has more than {MAX_FILES} files")
        names = [safe_member_name(i.filename) for i in infos]
        if len(set(names)) != len(names):
            raise SessionError("archive contains duplicate entries")
        prefix = _detect_prefix(names)
        budget = [max_bytes]
        for info, name in zip(infos, names):
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise SessionError(f"symbolic link in archive: {name}")
            rel = name[len(prefix):]
            if not name.startswith(prefix) or not is_allowed_member(rel):
                raise SessionError(f"unexpected file in session: {name}")
            with archive.open(info) as src:
                _copy_limited(src, dest / rel, budget, rel)


def copy_directory(source: Path, dest: Path, max_bytes: int) -> None:
    budget = [max_bytes]
    count = 0
    for current, dirs, files in os.walk(source, followlinks=False):
        for entry in list(dirs) + list(files):
            if (Path(current) / entry).is_symlink():
                raise SessionError(f"symbolic link in session: {entry}")
        for name in files:
            path = Path(current) / name
            rel = path.relative_to(source).as_posix()
            count += 1
            if count > MAX_FILES:
                raise SessionError(f"session has more than {MAX_FILES} files")
            if not is_allowed_member(rel):
                raise SessionError(f"unexpected file in session: {rel}")
            with path.open("rb") as src:
                _copy_limited(src, dest / rel, budget, rel)


def import_session(source: Path, sessions_dir: Path, force: bool = False,
                   max_bytes: int = DEFAULT_MAX_BYTES, reject_unmasked: bool = False) -> dict:
    """Validate a session ZIP or folder and store it under `sessions_dir/<id>/` (idempotent).

    With `reject_unmasked` a session that still holds an unmasked value is refused (fail closed,
    used by the daemon) instead of being stored with a warning.
    """
    source = Path(source)
    if not source.exists():
        raise SessionError(f"source not found: {source}")
    sessions_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=sessions_dir))
    try:
        if source.is_dir():
            copy_directory(source, staging, max_bytes)
        else:
            extract_zip(source, staging, max_bytes)
        errors = validate_session(staging, require_checksums=not source.is_dir())
        if errors:
            raise SessionError("invalid session:\n" + "\n".join(f"  - {e}" for e in errors))
        session_id = json.loads((staging / META_FILE).read_text(encoding="utf-8"))["id"]
        if not (staging / SUMS_FILE).exists():
            write_checksums(staging)
        findings = scan_masking(staging)
        if findings and reject_unmasked:
            detail = "; ".join(f"{f['file']} {f['where']}: {f['rule']}" for f in findings[:5])
            raise SessionError(f"mask-check found {len(findings)} unmasked value(s): {detail}")
        result = _place(staging, sessions_dir / session_id, force)
        result.update({"id": session_id, "path": str(sessions_dir / session_id), "mask_findings": len(findings)})
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _place(staging: Path, target: Path, force: bool) -> dict:
    if not target.exists():
        os.replace(staging, target)
        return {"status": "imported"}
    if file_digests(target) == file_digests(staging):
        return {"status": "unchanged"}
    if not force:
        raise SessionConflict(
            f"session '{target.name}' already exists with different content; use --force to replace it"
        )
    old = target.with_name(target.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    os.replace(target, old)
    os.replace(staging, target)
    shutil.rmtree(old, ignore_errors=True)
    return {"status": "replaced"}


# ------------------------------------------------------------------------------ resolve and load
def resolve_session(sessions_dir: Path, ref: str) -> Path:
    """A session reference is an id under `sessions_dir` or a path to a session folder."""
    if ID_RE.match(ref or "") and (sessions_dir / ref).is_dir():
        return sessions_dir / ref
    path = Path(ref)
    if path.is_dir():
        return path
    raise SessionError(f"session '{ref}' not found under {sessions_dir}")


def load_session(root: Path) -> dict:
    """Load a session that already passed `validate_session`."""
    errors: list = []
    meta = read_json(root / META_FILE, META_FILE, errors)
    steps_doc = read_json(root / STEPS_FILE, STEPS_FILE, errors)
    har = read_json(root / HAR_FILE, HAR_FILE, errors)
    console = [entry for _n, entry in read_console(root / CONSOLE_FILE, errors)]
    if errors:
        raise SessionError("cannot read session: " + "; ".join(errors))
    return {"root": root, "meta": meta, "steps": steps_doc["steps"], "har": har,
            "entries": har["log"]["entries"], "console": console}


def list_sessions(sessions_dir: Path) -> list:
    rows = []
    for path in sorted(p for p in sessions_dir.glob("*") if p.is_dir() and not p.name.startswith(".")):
        errors: list = []
        meta = read_json(path / META_FILE, META_FILE, errors)
        if meta is None:
            continue
        steps_doc = read_json(path / STEPS_FILE, STEPS_FILE, errors) or {}
        rows.append({
            "id": meta.get("id", path.name), "title": meta.get("title", ""),
            "started_at": meta.get("started_at", ""), "steps": len(steps_doc.get("steps") or []),
            "video": bool((meta.get("capture") or {}).get("video")),
        })
    return rows


# ------------------------------------------------------------------------------ step context
def step_label(step: dict) -> str:
    kind = step.get("type", "step")
    target = step.get("name") or step.get("url") or step.get("key") or ""
    role = f" ({step['role']})" if step.get("role") else ""
    return f"{kind} '{target}'{role}" if target else kind


def reproduction_lines(steps: list, upto: int) -> list:
    lines = []
    for index, step in enumerate(steps[: upto + 1]):
        if step.get("type") in ("setViewport", "close"):
            continue
        line = step_label(step)
        if "value" in step:
            shown = MASKED if step.get("masked") else step["value"]
            line += f" with value {shown!r}"
        lines.append(f"[step {index}] {line}")
    return lines


def _window(steps: list, index: int) -> tuple:
    start = parse_ts(steps[index].get("ts"))
    end = parse_ts(steps[index + 1].get("ts")) if index + 1 < len(steps) else None
    return start, end


def _in_window(ts_value, start, end) -> bool:
    moment = parse_ts(ts_value or "")
    if moment is None or start is None:
        return False
    return moment >= start and (end is None or moment < end)


def events_for_step(session: dict, index: int) -> tuple:
    """Console entries and HAR entries that happened during step `index` (step_ref, else time)."""
    steps = session["steps"]
    if not 0 <= index < len(steps):
        raise SessionError(f"step {index} does not exist (the session has {len(steps)} steps)")
    start, end = _window(steps, index)

    def belongs(ref, ts_value) -> bool:
        return ref == index or (ref is None and _in_window(ts_value, start, end))

    console = [c for c in session["console"] if belongs(c.get("step_ref"), c.get("ts"))]
    entries = [e for e in session["entries"] if belongs(e.get("_qa_step_ref"), e.get("startedDateTime"))]
    return console, entries


def is_failing_entry(entry: dict) -> bool:
    status = (entry.get("response") or {}).get("status", 0)
    return status == 0 or status >= 400


def failure_signals(console: list, entries: list) -> list:
    """One short sentence per console error and per failing request."""
    signals = []
    for item in console:
        if item.get("level") == "error":
            signals.append(f"console error: {str(item.get('text', ''))[:200]}")
    for entry in entries:
        if is_failing_entry(entry):
            req, res = entry["request"], entry["response"]
            signals.append(f"HTTP {res.get('status')} on {req['method']} {req['url']}")
    return signals


def console_excerpt(console: list) -> str:
    lines = []
    for item in console:
        head = f"[{item.get('ts')}] {str(item.get('level', '')).upper()}: {item.get('text', '')}"
        lines.append(head)
        if item.get("stack"):
            lines.append(str(item["stack"]))
    return "\n".join(lines) + ("\n" if lines else "")


def request_rows(entries: list) -> list:
    """Compact request rows for evidence; headers are left out on purpose."""
    failing = [e for e in entries if is_failing_entry(e)]
    ordered = failing + [e for e in entries if not is_failing_entry(e)]
    rows = []
    for entry in ordered[:MAX_REQUEST_ROWS]:
        req, res = entry["request"], entry["response"]
        row = {
            "method": req["method"], "url": req["url"], "status": res.get("status"),
            "statusText": res.get("statusText", ""), "time_ms": entry.get("time"),
            "started": entry.get("startedDateTime"), "step_ref": entry.get("_qa_step_ref"),
            "video_offset_ms": entry.get("_qa_video_offset_ms"),
        }
        text = (res.get("content") or {}).get("text")
        if isinstance(text, str) and is_failing_entry(entry):
            row["response_text"] = text[:EXCERPT_LIMIT]
        rows.append(row)
    return rows


def frame_for_step(root: Path, index: int):
    for ext in FRAME_EXTENSIONS:
        candidate = root / FRAMES_DIR / f"step-{index}{ext}"
        if candidate.is_symlink():
            continue  # never follow a link out of the session folder
        if is_contained_file(root, candidate):
            return candidate
    return None


# ------------------------------------------------------------------------------ CLI output
def format_table(rows: list, columns: list) -> str:
    widths = [max(len(c), *(len(str(r.get(c, ""))) for r in rows)) if rows else len(c) for c in columns]
    lines = ["  ".join(c.ljust(w) for c, w in zip(columns, widths))]
    lines += ["  ".join(str(r.get(c, "")).ljust(w) for c, w in zip(columns, widths)) for r in rows]
    return "\n".join(lines)


def describe_steps(session: dict) -> list:
    rows = []
    for index, step in enumerate(session["steps"]):
        console, entries = events_for_step(session, index)
        rows.append({
            "step": index, "type": step.get("type"), "target": step.get("name") or step.get("url") or "",
            "console": len(console), "requests": len(entries),
            "failures": len(failure_signals(console, entries)),
            "offset_ms": step.get("video_offset_ms"),
        })
    return rows


def show_summary(session: dict) -> dict:
    meta = session["meta"]
    signals = []
    for index in range(len(session["steps"])):
        for signal in failure_signals(*events_for_step(session, index)):
            signals.append({"step": index, "signal": signal})
    return {
        "id": meta["id"], "title": meta["title"], "start_url": meta["start_url"],
        "started_at": meta["started_at"], "ended_at": meta.get("ended_at"),
        "recorder": meta["recorder"], "capture": meta["capture"], "masking": meta["masking"],
        "allowlist": meta["allowlist"], "steps": len(session["steps"]),
        "console_entries": len(session["console"]), "requests": len(session["entries"]),
        "failure_signals": signals,
    }


# ------------------------------------------------------------------------------ assertions
ASSERTION_TYPES = ("text", "url", "title", "element_visible", "network_status")
ASSERTION_SOURCES = ("user", "auto", "ai")


def _rewrite_steps(root: Path, mutate) -> None:
    """Apply `mutate(steps)` to steps.json, refresh SHA256SUMS and roll back when invalid."""
    path, sums = root / STEPS_FILE, root / SUMS_FILE
    original = path.read_text(encoding="utf-8")
    original_sums = sums.read_text(encoding="utf-8") if sums.exists() else None
    doc = json.loads(original)
    mutate(doc["steps"])
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if original_sums is not None:
        write_checksums(root)
    errors = validate_session(root)
    if errors:
        path.write_text(original, encoding="utf-8")
        if original_sums is not None:
            sums.write_text(original_sums, encoding="utf-8")
        raise SessionError("the change makes the session invalid: " + "; ".join(errors[:3]))


def _step_at(steps: list, index: int) -> dict:
    if not 0 <= index < len(steps):
        raise SessionError(f"step {index} does not exist (the session has {len(steps)} steps)")
    return steps[index]


def add_assertion(root: Path, index: int, kind: str, expected, source: str = "ai",
                  selector=None) -> dict:
    """Attach an assertion to a step. `ai` assertions always start unconfirmed (FR-007)."""
    if kind not in ASSERTION_TYPES:
        raise SessionError(f"assertion type must be one of {', '.join(ASSERTION_TYPES)}")
    if source not in ASSERTION_SOURCES:
        raise SessionError(f"assertion source must be one of {', '.join(ASSERTION_SOURCES)}")
    assertion = {"type": kind, "expected": expected, "source": source, "confirmed": source == "user"}
    if selector:
        assertion["selector"] = selector

    def mutate(steps):
        _step_at(steps, index).setdefault("assertions", []).append(assertion)

    _rewrite_steps(root, mutate)
    return assertion


def confirm_assertion(root: Path, index: int, position: int) -> dict:
    """A human accepts an assertion: it becomes `source: user`, `confirmed: true`."""
    result: dict = {}

    def mutate(steps):
        items = _step_at(steps, index).get("assertions") or []
        if not 0 <= position < len(items):
            raise SessionError(f"step {index} has no assertion {position}")
        items[position].update({"source": "user", "confirmed": True})
        result.update(items[position])

    _rewrite_steps(root, mutate)
    return result


# ------------------------------------------------------------------------------ triage
SLOW_REQUEST_MS = 3000


def _candidate(session: dict, index: int, **fields) -> dict:
    step = session["steps"][index]
    fields.update({
        "step": index, "session_id": session["meta"]["id"],
        "reproduction": "; ".join(reproduction_lines(session["steps"], index))[:1500],
        "evidence": f"session:{session['meta']['id']}#step-{index} ({step_label(step)})",
    })
    return fields


def _request_candidate(session: dict, index: int, entry: dict) -> dict:
    req, res = entry["request"], entry["response"]
    status = res.get("status", 0)
    where = f"{req['method']} {urlsplit(req['url']).path or '/'}"
    if status == 0:
        return _candidate(session, index, title=f"Request failed without a response: {where}",
                          severity="medium", category="resilience", location=req["url"],
                          actual=f"{where} produced no HTTP response", expected=None,
                          impact="The user may see a broken or unresponsive screen.")
    server = status >= 500
    return _candidate(session, index, title=f"HTTP {status} on {where}",
                      severity="high" if server else "medium", category="api", location=req["url"],
                      actual=f"{where} returned HTTP {status} {res.get('statusText', '')}".strip(),
                      expected=None,
                      impact="A server error interrupts the flow." if server
                      else "The request was rejected; check whether the client should have sent it.")


def _console_candidates(session: dict, index: int, console: list) -> list:
    out = []
    for item in console:
        if item.get("level") != "error":
            continue
        text = str(item.get("text", ""))
        out.append(_candidate(
            session, index, title=f"Console error: {text[:80]}", severity="medium",
            category="functional", location=item.get("url") or None,
            actual=f"console error: {text[:300]}", expected=None,
            impact="An unhandled error may leave the page in an inconsistent state."))
    return out


def _slow_candidates(session: dict, index: int, entries: list) -> list:
    out = []
    for entry in entries:
        took = entry.get("time")
        if not isinstance(took, (int, float)) or took < SLOW_REQUEST_MS or is_failing_entry(entry):
            continue
        where = f"{entry['request']['method']} {urlsplit(entry['request']['url']).path or '/'}"
        out.append(_candidate(
            session, index, title=f"Slow request ({round(took)} ms): {where}", severity="low",
            category="performance", location=entry["request"]["url"],
            actual=f"the request took {round(took)} ms", expected=None,
            impact="Users wait noticeably for this response."))
    return out


def triage(session: dict) -> list:
    """Deterministic finding candidates: failing requests, console errors, slow requests.

    Every candidate carries the arguments `qa-cli finding` needs. They are evidence-based
    starting points: a human or an agent still decides whether each one is a defect.
    """
    out = []
    for index in range(len(session["steps"])):
        console, entries = events_for_step(session, index)
        out += [_request_candidate(session, index, e) for e in entries if is_failing_entry(e)]
        out += _console_candidates(session, index, console)
        out += _slow_candidates(session, index, entries)
    return out
