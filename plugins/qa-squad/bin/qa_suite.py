"""Test suites: named lists of recorded sessions and generated tests (`.qa/suites/<slug>.json`).

Only the Python standard library is used. A suite names what `qa-cli run` executes. An entry is
either a recorded session (the test is generated from it at run time) or a generated test that is
committed in the project. Every path is confined to the project: no `..`, no absolute path and no
symbolic link anywhere on the way (spec 005, FR-001 to FR-004).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path, PurePosixPath

import qa_jsonschema

SCHEMA_ID = "qa-squad/suite/1"
SCHEMA_FILE = Path(__file__).resolve().parent / "templates" / "suite-1.schema.json"

SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
TAG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SESSION_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TEST_PATH_RE = re.compile(r"[A-Za-z0-9._/-]{1,200}")
TEST_FILE_EXT_RE = re.compile(r"[cm]?[jt]s")
TEST_MARKERS = ("spec", "test")

KIND_SESSION = "session"
KIND_TEST = "test"
KIND = "kind"
REF = "ref"
PATH = "path"
TAGS = "tags"
ENTRIES = "entries"
SLUG = "slug"
TITLE = "title"
UPDATED_AT = "updated_at"
ENCODING = "utf-8"
DEF_SUITE = "suite"

MAX_ENTRIES = 500
MAX_SUITE_BYTES = 1024 * 1024


class SuiteError(Exception):
    """A suite problem that the caller reports to the user."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


# ------------------------------------------------------------------------------ safe names and paths
def check_slug(slug: str) -> str:
    if not isinstance(slug, str) or SLUG_RE.fullmatch(slug) is None:
        raise SuiteError(
            f"invalid suite name {str(slug)[:40]!r}: use 1 to 48 lowercase letters, digits or hyphens, "
            "starting with a letter or a digit"
        )
    return slug


def check_tags(tags) -> list:
    clean = []
    for tag in tags or []:
        if not isinstance(tag, str) or TAG_RE.fullmatch(tag) is None:
            raise SuiteError(
                f"invalid tag {str(tag)[:40]!r}: use 1 to 32 lowercase letters, digits, hyphens or underscores"
            )
        if tag not in clean:
            clean.append(tag)
    return sorted(clean)


def reject_links(root: Path, path: Path) -> None:
    """Refuse `path` when it is outside `root` or when any part of it is a symbolic link."""
    try:
        relative = Path(os.path.normpath(path)).relative_to(root)
    except ValueError:
        raise SuiteError(f"{path.name}: the path must stay inside the project") from None
    if ".." in relative.parts:
        raise SuiteError(f"{path.name}: the path must stay inside the project")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise SuiteError(f"{relative.as_posix()}: symbolic links are not allowed")


def check_test_path(root: Path, raw: str, must_exist: bool = True) -> str:
    """Return the normalized project-relative POSIX path of a generated test, or raise SuiteError."""
    if not isinstance(raw, str) or "\\" in raw or "\x00" in raw:
        raise SuiteError("test path: use a relative path with forward slashes")
    text = raw[2:] if raw.startswith("./") else raw
    path = PurePosixPath(text)
    if path.is_absolute() or TEST_PATH_RE.fullmatch(text) is None:
        raise SuiteError(f"test path {raw[:60]!r}: use a project-relative path of letters, digits and . _ - /")
    if any(part in ("", ".", "..") for part in text.split("/")):
        raise SuiteError(f"test path {raw[:60]!r}: '.' and '..' segments are not allowed")
    parts = path.name.split(".")
    if len(parts) < 3 or parts[-2] not in TEST_MARKERS or TEST_FILE_EXT_RE.fullmatch(parts[-1]) is None:
        raise SuiteError(f"test path {raw[:60]!r}: expected a Playwright test file such as name.spec.js or name.test.ts")
    target = root / text
    reject_links(root, target)
    if must_exist and not target.is_file():
        raise SuiteError(f"test file {text} does not exist")
    return path.as_posix()


def _check_session_ref(ref: str) -> str:
    if not isinstance(ref, str) or SESSION_REF_RE.fullmatch(ref) is None:
        raise SuiteError(f"invalid session id {str(ref)[:40]!r}")
    return ref


# ------------------------------------------------------------------------------ validation
def load_schema() -> dict:
    return qa_jsonschema.load_schema(SCHEMA_FILE)


def _entry_errors(root: Path, entries: list) -> list:
    errors = []
    seen = set()
    for index, entry in enumerate(entries):
        where = f"$.entries[{index}]"
        kind = entry.get(KIND)
        key = (kind, entry.get(REF) if kind == KIND_SESSION else entry.get(PATH))
        if key in seen:
            errors.append(f"{where}: duplicate entry")
        seen.add(key)
        try:
            if kind == KIND_SESSION and PATH not in entry and REF in entry:
                _check_session_ref(entry[REF])
            elif kind == KIND_TEST and REF not in entry and PATH in entry:
                check_test_path(root, entry[PATH], must_exist=False)
            else:
                errors.append(f"{where}: a {kind} entry needs {REF if kind == KIND_SESSION else PATH} and nothing else")
        except SuiteError as exc:
            errors.append(f"{where}: {exc}")
    return errors


def validate_suite(root: Path, doc, slug: str = "") -> list:
    """Return every problem found in a suite document; an empty list means valid."""
    errors = qa_jsonschema.validate_def(load_schema(), doc, DEF_SUITE)
    if errors:
        return errors
    errors = []
    if doc.get(SLUG) != slug and slug:
        errors.append(f"$.slug: must equal the file name ({slug})")
    if len(doc[ENTRIES]) > MAX_ENTRIES:
        errors.append(f"$.entries: at most {MAX_ENTRIES} entries")
    return errors + _entry_errors(root, doc[ENTRIES])


