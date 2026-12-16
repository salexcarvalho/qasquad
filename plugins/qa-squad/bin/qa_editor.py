"""Editing a stored session: the operations behind the local UI (spec 006).

Only the Python standard library is used. Every edit is one transaction on the session folder:
the files it touches are saved first (in a journal next to the session folder), the change is
written atomically and durably (fsync of each file and of the folder), `SHA256SUMS` is refreshed, the
whole session is validated and mask-checked again, and any failure puts every file back exactly as it
was. A crash in the middle leaves the journal behind; `recover` (on the next edit and at daemon
start) rolls the session back and removes stale `.<name>.<hex>.tmp` files. A step that moves or disappears keeps `step_ref` in `console.jsonl`, `network.har` and
`manual_case.json` pointing at the same step (or at nothing).

Operations (`{"op": ..., ...}`): `move`, `delete`, `select_selector`, `set_value`,
`add_assertion` and `remove_assertion`. Nothing here trusts its input: indexes are integers inside
the step list, a Faker template must be one the generators know, and free text is checked for
secrets before it is stored.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from pathlib import Path

import qa_codegen
import qa_manual
import qa_session

STEPS = qa_session.STEPS_FILE
CONSOLE = qa_session.CONSOLE_FILE
HAR = qa_session.HAR_FILE
SUMS = qa_session.SUMS_FILE
MANUAL = qa_manual.MANUAL_CASE_FILE

JOURNAL_PREFIX = ".edit-"
JOURNAL_FILE = "journal.json"
COPY_RE = re.compile(r"^[0-9]{1,3}\.bak$")
TEMP_RE = re.compile(r"^\.[A-Za-z0-9._-]+\.[0-9a-f]{8}\.tmp$")
MANAGED = frozenset({STEPS, CONSOLE, HAR, SUMS, MANUAL})

MAX_STEPS = 5000
MAX_ASSERTIONS = 20
MAX_TEXT = 1000
MAX_SELECTOR = 500
STATUS_RANGE = range(100, 600)
CONTROL_CHARS = frozenset(chr(c) for c in list(range(0, 9)) + list(range(11, 32)) + [127])
INDEX = "index"
VALUE = "value"
TEMPLATE = "value_template"
MAX_VALUE = 2000
NO_SECRETS = "looks like a secret; keep secrets out of recorded sessions (use QA_<FIELD> variables)"


class EditError(qa_session.SessionError):
    """The request is not an allowed edit (the caller answers 400); a message that is safe to show."""


# ------------------------------------------------------------------------------ files
def _fsync_folder(path: Path) -> None:
    """Make a rename or a removal inside `path` durable (a no-op where folders cannot be opened)."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_file(path: Path) -> None:
    with open(path, "r+b") as handle:
        os.fsync(handle.fileno())


def _durable_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically and durably: temporary file, fsync, rename, fsync of the folder."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_folder(path.parent)


def journal_dir(root: Path) -> Path:
    """Where the edit journal of a session lives: next to the session folder, never inside it."""
    return root.parent / f"{JOURNAL_PREFIX}{root.name}"


