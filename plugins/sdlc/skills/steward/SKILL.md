---
name: steward
description: Get an open PR to green - resolve conflicts by merging the base branch, find the root cause of red CI, and answer review comments - pushing only validated changes. Never merges.
argument-hint: "[PR number, default: the current branch's PR]"
---

# Steward: getting a PR to green

Work the PR in this order. After every push, re-check all of it: CI on the latest commit (`gh pr checks`), open threads, mergeability.

1. **Merge conflict.** Merge the base branch into the PR branch. Never rebase or force-push a branch someone else may have pulled; on your own branch, `--force-with-lease` is the only force allowed. Regenerate lock files with their tool, never by hand.
2. **CI red.** Read the failing log (`gh run view --log-failed`) and reproduce it locally. Find the root cause; "flaky" is a symptom. Fix the code and leave every test as strong as it was: no skipping, deleting or loosening one to get green. If the same check is red on the base branch too, say so on the PR instead of widening the change.
   - **The test budget step** fails when the fast tier ran longer on CI than the budget the repo's AGENTS.md states. Follow the `optimize-tests` skill on this branch: record the baseline, dispatch **sdlc:test-optimizer** with the test files this PR added or touched as its file set and the budget as its target, and verify it as that skill's step 4 says. CI's next run of the step is the verdict.
     Stop and ask the human instead, with the measurements (the tier's CI time on the base branch and on each of this PR's runs, and its slowest files), when the PR touched no tests, when the slowdown is outside the test files it added or touched, or after two optimizer attempts on this PR. Count them as the commits on the PR branch whose subject carries `(test-optimizer)`: `git log --format=%s origin/<base>..HEAD | grep -cF '(test-optimizer)'`.
3. **Review comments.** Small, local asks (a rename, a missing test): do them. Large asks (a redesign, an API change): reply with a proposal and wait. Reply on every thread, and resolve the ones you addressed.

Before every push:
- `make check`, green.
- A fix beyond a rename, a typo or a lock file goes through the `review` skill first: you wrote it, so a fresh context reviews it.

One validated push beats three speculative ones. Never push an empty commit to re-run CI. Never merge, and never touch override labels: when the PR is green and answered, stop and tell the human it is ready.