# ------------------------------------------------------------------------------ storage
def suite_file(root: Path, suites_dir: Path, slug: str) -> Path:
    check_slug(slug)
    reject_links(root, suites_dir)
    path = suites_dir / f"{slug}.json"
    reject_links(root, path)
    return path


def _write(root: Path, suites_dir: Path, doc: dict) -> Path:
    path = suite_file(root, suites_dir, doc[SLUG])
    doc[UPDATED_AT] = now()
    suites_dir.mkdir(parents=True, exist_ok=True)
    reject_links(root, suites_dir)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding=ENCODING)
    os.replace(tmp, path)
    return path


def load(root: Path, suites_dir: Path, slug: str) -> dict:
    path = suite_file(root, suites_dir, slug)
    if not path.is_file():
        raise SuiteError(f"suite '{slug}' not found (create it with 'qa-cli suite create {slug}')")
    if path.stat().st_size > MAX_SUITE_BYTES:
        raise SuiteError(f"suite '{slug}' is larger than {MAX_SUITE_BYTES} bytes")
    try:
        doc = json.loads(path.read_text(encoding=ENCODING))
    except (OSError, ValueError) as exc:
        raise SuiteError(f"suite '{slug}' is not readable JSON: {exc}") from None
    errors = validate_suite(root, doc, slug)
    if errors:
        raise SuiteError(f"suite '{slug}' is invalid: " + "; ".join(errors[:3]))
    return doc


# ------------------------------------------------------------------------------ operations
def create(root: Path, suites_dir: Path, slug: str, title: str = "", description: str = "", tags=None) -> dict:
    path = suite_file(root, suites_dir, slug)
    if path.exists():
        raise SuiteError(f"suite '{slug}' already exists")
    stamp = now()
    doc = {
        "schema": SCHEMA_ID, SLUG: slug, TITLE: (title or slug).strip() or slug,
        "description": (description or "").strip(), "created_at": stamp, UPDATED_AT: stamp,
        TAGS: check_tags(tags), ENTRIES: [],
    }
    _write(root, suites_dir, doc)
    return doc


def _entry_key(entry: dict):
    return (entry[KIND], entry[REF] if entry[KIND] == KIND_SESSION else entry[PATH])


def add_entry(root: Path, suites_dir: Path, sessions_dir: Path, slug: str, session=None, test=None, tags=None) -> dict:
    """Add one session (by id) or one generated test (by project-relative path) to a suite."""
    if bool(session) == bool(test):
        raise SuiteError("give exactly one of a session id or --test PATH")
    doc = load(root, suites_dir, slug)
    if len(doc[ENTRIES]) >= MAX_ENTRIES:
        raise SuiteError(f"a suite holds at most {MAX_ENTRIES} entries")
    if session:
        ref = _check_session_ref(session)
        folder = sessions_dir / ref
        reject_links(root, folder)
        if not folder.is_dir():
            raise SuiteError(f"session '{ref}' not found under {sessions_dir.name} (import it first)")
        entry = {KIND: KIND_SESSION, REF: ref}
    else:
        entry = {KIND: KIND_TEST, PATH: check_test_path(root, test)}
    if _entry_key(entry) in {_entry_key(e) for e in doc[ENTRIES]}:
        raise SuiteError(f"'{entry.get(REF) or entry.get(PATH)}' is already in suite '{slug}'")
    clean_tags = check_tags(tags)
    if clean_tags:
        entry[TAGS] = clean_tags
    doc[ENTRIES].append(entry)
    _write(root, suites_dir, doc)
    return doc


def remove_entry(root: Path, suites_dir: Path, slug: str, session=None, test=None) -> dict:
    if bool(session) == bool(test):
        raise SuiteError("give exactly one of a session id or --test PATH")
    doc = load(root, suites_dir, slug)
    wanted = (KIND_SESSION, session) if session else (KIND_TEST, (test[2:] if test.startswith("./") else test))
    kept = [e for e in doc[ENTRIES] if _entry_key(e) != wanted]
    if len(kept) == len(doc[ENTRIES]):
        raise SuiteError(f"'{wanted[1]}' is not in suite '{slug}'")
    doc[ENTRIES] = kept
    _write(root, suites_dir, doc)
    return doc


def delete(root: Path, suites_dir: Path, slug: str) -> None:
    path = suite_file(root, suites_dir, slug)
    if not path.is_file():
        raise SuiteError(f"suite '{slug}' not found")
    path.unlink()


def effective_tags(suite: dict, entry: dict) -> set:
    return set(suite[TAGS]) | set(entry.get(TAGS, []))


def select_entries(suite: dict, tag=None) -> list:
    """The entries `run` executes: all of them, or those whose own or suite tags include `tag`."""
    if tag is None:
        return list(suite[ENTRIES])
    check_tags([tag])
    return [e for e in suite[ENTRIES] if tag in effective_tags(suite, e)]


def summarize(doc: dict) -> dict:
    kinds = [e[KIND] for e in doc[ENTRIES]]
    return {
        SLUG: doc[SLUG], TITLE: doc[TITLE], TAGS: doc[TAGS],
        "sessions": kinds.count(KIND_SESSION), "tests": kinds.count(KIND_TEST),
        UPDATED_AT: doc[UPDATED_AT],
    }


def list_suites(root: Path, suites_dir: Path) -> list:
    """One summary row per suite file; an unreadable or invalid suite gets an `error` row."""
    rows = []
    if not suites_dir.is_dir():
        return rows
    reject_links(root, suites_dir)
    for path in sorted(suites_dir.glob("*.json")):
        slug = path.stem
        try:
            rows.append(summarize(load(root, suites_dir, slug)))
        except SuiteError as exc:
            rows.append({SLUG: slug, "error": str(exc)})
    return rows
