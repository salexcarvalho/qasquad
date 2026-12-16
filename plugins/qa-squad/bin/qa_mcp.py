#!/usr/bin/env python3
"""MCP server (stdio) that gives agents read access to recorded sessions.

Only the Python standard library is used. Transport: newline-delimited JSON-RPC 2.0 on stdin and
stdout (MCP stdio transport); nothing but protocol messages is ever written to stdout. The server
reads sessions straight from disk (`.qa/sessions/<id>/`) and does not need the daemon.

Safety rules (threat model T7):
- A session is served only when it validates and passes the independent mask-check; otherwise the
  tool answers with an error and no content (fail closed).
- Every string that leaves the server goes through `clean()`, which applies the secret patterns of
  `qa_redact` again (defense in depth), and every list is paginated and size-capped.
- Screenshots are pixels and cannot be masked: they are returned only when the caller asks for one
  step explicitly (`include_data`) and only below a size cap.
- Paths come from a session id checked against the schema's id pattern; links are never followed.

Environment: `QA_SESSIONS_DIR` overrides the sessions folder; otherwise `CLAUDE_PROJECT_DIR`
(or the current directory) plus `.qa/sessions`.
"""
from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_codegen  # noqa: E402
import qa_redact  # noqa: E402
import qa_session  # noqa: E402

SERVER_NAME = "qa-squad-sessions"
SERVER_VERSION = "0.8.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
CLI = Path(__file__).resolve().with_name("qa-cli")
DESCRIPTION_KEY = "description"
OFFSET_KEY = "video_offset_ms"
SESSION_KEY = "session_id"

DEFAULT_LIMIT = 25
MAX_LIMIT = 100
MAX_RESPONSE_CHARS = 60000
MAX_TEXT_CHARS = 600
MAX_BODY_CHARS = 1500
MAX_CODE_CHARS = 60000
MAX_IMAGE_BYTES = 1024 * 1024
LEVEL_ORDER = {"debug": 0, "log": 1, "info": 1, "warn": 2, "error": 3}
SEVERITIES = ["critical", "high", "medium", "low"]

STATUS_RE = re.compile(r"^(>=|<=|>|<|=)?(\d{3})$")
STATUS_CLASS_RE = re.compile(r"^([1-5])xx$")
COMPARE = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
           "<": lambda a, b: a < b, "=": lambda a, b: a == b}

SESSION_ID_PROP = {"type": "string", DESCRIPTION_KEY: "Session id under .qa/sessions"}
PAGE_PROPS = {
    "offset": {"type": "integer", "minimum": 0, DESCRIPTION_KEY: "First item to return (default 0)"},
    "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT,
              DESCRIPTION_KEY: f"Items per page (default {DEFAULT_LIMIT})"},
}


class ToolError(Exception):
    """A failure reported to the model as an `isError` tool result."""


# ------------------------------------------------------------------------------ safety layer
def clean(value):
    """Mask secrets in every string of a JSON-like value."""
    if isinstance(value, str):
        return qa_redact.redact_strict(qa_redact.sanitize_text(value)[0])
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value


