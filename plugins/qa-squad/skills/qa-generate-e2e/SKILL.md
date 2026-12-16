---
name: qa-generate-e2e
description: "Generates end-to-end regression tests for critical flows that are already understood, from a stable QA goal or from a recorded session, in Playwright, Gherkin, Cypress, Selenium or Robot Framework."
context: fork
agent: qa-e2e-generator
background: false
disable-model-invocation: true
---

Generate or update E2E tests for `$ARGUMENTS`, prioritizing critical regressions and
essential flows. Never change the product to mask a failure.

With `--goal <slug>`, graduate that goal from `/qa-squad:qa-test-goal`: use
`.qa/goals/<slug>.json` (trace, preconditions and oracle) as the specification of the test.

With `--session <id> --framework <playwright|gherkin|cypress|selenium|robot>`, generate the test
from a recorded session (see the recorded sessions paragraph of the agent). The default framework is
`playwright`. Import the session first with `qa-cli session import` when it is not under
`.qa/sessions/`.
