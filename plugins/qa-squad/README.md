# QA Squad plugin

This is the installable Claude Code plugin directory.

Visible components:

- `agents/` — 21 generic QA agents
- `skills/` — 31 QA skills
- `hooks/` — deterministic coverage and secret-safety hooks
- `bin/qa-cli` — project-local QA coverage ledger CLI
- `bin/qa_artifact_report.py` — evidence, failure and goal evidence report generator (Artifact-ready HTML, A4 PDF)
- `bin/qa_scope.py` — user stories, scope resolution and report settings
- `bin/qa_session.py` — recorded sessions: import, validate, list, show, steps, mask-check, to-bug (with `qa_jsonschema.py` and `qa_redact.py`)
- `bin/qa_daemon.py` — local loopback daemon that receives sessions from the browser extension (`qa-cli daemon start|stop|status|token`)
- `bin/qa_mcp.py` — MCP stdio server `qa-sessions`: read-only, masked, paginated access to recorded sessions
- `bin/qa_codegen.py` — test generators for recorded sessions (`qa-cli session gen`)
- `.mcp.json` — Playwright MCP browser integration (`@playwright/mcp@0.0.85` with `--caps=devtools` for the video tools) and the `qa-sessions` MCP server
- `.claude-plugin/plugin.json` — plugin metadata

Test locally from the repository root:

```bash
claude --plugin-dir ./plugins/qa-squad
```

The CLI is intentionally not on `PATH`. Invoke it as:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/bin/qa-cli" status
```