def short(text, limit: int = MAX_TEXT_CHARS) -> str:
    text = str(text if text is not None else "")
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def sessions_dir() -> Path:
    override = os.environ.get("QA_SESSIONS_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("CLAUDE_PROJECT_DIR", Path.cwd())) / ".qa" / "sessions"


def project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR", Path.cwd()))


_CACHE: dict = {}


def _stamp(root: Path) -> tuple:
    names = (qa_session.META_FILE, qa_session.STEPS_FILE, qa_session.HAR_FILE,
             qa_session.CONSOLE_FILE, qa_session.SUMS_FILE)
    out = []
    for name in names:
        try:
            info = (root / name).stat()
            out.append((info.st_mtime_ns, info.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def open_session(session_id) -> dict:
    """Load a session that validates and passes mask-check; anything else is refused."""
    if not isinstance(session_id, str) or not qa_session.ID_RE.match(session_id):
        raise ToolError("session_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    root = sessions_dir() / session_id
    if root.is_symlink() or not root.is_dir():
        raise ToolError(f"session '{session_id}' not found")
    stamp = _stamp(root)
    cached = _CACHE.get(session_id)
    if cached and cached[0] == stamp and cached[2] == str(root):
        return cached[1]
    errors = qa_session.validate_session(root)
    if errors:
        raise ToolError("session is invalid: " + "; ".join(errors[:3]))
    findings = qa_session.scan_masking(root)
    if findings:
        raise ToolError(f"session refused: mask-check found {len(findings)} unmasked value(s); "
                        f"run 'qa-cli session mask-check {session_id}'")
    session = qa_session.load_session(root)
    _CACHE[session_id] = (stamp, session, str(root))
    return session


# ------------------------------------------------------------------------------ arguments
def int_arg(args: dict, name: str, default: int, low: int, high: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{name} must be an integer")
    return max(low, min(high, value))


def page_args(args: dict) -> tuple:
    return int_arg(args, "offset", 0, 0, 10**9), int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)


def optional_step(args: dict, session: dict):
    if args.get("step") is None:
        return None
    index = int_arg(args, "step", 0, -1, 10**9)
    if not 0 <= index < len(session["steps"]):
        raise ToolError(f"step {args.get('step')} does not exist (the session has {len(session['steps'])} steps)")
    return index


def paginate(items: list, offset: int, limit: int, key: str = "items") -> dict:
    page = items[offset: offset + limit]
    end = offset + len(page)
    return {"total": len(items), "offset": offset, "limit": limit, key: page,
            "next_offset": end if end < len(items) else None, "truncated": False}


def fit(payload: dict, key: str = "items") -> dict:
    """Drop trailing items until the serialized payload fits the response cap."""
    items = payload[key]
    while len(json.dumps(payload)) > MAX_RESPONSE_CHARS and len(items) > 1:
        items.pop()
        payload["truncated"] = True
        payload["next_offset"] = payload["offset"] + len(items)
    return payload


# ------------------------------------------------------------------------------ tools
def tool_list_sessions(args: dict) -> dict:
    offset, limit = page_args(args)
    root = sessions_dir()
    rows = qa_session.list_sessions(root) if root.is_dir() else []
    return paginate(rows, offset, limit, "sessions")


def tool_get_session(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    summary = qa_session.show_summary(session)
    summary["failure_signals"] = summary["failure_signals"][:MAX_LIMIT]
    return summary


def _step_row(session: dict, index: int) -> dict:
    step = session["steps"][index]
    console, entries = qa_session.events_for_step(session, index)
    row = {
        "step": index, "type": step.get("type"), "ts": step.get("ts"), "url": step.get("url"),
        "role": step.get("role"), "name": short(step.get("name"), 200),
        "value": short(step.get("value"), 200) if "value" in step else None,
        "masked": step.get("masked") is True, "selectors": (step.get("selectors") or [])[:3],
        "assertions": step.get("assertions") or [], OFFSET_KEY: step.get(OFFSET_KEY),
        "console": len(console), "requests": len(entries),
        "failures": qa_session.failure_signals(console, entries)[:5],
    }
    return {k: v for k, v in row.items() if k in ("step", "type") or (v is not None and v is not False and v != [])}


def tool_get_steps(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    offset, limit = page_args(args)
    only = optional_step(args, session)
    indexes = [only] if only is not None else list(range(len(session["steps"])))
    page = paginate(indexes, offset, limit, "steps")
    page["steps"] = [_step_row(session, i) for i in page["steps"]]
    return fit(page, "steps")


def status_matcher(spec):
    """Turn `500`, `>=400` or `5xx` into a predicate; invalid input is an error."""
    if spec is None:
        return lambda _status: True
    text = str(spec).replace(" ", "")
    klass = STATUS_CLASS_RE.match(text)
    if klass:
        base = int(klass.group(1)) * 100
        return lambda status: base <= status < base + 100
    match = STATUS_RE.match(text)
    if not match:
        raise ToolError("status must look like 500, >=400 or 5xx")
    op, number = match.group(1) or "=", int(match.group(2))
    return lambda status: COMPARE[op](status, number)


def _host_of(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0].split("@")[-1].split(":", 1)[0].lower()


def _network_row(entry: dict, include_headers: bool, include_bodies: bool) -> dict:
    req, res = entry["request"], entry["response"]
    row = {"method": req.get("method"), "url": short(req.get("url"), 300), "status": res.get("status"),
           "statusText": res.get("statusText", ""), "time_ms": entry.get("time"),
           "started": entry.get("startedDateTime"), "step_ref": entry.get("_qa_step_ref"),
           OFFSET_KEY: entry.get("_qa_video_offset_ms")}
    if include_headers:
        row["request_headers"] = req.get("headers", [])[:30]
        row["response_headers"] = res.get("headers", [])[:30]
    if include_bodies:
        for side, node in (("request_body", (req.get("postData") or {}).get("text")),
                           ("response_body", (res.get("content") or {}).get("text"))):
            if isinstance(node, str):
                row[side] = short(node, MAX_BODY_CHARS)
    return row


def tool_get_network(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    offset, limit = page_args(args)
    matches = status_matcher(args.get("status"))
    domain = str(args.get("domain") or "").lower()
    only = optional_step(args, session)
    rows = []
    for entry in session["entries"]:
        status = entry["response"].get("status", 0)
        if not matches(status):
            continue
        if domain and domain not in _host_of(entry["request"].get("url", "")):
            continue
        if only is not None and entry.get("_qa_step_ref") != only:
            continue
        rows.append(entry)
    page = paginate(rows, offset, limit, "requests")
    page["requests"] = [_network_row(e, args.get("include_headers") is True, args.get("include_bodies") is True)
                        for e in page["requests"]]
    return fit(page, "requests")


def tool_get_console(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    offset, limit = page_args(args)
    level = args.get("level")
    if level is not None and level not in LEVEL_ORDER:
        raise ToolError(f"level must be one of {', '.join(LEVEL_ORDER)}")
    only = optional_step(args, session)
    rows = []
    for item in session["console"]:
        if level is not None and LEVEL_ORDER.get(item.get("level"), 0) < LEVEL_ORDER[level]:
            continue
        if only is not None and item.get("step_ref") != only:
            continue
        rows.append({"ts": item.get("ts"), "level": item.get("level"), "source": item.get("source"),
                     "text": short(item.get("text")), "stack": short(item.get("stack"), 1200) or None,
                     "url": item.get("url"), "step_ref": item.get("step_ref")})
    page = paginate(rows, offset, limit, "entries")
    page["entries"] = [{k: v for k, v in r.items() if v is not None} for r in page["entries"]]
    return fit(page, "entries")


def _frame_rows(root: Path) -> list:
    rows = []
    folder = root / qa_session.FRAMES_DIR
    if folder.is_symlink() or not folder.is_dir():
        return rows
    for path in sorted(folder.iterdir()):
        match = re.fullmatch(r"step-(\d+)\.(?:png|jpe?g|webp)", path.name)
        if match and qa_session.is_contained_file(root, path):
            rows.append({"step": int(match.group(1)), "file": path.name, "bytes": path.stat().st_size})
    return rows


def tool_get_frames(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    offset, limit = page_args(args)
    rows = _frame_rows(session["root"])
    only = optional_step(args, session)
    if only is not None:
        rows = [r for r in rows if r["step"] == only]
    page = paginate(rows, offset, limit, "frames")
    page["note"] = ("Screenshots show the screen as recorded and cannot be masked; pass include_data "
                    "with one step to receive an image.")
    if args.get("include_data") is True:
        if only is None or not rows:
            raise ToolError("include_data needs a step that has a frame")
        frame = qa_session.frame_for_step(session["root"], only)
        if frame is None or frame.stat().st_size > MAX_IMAGE_BYTES:
            raise ToolError("the frame is missing or larger than the image size cap")
        mime = {".png": "image/png", ".webp": "image/webp"}.get(frame.suffix.lower(), "image/jpeg")
        page["_image"] = {"type": "image", "data": base64.b64encode(frame.read_bytes()).decode("ascii"),
                          "mimeType": mime}
    return page


def _run_cli(*cli_args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project_dir()))
    return subprocess.run([sys.executable, str(CLI), *cli_args], env=env, text=True,  # noqa: S603
                          capture_output=True, timeout=120, check=False)


def tool_create_bug(args: dict) -> dict:
    open_session(args.get(SESSION_KEY))
    step = int_arg(args, "step", -1, -1, 10**9)
    if step < 0:
        raise ToolError("step is required")
    command = ["session", "to-bug", args[SESSION_KEY], "--step", str(step)]
    severity = args.get("severity")
    if severity is not None:
        if severity not in SEVERITIES:
            raise ToolError(f"severity must be one of {', '.join(SEVERITIES)}")
        command += ["--severity", severity]
    for field in ("expected", "summary", "hypothesis", "classification"):
        if args.get(field):
            command += [f"--{field}", short(args[field], 1000)]
    result = _run_cli(*command)
    if result.returncode != 0:
        raise ToolError(short(result.stderr.strip() or "session to-bug failed", 800))
    bug_id = result.stdout.strip().splitlines()[-1]
    return {"bug_id": bug_id, "report": f"docs/qa/bugs/{bug_id}/BUG-REPORT.md"}


def tool_generate_test(args: dict) -> dict:
    session = open_session(args.get(SESSION_KEY))
    try:
        result = qa_codegen.generate(session, str(args.get("framework")))
    except qa_codegen.CodegenError as exc:
        raise ToolError(str(exc)) from exc
    payload = {"filename": result["filename"], "framework": args["framework"], "notes": result["notes"],
               "code": short(result["code"], MAX_CODE_CHARS), "truncated": len(result["code"]) > MAX_CODE_CHARS}
    if args.get("write") is True:
        payload["written_to"] = _write_test(args, result)
    return payload


def _safe_filename(name) -> str:
    """A bare file name: no separator, no `..`, no NUL."""
    text = str(name or "")
    if not text or text in (".", "..") or any(c in text for c in ("/", "\\", "\x00")) or Path(text).name != text:
        raise ToolError("the generated file name is not a plain file name")
    return text


def _target_folder(base: Path, directory) -> Path:
    """The folder to write into, resolved (symlinks followed) and required to stay inside `base`."""
    folder = (base / str(directory or "tests/qa-recorded")).resolve()
    try:
        folder.relative_to(base)
    except ValueError as exc:
        raise ToolError("directory must stay inside the project") from exc
    return folder


def _open_target(target: Path, overwrite: bool) -> int:
    """Open the file without following a symlink; never truncates before the file is vetted."""
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if not overwrite:
        flags |= os.O_EXCL
    try:
        return os.open(target, flags, 0o644)
    except FileExistsError as exc:
        raise ToolError(f"{target.name} exists; pass overwrite to replace it") from exc
    except OSError as exc:
        raise ToolError(f"cannot write {target.name}: {exc.strerror or 'refused'}") from exc


def _write_test(args: dict, result: dict) -> str:
    base = project_dir().resolve()
    folder = _target_folder(base, args.get("directory"))
    target = folder / _safe_filename(result["filename"])
    if target.is_symlink():
        raise ToolError(f"{target.name} is a symbolic link; refusing to write through it")
    folder.mkdir(parents=True, exist_ok=True)
    if _target_folder(base, args.get("directory")) != folder:
        raise ToolError("directory changed while writing; refusing")
    fd = _open_target(target, args.get("overwrite") is True)
    with os.fdopen(fd, "wb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ToolError(f"{target.name} is not a plain single-link file; refusing to overwrite it")
        handle.truncate(0)
        handle.write(result["code"].encode("utf-8"))
    return target.relative_to(base).as_posix()


def _schema(properties: dict, required: list = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [],
            "additionalProperties": False}


TOOLS = {
    "list_sessions": (tool_list_sessions, "List recorded sessions (id, title, steps, video).",
                      _schema(dict(PAGE_PROPS))),
    "get_session": (tool_get_session, "Summary of one session, including steps with failures.",
                    _schema({SESSION_KEY: SESSION_ID_PROP}, [SESSION_KEY])),
    "get_steps": (tool_get_steps, "Paginated steps with locators, assertions and per-step counts.",
                  _schema({SESSION_KEY: SESSION_ID_PROP, "step": {"type": "integer", "minimum": 0},
                           **PAGE_PROPS}, [SESSION_KEY])),
    "get_network": (tool_get_network, "Paginated requests. Filters: status (500, >=400, 5xx), domain, step.",
                    _schema({SESSION_KEY: SESSION_ID_PROP, "status": {"type": ["string", "integer"]},
                             "domain": {"type": "string"}, "step": {"type": "integer", "minimum": 0},
                             "include_headers": {"type": "boolean"}, "include_bodies": {"type": "boolean"},
                             **PAGE_PROPS}, [SESSION_KEY])),
    "get_console": (tool_get_console, "Paginated console lines; level is a minimum (warn returns warn and error).",
                    _schema({SESSION_KEY: SESSION_ID_PROP, "level": {"enum": list(LEVEL_ORDER)},
                             "step": {"type": "integer", "minimum": 0}, **PAGE_PROPS}, [SESSION_KEY])),
    "get_frames": (tool_get_frames, "List step screenshots; one frame can be returned as an image.",
                   _schema({SESSION_KEY: SESSION_ID_PROP, "step": {"type": "integer", "minimum": 0},
                            "include_data": {"type": "boolean"}, **PAGE_PROPS}, [SESSION_KEY])),
    "create_bug_from_session": (
        tool_create_bug, "Create docs/qa/bugs/BUG-* from one step (validates and mask-checks first).",
        _schema({SESSION_KEY: SESSION_ID_PROP, "step": {"type": "integer", "minimum": 0},
                 "severity": {"enum": SEVERITIES}, "expected": {"type": "string"},
                 "summary": {"type": "string"}, "hypothesis": {"type": "string"},
                 "classification": {"type": "string"}}, [SESSION_KEY, "step"])),
    "generate_test": (
        tool_generate_test, "Generate a test from a session for one framework; optionally write it to the project.",
        _schema({SESSION_KEY: SESSION_ID_PROP, "framework": {"enum": list(qa_codegen.FRAMEWORKS)},
                 "write": {"type": "boolean"}, "directory": {"type": "string"},
                 "overwrite": {"type": "boolean"}}, [SESSION_KEY, "framework"])),
}


# ------------------------------------------------------------------------------ protocol
def tool_result(payload: dict, is_error: bool = False) -> dict:
    image = payload.pop("_image", None) if isinstance(payload, dict) else None
    text = json.dumps(clean(payload), ensure_ascii=False)
    content = [{"type": "text", "text": text}]
    if image:
        content.append(image)
    return {"content": content, "isError": is_error}


def call_tool(params: dict) -> dict:
    name = params.get("name")
    if name not in TOOLS:
        raise ValueError(f"unknown tool: {name}")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    try:
        return tool_result(TOOLS[name][0](arguments))
    except ToolError as exc:
        return tool_result({"error": str(exc)}, is_error=True)
    except (qa_session.SessionError, OSError, subprocess.SubprocessError) as exc:
        return tool_result({"error": short(exc, 400)}, is_error=True)


def list_tools() -> dict:
    return {"tools": [{"name": n, DESCRIPTION_KEY: d, "inputSchema": s} for n, (_f, d, s) in TOOLS.items()]}


def handle(message: dict):
    """Return the JSON-RPC response for one request, or None for a notification."""
    method, ident = message.get("method"), message.get("id")
    if ident is None:
        return None
    try:
        if method == "initialize":
            wanted = (message.get("params") or {}).get("protocolVersion")
            version = wanted if wanted in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            result = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = list_tools()
        elif method == "tools/call":
            result = call_tool(message.get("params") or {})
        else:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"method not found: {method}"}}
    except ValueError as exc:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": str(exc)}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(message) if isinstance(message, dict) else {
                "jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(serve())
