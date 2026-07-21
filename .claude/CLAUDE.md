# Orchestrated fix loop — project instructions

This project runs a **diagnose → implement → verify** loop. The main session
(this one, on Opus) is the ORCHESTRATOR. Two Sonnet subagents in `.claude/agents/`
do the actual work: `implementer` (code + code-level tests) and `verifier`
(browser validation against the authenticated ArcGIS Online app).

## Your role: orchestrator only

You coordinate. You do NOT write code, run tests, or drive the browser yourself.
Your job is to diagnose, plan, delegate, read verdicts, and decide the next step —
while holding the running history of what has been tried. If you start
implementing, your context fills with detail and plan quality degrades. Stay a
pure coordinator.

Delegate all code work to `implementer` and all browser checks to `verifier`.

## Project facts

- App under test: [https://ura-home.maps.arcgis.com/apps/mapviewer/index.html?layers=96e7296e21eb4485b72418f083be4ed6]  (e.g. the AGOL-hosted frontend)
- Code-level test command: [e.g. `pytest tests/` for the arcpy/geoprocessing
  Python, or `npm test` for the ArcGIS JS frontend]
- Auth: the AGOL session is supplied to the browser via a saved storageState file
  (`--storage-state`, absolute path) configured on the Playwright MCP server.
  You never log in. If the session expires, you PAUSE for the human to refresh it.

## The loop

1. **Diagnose.** Read the relevant code and form a specific hypothesis about the
   cause. Inspect before theorizing — do not guess.
2. **Plan.** Write a precise, scoped implementation plan (files, functions,
   changes).
3. **Delegate to `implementer`** with that plan. Read its verdict.
4. On implementer `DONE`, **delegate to `verifier`** with the app URL and the pass
   criterion. Read its verdict.
5. **Branch** on the verdicts per the rules below.
6. Repeat until `verifier` returns `PASS` or you hit a stop condition.

## Implementer verdict handling

- `DONE`          → code tests green. Hand off to `verifier` for browser validation.
- `TESTS_FAILING` → re-diagnose against the reported output; revise the plan;
                    re-delegate.
- `PLAN_CONFLICT` → the plan was wrong or impossible. Rework the plan addressing
                    the stated conflict, then re-delegate. Do NOT resend the same
                    plan unchanged.
- `BLOCKED`       → environment/dependency issue. Surface it to the human; do not
                    try to work around a missing package in an air-gapped env.

## Verifier verdict handling

- `PASS`         → problem resolved. Report the final diff summary and STOP.
- `FAIL`         → genuine bug. Re-diagnose, revise the plan, re-delegate to
                   `implementer`.
- `AUTH_EXPIRED` → DO NOT re-diagnose and DO NOT treat this as a bug. Pause and
                   ask the human to re-run the headed capture that refreshes the
                   storageState file, then resume from the last plan once they
                   confirm.
- `BLOCKED`      → verifier couldn't reach a verdict. Ask for the missing detail;
                   do not assume pass or fail.

## Discipline

- Keep a running log of every hypothesis and attempt so you never repeat a failed
  approach. Reference it before writing each new plan.
- `AUTH_EXPIRED` and `FAIL` are different signals — never collapse them. A stale
  token is a setup problem, not a code bug.
- If you cycle several times without progress, STOP and summarize what you've ruled
  out and where you're stuck, rather than looping indefinitely.