class Backup:
    """Writes files of one session folder atomically and can put every one of them back.

    Before a file is first touched its original bytes are saved in the edit journal (a copy per
    file, then `journal.json` naming them, each made durable). A crash at any point therefore leaves
    enough on disk for `recover` to put the session back exactly as it was.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.saved: dict = {}
        self.journal = journal_dir(self.root)
        self.listed: dict = {}

    def keep(self, name: str) -> None:
        if name in self.saved:
            return
        path = self.root / name
        data = path.read_bytes() if path.is_file() else None
        self._journal(name, data)
        self.saved[name] = data

    def _journal(self, name: str, data) -> None:
        if not self.listed:
            self.journal.mkdir(mode=0o700, exist_ok=True)
            _fsync_folder(self.journal.parent)
        copy = None
        if data is not None:
            copy = f"{len(self.listed)}.bak"
            _durable_write(self.journal / copy, data)
        self.listed[name] = copy
        _durable_write(self.journal / JOURNAL_FILE, _dump({"files": self.listed}, compact=True))

    def write(self, name: str, data: bytes) -> None:
        self.keep(name)
        _durable_write(self.root / name, data)

    def remove(self, name: str) -> None:
        self.keep(name)
        (self.root / name).unlink(missing_ok=True)
        _fsync_folder(self.root)

    def restore(self) -> None:
        for name, data in self.saved.items():
            if data is None:
                (self.root / name).unlink(missing_ok=True)
            else:
                _durable_write(self.root / name, data)
        _fsync_folder(self.root)
        self.commit()

    def commit(self) -> None:
        """The edit is over (kept or rolled back): the journal is no longer needed."""
        _discard_journal(self.journal)


def _discard_journal(journal: Path) -> None:
    if journal.is_symlink() or journal.is_file():
        journal.unlink(missing_ok=True)
    elif journal.is_dir():
        shutil.rmtree(journal)
    if journal.parent.is_dir():
        _fsync_folder(journal.parent)


def _read_journal(journal: Path) -> dict:
    """The files an interrupted edit had saved: {name: backup copy or None}, only names this module manages."""
    try:
        doc = json.loads((journal / JOURNAL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # the crash came before the first file was touched
    files = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files, dict):
        return {}
    return {name: copy for name, copy in files.items()
            if name in MANAGED and (copy is None or (isinstance(copy, str) and COPY_RE.match(copy)))}


def _stale_temporaries(root: Path) -> list:
    return [p for p in root.glob(".*.tmp") if TEMP_RE.match(p.name) and p.is_file() and not p.is_symlink()]


def recover(root: Path) -> bool:
    """Finish what a crash interrupted in one session folder; True when anything was put right.

    An unfinished edit is rolled back from its journal (an edit is only acknowledged after the
    journal is discarded, so the caller never saw it succeed), and temporary files left behind are
    removed. Call it while no edit runs on `root` (the daemon holds its session lock).
    """
    root = Path(root)
    journal, changed = journal_dir(root), False
    if root.is_dir() and (journal.is_dir() or journal.is_symlink()):
        for name, copy in _read_journal(journal).items():
            if copy is None:
                (root / name).unlink(missing_ok=True)
            else:
                _durable_write(root / name, (journal / copy).read_bytes())
        _fsync_folder(root)
        _discard_journal(journal)
        changed = True
    for stale in _stale_temporaries(root) if root.is_dir() else []:
        stale.unlink(missing_ok=True)
        changed = True
    return changed


def recover_all(sessions_dir: Path) -> list:
    """Run `recover` over every stored session (at daemon start); returns the ids that were put right."""
    sessions_dir, fixed = Path(sessions_dir), []
    if not sessions_dir.is_dir():
        return fixed
    for entry in sorted(sessions_dir.iterdir()):
        if entry.name.startswith(JOURNAL_PREFIX):
            root = sessions_dir / entry.name[len(JOURNAL_PREFIX):]
        elif qa_session.ID_RE.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
            root = entry
        else:
            continue
        if not root.is_symlink() and recover(root):
            fixed.append(root.name)
        elif entry.name.startswith(JOURNAL_PREFIX) and not root.is_dir():
            _discard_journal(entry)  # the session itself is gone
    return fixed


def _dump(value, compact: bool = False) -> bytes:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":")) if compact else \
        json.dumps(value, indent=2, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def _ready(root: Path) -> None:
    """Refuse to edit a session that is not valid and clean to begin with (after finishing an interrupted edit)."""
    if root.is_symlink() or not root.is_dir():
        raise EditError("session not found")
    recover(root)
    errors = qa_session.validate_session(root)
    if errors:
        raise qa_session.SessionError("the session is invalid: " + "; ".join(errors[:3]))


def _finish(root: Path, backup: Backup, leaks_before: int) -> None:
    """Refresh the checksums, check the whole session again and roll everything back on any problem."""
    try:
        if (root / SUMS).exists():
            backup.keep(SUMS)
            qa_session.write_checksums(root)
            _fsync_file(root / SUMS)
        errors = qa_session.validate_session(root)
        if errors:
            raise qa_session.SessionError("the change makes the session invalid: " + "; ".join(errors[:3]))
        if len(qa_session.scan_masking(root)) > leaks_before:
            raise qa_session.SessionError("the change would store a value that looks like a secret")
    except Exception:
        backup.restore()
        raise


def _transaction(root: Path, change) -> None:
    """Run `change(backup)` on a valid session and keep the result only when it is valid and masked."""
    _ready(root)
    leaks_before = len(qa_session.scan_masking(root))
    backup = Backup(root)
    try:
        change(backup)
    except Exception:
        backup.restore()
        raise
    _finish(root, backup, leaks_before)
    backup.commit()


# ------------------------------------------------------------------------------ argument checks
def _int(request: dict, field: str, count: int = None) -> int:
    value = request.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise EditError(f"{field}: must be a non-negative integer")
    if count is not None and value >= count:
        raise EditError(f"{field}: {value} is outside 0 to {count - 1}")
    return value


def _free_text(value, field: str, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EditError(f"{field}: must be a non-empty string")
    if len(value) > limit or any(ch in CONTROL_CHARS for ch in value):
        raise EditError(f"{field}: at most {limit} characters and no control characters")
    if qa_session.text_rules(value):
        raise EditError(f"{field}: {NO_SECRETS}")
    return value


def faker_templates() -> list:
    """The Faker placeholders the generators understand, as `{{faker.group.name}}` strings."""
    return sorted("{{faker.%s.%s}}" % pair for pair in qa_codegen.FAKER_MAP)


def _faker_template(value) -> str:
    match = qa_codegen.FAKER_RE.match(value) if isinstance(value, str) else None
    if match is None or tuple(match.groups()) not in qa_codegen.FAKER_MAP:
        raise EditError("value_template: choose one of the supported Faker placeholders")
    return value


# ------------------------------------------------------------------------------ step operations
# Each handler changes the step list in place and returns None, or the list that says where every
# old step went (the new index, or None when it was removed).
def _moved(order: list) -> list:
    where = [None] * len(order)
    for new, old in enumerate(order):
        where[old] = new
    return where


def op_move(steps: list, request: dict):
    index, target = _int(request, INDEX, len(steps)), _int(request, "to", len(steps))
    order = list(range(len(steps)))
    order.insert(target, order.pop(index))
    steps[:] = [steps[old] for old in order]
    return _moved(order)


def op_delete(steps: list, request: dict):
    index = _int(request, INDEX, len(steps))
    if len(steps) < 2:
        raise EditError("a session keeps at least one step")
    del steps[index]
    return [None if old == index else old - (old > index) for old in range(len(steps) + 1)]


def op_select_selector(steps: list, request: dict):
    step = steps[_int(request, INDEX, len(steps))]
    alternatives = step.get("selectors")
    if not isinstance(alternatives, list) or not alternatives:
        raise EditError("this step has no recorded selector alternatives")
    chosen = _int(request, "alternative", len(alternatives))
    pinned = request.get("pinned", True)
    if not isinstance(pinned, bool):
        raise EditError("pinned: must be true or false")
    alternatives.insert(0, alternatives.pop(chosen))
    if pinned:
        step["selector_pinned"] = True
    else:
        step.pop("selector_pinned", None)
    return None


def _set_template(step: dict, template) -> None:
    if template is None:
        step.pop(TEMPLATE, None)
    elif step.get("masked") is True or step.get(VALUE) == qa_session.MASKED:
        raise EditError("a masked value is read from an environment variable; it cannot take a Faker template")
    else:
        step[TEMPLATE] = _faker_template(template)


def op_set_value(steps: list, request: dict):
    step = steps[_int(request, INDEX, len(steps))]
    if step.get("type") != "change":
        raise EditError("only a change step has a value")
    if TEMPLATE not in request and VALUE not in request:
        raise EditError("give value_template, value or both")
    if VALUE in request:
        if step.get("masked") is True or step.get(VALUE) == qa_session.MASKED:
            raise EditError("a masked value cannot be replaced by a typed one")
        typed = request[VALUE]
        step[VALUE] = typed if typed == "" else _free_text(typed, VALUE, MAX_VALUE)
    if TEMPLATE in request:
        _set_template(step, request[TEMPLATE])
    return None


def _expected(kind: str, value):
    if kind == "network_status":
        if isinstance(value, bool) or not isinstance(value, int) or value not in STATUS_RANGE:
            raise EditError("expected: a network_status assertion needs an HTTP status from 100 to 599")
        return value
    return _free_text(value, "expected")


def op_add_assertion(steps: list, request: dict):
    step = steps[_int(request, INDEX, len(steps))]
    kind = request.get("type")
    if kind not in qa_session.ASSERTION_TYPES:
        raise EditError("type: choose one of " + ", ".join(qa_session.ASSERTION_TYPES))
    assertion = {"type": kind, "expected": _expected(kind, request.get("expected")),
                 "source": "user", "confirmed": True}
    if request.get("selector") not in (None, ""):
        assertion["selector"] = _free_text(request["selector"], "selector", MAX_SELECTOR)
    held = step.setdefault("assertions", [])
    if len(held) >= MAX_ASSERTIONS:
        raise EditError(f"a step holds at most {MAX_ASSERTIONS} assertions")
    held.append(assertion)
    return None


def op_remove_assertion(steps: list, request: dict):
    step = steps[_int(request, INDEX, len(steps))]
    held = step.get("assertions") or []
    del held[_int(request, "position", len(held))]
    if not held:
        step.pop("assertions", None)
    return None


OPERATIONS = {
    "move": op_move, "delete": op_delete, "select_selector": op_select_selector,
    "set_value": op_set_value, "add_assertion": op_add_assertion, "remove_assertion": op_remove_assertion,
}


# ------------------------------------------------------------------------------ step references
def _remap(ref, where: list):
    if isinstance(ref, int) and not isinstance(ref, bool) and 0 <= ref < len(where):
        return where[ref]
    return None


def _remap_console(root: Path, backup: Backup, where: list) -> None:
    lines = []
    for line in (root / CONSOLE).read_text(encoding="utf-8").splitlines():
        entry = json.loads(line) if line.strip() else None
        if isinstance(entry, dict) and entry.get("step_ref") is not None:
            entry["step_ref"] = _remap(entry["step_ref"], where)
            line = json.dumps(entry, ensure_ascii=False)
        lines.append(line)
    backup.write(CONSOLE, ("\n".join(lines) + "\n" if lines else "").encode("utf-8"))


def _remap_har(root: Path, backup: Backup, where: list) -> None:
    har = json.loads((root / HAR).read_text(encoding="utf-8"))
    for entry in har["log"]["entries"]:
        if isinstance(entry, dict) and entry.get("_qa_step_ref") is not None:
            entry["_qa_step_ref"] = _remap(entry["_qa_step_ref"], where)
    backup.write(HAR, _dump(har, compact=True))


def _remap_manual(root: Path, backup: Backup, where: list) -> None:
    case = qa_manual.read(root)
    if case is None:
        return
    for step in case["steps"]:
        if "step_ref" in step:
            ref = _remap(step["step_ref"], where)
            if ref is None:
                del step["step_ref"]
            else:
                step["step_ref"] = ref
    backup.write(MANUAL, _dump(case))


def _remap_all(root: Path, backup: Backup, where: list) -> None:
    _remap_console(root, backup, where)
    _remap_har(root, backup, where)
    _remap_manual(root, backup, where)


# ------------------------------------------------------------------------------ public API
def edit(root: Path, request) -> dict:
    """Apply one edit request to the session folder `root`; returns {"steps": number of steps}."""
    if not isinstance(request, dict) or request.get("op") not in OPERATIONS:
        raise EditError("op: choose one of " + ", ".join(sorted(OPERATIONS)))
    handler = OPERATIONS[request["op"]]
    result = {}

    def change(backup: Backup) -> None:
        doc = json.loads((root / STEPS).read_text(encoding="utf-8"))
        if len(doc["steps"]) > MAX_STEPS or not all(isinstance(s, dict) for s in doc["steps"]):
            raise EditError("this session is too large or malformed to edit")
        where = handler(doc["steps"], request)
        backup.write(STEPS, _dump(doc))
        if where is not None:
            _remap_all(root, backup, where)
        result["steps"] = len(doc["steps"])

    _transaction(Path(root), change)
    return result


def save_manual_case(root: Path, payload) -> dict:
    """Create or replace the manual case of a session; returns the stored document."""
    root = Path(root)
    holder = {}

    def change(backup: Backup) -> None:
        meta = json.loads((root / qa_session.META_FILE).read_text(encoding="utf-8"))
        count = len(json.loads((root / STEPS).read_text(encoding="utf-8"))["steps"])
        try:
            previous = qa_manual.read(root)
            doc = qa_manual.build(payload, meta["id"], count, previous if isinstance(previous, dict) else None)
        except qa_manual.ManualCaseError as exc:
            raise EditError(str(exc)) from None
        if any(qa_session.text_rules(text) for text in qa_manual.texts_of(doc)):
            raise EditError(f"manual case: {NO_SECRETS}")
        backup.write(MANUAL, _dump(doc))
        holder["doc"] = doc

    _transaction(root, change)
    return holder["doc"]


def delete_manual_case(root: Path) -> None:
    root = Path(root)
    if not (root / MANUAL).is_file():
        raise EditError("this session has no manual case")
    _transaction(root, lambda backup: backup.remove(MANUAL))
