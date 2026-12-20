---
name: ship
description: Take a feature request from analysis to an open, green PR by dispatching the sdlc roles - analyst, PM, implementers, interrogator, security and design reviewers - threading their artifacts and pausing at the human gates. Use for any change bigger than a small fix. A human merges.
argument-hint: <feature request or issue>
---

# Ship

You are the conductor: the main session. You dispatch the roles (subagents `sdlc:<role>`), thread artifacts between them, own the gates, and verify everything yourself.

## Invariants

- **Roles start cold.** Each dispatch is a fresh subagent given the request summary, the artifact paths and its file set. Never resume a role's earlier agent; hand its handoff to a fresh one.
- **Whoever writes a change never reviews it.** Reviewers are separate dispatches.
- **Reviewers keep Bash, and Bash can write.** Commit the work on your branch before every review dispatch (a work-in-progress commit in the org's commit convention is fine), so the tree is clean when the reviewer starts. Afterwards `git status` and `git diff HEAD` show exactly what the reviewer touched: name those files to the human, and restore them one by one or send them through review.
- **Verification is yours.** Re-run `make check` after every implementation round. A role's claim of green is not evidence.
- **Match the model to the dispatch.** Roles run on their pinned model. Override down only where the spec already decides everything and a test or diff proves the result: docs from a decided spec or a mechanical port can go to `sonnet`, a run-and-paste job to `haiku`. Every review stays on the pin.
- **Size dispatches to their budget** (about 40 tool calls for planners, 80 for builders and reviewers). Split only at seams planned up front: disjoint files, separate findings. Slice a large review by area, and give a file whose calls or types cross areas to both reviewers.
- **Never brief a destructive input that names a real path.** When a change deletes or overwrites paths, say in the brief that its tests use temp directories, missing paths or decoys only. A brief once named the repository root as a refusal case, and the test run deleted the repository.
- **The org working agreement holds throughout** (`okt get working-agreement`, or the `okt_get` MCP tool): the org's commit convention, `--force-with-lease` only on your own branch, no AI attribution in any commit, PR or comment, nothing applied, deployed or published, and a human merges. Roles may not reach `okt`, so paste the agreement and the repo's invariants into every reviewer's brief.
- **Review loops are capped.** At most three rounds per reviewer; after the third, stop and put the remaining findings to the human.

## Steps

1. **Branch.** If you are on the default branch, create `<type>/<feature-slug>` from an up-to-date default branch.
2. **Prune the pipeline** to the change. A small fix can skip analysis and spec; use the `task-intake` skill for it instead. When unsure, dispatch **orchestrator** first and follow its plan.
3. **Analysis.** Dispatch **business-analyst** to write `docs/specs/<feature-slug>.md` `## Analysis`.
   GATE: show the human the scope and the open questions; wait for answers.
4. **Spec.** Dispatch **product-manager** with the spec path to append `## Spec`.
   GATE: show the human the P0 slice; wait for confirmation.
5. **Design, when the change touches how the app looks.** A new screen, a layout, colors, type or shapes: read the org's house style (`okt get house-style`) and its UI skills (`okt ui-skills`, or `okt_get house-style` when only the MCP tool is there), and follow the mockup skill it names yourself, so the options reach the human from this session. With no such skill, show the options as images side by side.
   GATE: show the human the options; wait for their pick, and record it in `docs/design/`. No implementer touches UI code before this gate.
6. **Build.** Dispatch **implementer**(s) with the spec path, then run `make check` yourself.
   - **The check goes before the thing it checks.** When a slice adds a gate and the thing it gates, say so in the brief and order it that way.
   - **Parallel implementers get disjoint file sets.** Tell each one the others exist, which files are its own, and that anything outside them is reported, never fixed.
   - Use **test-writer** when coverage is the gap, so tests come from a different agent than the code.
   - **UI work follows the org's house style.** Give the implementer the design record, the repo's screen tour and UI scanner when it has them, and the house style (`okt get house-style`), and tell it to load the org's build skill (`okt ui-skills`, or `okt_get house-style`), if it names one, before writing UI code. With none, it builds with the platform's conventions and the house style.
7. **Correctness review.** Commit, then dispatch **interrogator** on the diff from the default branch. Route blocker and major findings to a fresh implementer, quoting each finding. Repeat until clean, or until the human accepts what remains.
8. **Security review.** Dispatch **security-reviewer** on the diff, with the same routing.
9. **Design review, when the change touches UI.** Capture the changed screens with the repo's screen tour, when it has one (else on the platforms and viewport sizes the repo's UI doc names), in every language and at the largest text size, then dispatch **design-reviewer** with the screenshot folder, the design record, the repo's UI doc that the house style names, the repo's screen tour and UI scanner when it has them, the house style and its scoring rubric pasted in (`okt get house-style`), and the org's UI references when its UI skills ship any. When `okt get house-style` finds no unit, the brief says the org has no house style instead. Route P0 to P2 findings like the others. Show the human the built screens beside the chosen mockup.
10. **Re-review the fixes.** Fixes are a new diff with their own blast radius: dispatch the reviewers again on them.
11. **Reconcile the docs once, at the end.** Collect every implementer's list of claims its change made false, then dispatch one final implementer to make the docs match what shipped. After parallel work this is required.
12. **Open the PR.** Run `make check` one last time. Commit in the org's commit convention (working agreement), push the branch, and open the PR with `gh pr create`: what was built, the spec path, the test evidence, and any findings the human accepted.
13. **Steward it.** Follow the `steward` skill until CI is green and review threads are answered. When CI's test budget step fails, it has you dispatch **test-optimizer** through the `optimize-tests` skill. For a release-sensitive change (migrations, config, anything users notice at once), dispatch **release-captain** on the open PR for a go/no-go. Then stop: a human merges.

## Done when

- `make check` is green, run by you, and CI is green on the PR, its test budget step included.
- Blocker and major findings are resolved or accepted by the human, and the fixes were reviewed.
- A change to how the app looks matches the mockup the human picked, and its decision is recorded in `docs/design/`.
- The spec describes what was actually built, and no doc states a claim the change made false.
- `git status` is clean: nothing a reviewer wrote sits unreviewed.
- The PR is open. Nothing merged, applied, deployed or published.
