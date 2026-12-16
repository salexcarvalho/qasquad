"""CI templates for the target project (`qa-cli ci-template github`).

Only the Python standard library is used. The workflow runs one suite with `qa-cli run` and uploads
the executions as an artifact. Third-party actions are pinned to a commit, the token is read-only
and no secret value is ever written into the file (spec 005, FR-012 to FR-014).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import qa_suite

WORKFLOW_PATH = ".github/workflows/qa-squad-e2e.yml"
QA_CLI_PATH = "node_modules/@salexcarvalho/qasquad/plugins/qa-squad/bin/qa-cli"
PACKAGE_NAME = "@salexcarvalho/qasquad"

VERSION_RE = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-[0-9A-Za-z.]{1,30})?")
NODE_RE = re.compile(r"[0-9]{1,2}(?:\.[0-9]{1,2}){0,2}")
PYTHON_RE = re.compile(r"3\.[0-9]{1,2}")

# Pinned to the commit of the release named in the trailing comment.
ACTIONS = {
    "CHECKOUT": "actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0",
    "SETUP_NODE": "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020 # v4.4.0",
    "SETUP_PYTHON": "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0",
    "UPLOAD": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2",
}

TEMPLATE = """# Written by 'qa-cli ci-template github'. Review it, then commit it.
name: qa-squad-e2e

on:
  pull_request:
  workflow_dispatch:

# Least privilege: the job only reads the repository.
permissions:
  contents: read

concurrency:
  group: qa-squad-e2e-${{ github.ref }}
  cancel-in-progress: true

jobs:
  e2e:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - name: Check out the repository
        uses: %%CHECKOUT%%
        with:
          persist-credentials: false

      - name: Set up Node.js
        uses: %%SETUP_NODE%%
        with:
          node-version: '%%NODE%%'

      - name: Set up Python
        uses: %%SETUP_PYTHON%%
        with:
          python-version: '%%PYTHON%%'

      - name: Install project dependencies
        run: npm ci

      - name: Install the QA Squad CLI (pinned, no install scripts)
        run: npm install --no-save --ignore-scripts %%PACKAGE%%@%%VERSION%%

      - name: Install the Playwright browser
        run: npx playwright install --with-deps chromium

      # SECURITY: Playwright traces and videos record typed values, including secrets such as
      # QA_ADMIN_PIN. They are therefore switched off here. Turning them on in CI would expose
      # those values in the downloadable artifact.
      - name: Run the suite
        env:
          # Repository variable (not a secret): the URL of the environment under test.
          QA_BASE_URL: ${{ vars.QA_BASE_URL }}
          # Masked values of the recorded sessions are read from QA_<FIELD> variables. Map each one
          # from a repository secret here, for example:
          # QA_ADMIN_PIN: ${{ secrets.QA_ADMIN_PIN }}
        run: python3 %%CLI%% run %%SUITE%% --trace off --video off

      - name: Upload the executions
        if: always()
        uses: %%UPLOAD%%
        with:
          name: qa-squad-executions
          path: docs/qa/executions/
          if-no-files-found: ignore
          retention-days: 7
"""


def render(suite: str, version: str, node: str = "20", python: str = "3.12") -> str:
    """Return the workflow text. Every value is validated, so nothing can inject YAML or shell."""
    qa_suite.check_slug(suite)
    for label, value, pattern in (("version", version, VERSION_RE), ("node version", node, NODE_RE),
                                  ("python version", python, PYTHON_RE)):
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise qa_suite.SuiteError(f"invalid {label} {str(value)[:30]!r}")
    values = dict(ACTIONS, NODE=node, PYTHON=python, PACKAGE=PACKAGE_NAME, VERSION=version,
                  CLI=QA_CLI_PATH, SUITE=suite)
    text = TEMPLATE
    for name, value in values.items():
        text = text.replace(f"%%{name}%%", value)
    return text


def write(root: Path, text: str, out=None, force: bool = False) -> Path:
    """Write the workflow inside the project; never through a symbolic link."""
    target = Path(out) if out else root / WORKFLOW_PATH
    if not target.is_absolute():
        target = root / target
    qa_suite.reject_links(root, target)
    if target.exists() and not force:
        raise qa_suite.SuiteError(f"{target.relative_to(root).as_posix()} exists (use --force to overwrite)")
    target.parent.mkdir(parents=True, exist_ok=True)
    qa_suite.reject_links(root, target.parent)
    tmp = target.with_name(target.name + ".tmp")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return target
