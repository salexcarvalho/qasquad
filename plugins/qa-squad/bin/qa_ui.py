"""What the local UI reads: its static files and the data of a stored session (spec 006).

Only the Python standard library is used. The page is three static files with no external
resource (no CDN, no font, no analytics); this module serves them from the plugin folder by a fixed
list of names, never by a path the request chose. Session data is plain JSON: the page puts every
value into the document with `textContent`, so nothing here escapes HTML and nothing needs to.
"""
from __future__ import annotations

from pathlib import Path

import qa_codegen
import qa_editor
import qa_manual
import qa_session

UI_DIR = Path(__file__).resolve().parent / "ui"
HTML_TYPE = "text/html; charset=utf-8"
JS_TYPE = "text/javascript; charset=utf-8"
CSS_TYPE = "text/css; charset=utf-8"
# URL name under /ui/ -> (file, content type). The empty name is the page itself.
ASSETS = {
    "": ("index.html", HTML_TYPE),
    "core.js": ("core.js", JS_TYPE),
    "app.js": ("app.js", JS_TYPE),
    "app.css": ("app.css", CSS_TYPE),
}
MAX_ASSET_BYTES = 512 * 1024


def asset(name: str):
    """(bytes, content type) of a static file, or None for any name that is not on the list."""
    entry = ASSETS.get(name)
    if entry is None:
        return None
    path = UI_DIR / entry[0]
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ASSET_BYTES:
        return None
    return path.read_bytes(), entry[1]


def list_rows(sessions_dir: Path) -> list:
    """The stored sessions the editor can open: real folders only, each with its manual case flag."""
    rows = []
    for folder in sorted(sessions_dir.iterdir()) if sessions_dir.is_dir() else []:
        if folder.is_symlink() or not folder.is_dir() or qa_session.ID_RE.fullmatch(folder.name) is None:
            continue
        errors: list = []
        meta = qa_session.read_json(folder / qa_session.META_FILE, qa_session.META_FILE, errors)
        steps = qa_session.read_json(folder / qa_session.STEPS_FILE, qa_session.STEPS_FILE, errors)
        if errors or not isinstance(meta, dict) or meta.get("id") != folder.name or not isinstance(steps, dict):
            continue
        rows.append({
            "id": folder.name, "title": str(meta.get("title", "")), "started_at": str(meta.get("started_at", "")),
            "steps": len(steps.get("steps") or []), "video": bool((meta.get("capture") or {}).get("video")),
            "manual_case": (folder / qa_manual.MANUAL_CASE_FILE).is_file(),
        })
    return rows


def _checked(root: Path) -> dict:
    """The loaded session, refused when it is invalid or still holds a value that looks like a secret."""
    if root.is_symlink() or not root.is_dir():
        raise qa_editor.EditError("session not found")
    errors = qa_session.validate_session(root)
    if errors:
        raise qa_session.SessionError("the session is invalid: " + "; ".join(errors[:3]))
    leaks = qa_session.scan_masking(root)
    if leaks:
        raise qa_session.SessionError(
            f"mask-check found {len(leaks)} unmasked value(s); run 'qa-cli session mask-check {root.name}'")
    return qa_session.load_session(root)


def _counts(session: dict) -> tuple:
    console, requests = {}, {}
    for entry in session["console"]:
        ref = entry.get("step_ref")
        if isinstance(ref, int):
            console[ref] = console.get(ref, 0) + 1
    for entry in session["entries"]:
        ref = entry.get("_qa_step_ref") if isinstance(entry, dict) else None
        if isinstance(ref, int):
            requests[ref] = requests.get(ref, 0) + 1
    return console, requests


def session_detail(root: Path) -> dict:
    """Everything the editor shows for one session: steps with their evidence counts, case, options."""
    session = _checked(Path(root))
    console, requests = _counts(session)
    steps = [{**step, "index": index, "label": qa_session.step_label(step),
              "console": console.get(index, 0), "requests": requests.get(index, 0)}
             for index, step in enumerate(session["steps"])]
    meta = session["meta"]
    return {
        "id": meta["id"], "title": meta["title"], "start_url": meta["start_url"],
        "video": bool(meta["capture"]["video"]), "steps": steps,
        "manual_case": qa_manual.read(root), "faker": qa_editor.faker_templates(),
        "assertion_types": list(qa_session.ASSERTION_TYPES), "frameworks": list(qa_codegen.FRAMEWORKS),
    }


def generated_test(root: Path, framework: str) -> dict:
    """The test the generators produce now, from the stored (possibly edited) steps."""
    session = _checked(Path(root))
    try:
        return qa_codegen.generate(session, framework)
    except qa_codegen.CodegenError as exc:
        raise qa_editor.EditError(str(exc)) from None
