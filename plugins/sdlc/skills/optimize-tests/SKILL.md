---
name: optimize-tests
description: Make a repo's fast test tier fit its time budget again without losing what the tests prove - record a baseline, dispatch the test-optimizer, verify its tests, coverage and timings yourself, review, and let CI's budget step judge. Use when CI's test budget step fails, when CI feedback is slow, for flaky tests, or as a periodic pass.
argument-hint: "[tier, files, or 'flaky']"
---

# Optimize tests

A slow fast tier slows every change: each fix waits on it before anyone knows whether it worked. This skill gets the tier back under its budget. You are the conductor: the **sdlc:test-optimizer** role does the work, and you verify it. The `steward` skill follows it on an open PR whose CI test budget step fails, with the same baseline and verification below.

## The budget

The repo's AGENTS.md names the command for the fast tier and its time budget on CI (for example: "`make check`'s tests finish within 3 minutes on CI"). The repo enforces it with a CI step that fails when the tier's measured time exceeds the budget. That step is the one judge of the budget: a laptop's wall clock is too noisy for a limit, so nothing predicts it locally. The optimizer's target is the budget. If the repo has no budget yet, propose one to the human from the current CI time and the target, and wait for their answer before you start.

Time only a tier that is self-contained on this machine. If it reaches a network service, a shared environment or a paid API, stop and tell the human.

## The baseline

Record it after committing your branch and before any dispatch: the list of test IDs and the tier each runs in, line and branch coverage per production file if the repo has a coverage tool, and your branch's local time. The optimizer's claims are checked against it, never against its own report.

## Steps

1. **Branch** from an up-to-date default branch: `test/<slug>`. On a PR whose budget step failed, stay on its branch.
2. **Measure:** the tier's CI time from the budget step's latest runs, the slowest files, and the baseline above.
3. **Dispatch test-optimizer** with the tier and its command, the target time, the baseline, the slowest test files as its file set, and the repo's invariants from AGENTS.md. One optimizer at a time: parallel runs on one machine distort each other's timings and collide on ports.
4. **Verify it yourself.** Run `make check`. Against the baseline: the same test IDs in the same tier, coverage not lower for any production file, and the tier faster by your own three runs. Any change outside the role's file set goes back to it, or to the human. A claim you can't reproduce is reported as unverified.
5. **Review.** Commit, then run the `review` skill; it asks the interrogator to check above all that no test proves less. Route findings to a fresh optimizer, at most three rounds.
6. **Open the PR**, or push to the one being stewarded, with this attempt as one commit in the org's commit convention (working agreement) whose subject carries the scope `(test-optimizer)`, which is how the steward counts attempts. Its message holds the budget step's result on CI, before and after times on CI and locally, the coverage comparison, and the optimizer's proposals (removals, merges, tier moves, production, config, CI and dependency changes) with their evidence, for the human to decide. Then use the `steward` skill until it is green. A human merges.
