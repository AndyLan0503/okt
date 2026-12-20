---
name: review
description: Independent review of the current change outside /ship - dispatches the interrogator and security-reviewer in fresh contexts on the diff and relays their findings unchanged. Use before opening any PR you wrote.
argument-hint: "[base ref, default: the default branch]"
---

# Review

The context that wrote a change is the worst one to review it. This skill hands the diff to fresh reviewers.

1. Make the tree clean: if you are on the default branch, create a `<type>/<slug>` branch; commit any uncommitted work there, in the org's commit convention (working agreement). The diff under review is the merge base of `HEAD` with the base ref (default: the repo's default branch) to `HEAD`. Note the spec path if there is one.
2. Dispatch **sdlc:interrogator** and **sdlc:security-reviewer** in parallel, each with the diff range, the spec path and a two-line summary of what the change is for. Paste the org working agreement (`okt get working-agreement`) and the repo's invariants from AGENTS.md into the security reviewer's brief. Give them nothing else from this conversation, with one exception: if a **sdlc:test-optimizer** changed tests in the diff (the `steward` skill dispatches it when CI's test budget step fails), tell the interrogator to check above all that no test proves less than it did.
   If the diff changes UI, also dispatch **sdlc:design-reviewer** with screenshots of the changed screens (the repo's screen tour, when it has one), the repo's UI scanner command when it has one, the design record from `docs/design/` if there is one, the repo's UI doc that the house style names, and the org's house style and its scoring rubric pasted in (`okt get house-style`). When `okt get house-style` finds no unit, the brief says the org has no house style instead.
3. Run `git status` and `git diff HEAD`. The tree was clean, so anything shown is what a reviewer changed: name each file, then restore it with `git restore <file>`.
4. Relay the findings unchanged, by severity. Don't soften, merge or argue with them in the relay.
5. Fix blocker and major findings, or tell the human why not. Then review the fixes the same way, at most three rounds; after that the human decides what remains.
