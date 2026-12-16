# 0009. `qa-cli run` uses the project's Playwright and keeps its own record

Status: Accepted (recommended default, revisable)

## Context

Phase 3 needs to execute the tests generated from recorded sessions and keep the result. Options for
the runner: bundle a runner (new dependency), install Playwright on demand (writes to the machine and
the network), or use the Playwright Test that the target project already has. Options for the record:
write each result into the `.qa/` coverage ledger, or keep a self-contained execution folder.

## Decision

- `qa-cli run` calls `npx --no-install playwright test` in the project. When `npx` or Playwright Test
  is missing it exits with code 3 and a message; it never installs anything.
- The run uses its own generated configuration and command line (JSON reporter, `outputDir` inside the
  execution), so the project's configuration cannot change what is recorded.
- The result is `docs/qa/executions/<id>/`: `execution.json`, `manifest.json` (`qa-squad/manifest/1`),
  per-item `result.json`, the generated tests and the video and trace. The coverage ledger under `.qa/`
  is not modified.

## Consequences

- No new dependency in this repository and no global install (ADR 0004 stays true).
- The projects need `@playwright/test` and a browser; the CI template installs them in the job.
- Existing consumers (`qa_artifact_report.py`, requirement and final reports) read the manifest unchanged.
- A suite run does not raise or lower audit coverage. A later change can offer `--record` to copy
  results and findings into the ledger if audits need it.
- Video and trace are binary and unsanitized, like the evidence of `execution-finish`.
