---
kind: rule
title: Org working agreement for agents
summary: Work from a stated task and stay in scope. Tests are the contract. Never bypass hooks or CI, or commit secrets. No AI attribution. A human merges; CI applies and deploys.
brief: Restate the acceptance criteria before coding. Small, in-scope changes with tests. Gitmoji commits on a <type>/<slug> branch; push your own branch and open a PR, and a human merges. --force-with-lease only on your own branch. No --no-verify. No AI attribution. Applies, deploys and publishing happen in CI.
inherit: always
owners: ["@<owner>"]
review_by: <YYYY-MM-DD>
---
These hold in every repo of the org. The `AGENTS.md` that `okt standard` writes in each repo names them in short and points here. The org guard (`okt get agent-guardrails`) refuses the commands that break them on a machine that ran `make install-local`. A repo's own `AGENTS.md` adds to them and never loosens them.

**Working**

1. **Start from a stated task and stay in scope.** Restate its acceptance criteria before you write code, and ask when they are unclear. Note what you find outside the task; don't fix it in the same change.
2. **Tests are the contract.** Every change to code comes with tests that would fail without it. Never delete, skip or weaken a test to get CI green.
3. **Run `make check`** before you say a task is done, and report its result as it is.

**Git and GitHub**

4. **Gitmoji commits on a `<type>/<slug>` branch.** The org's commit convention: every commit subject, and every PR title (a squash merge makes it the commit), starts with a [gitmoji](https://gitmoji.dev): `:sparkles:` feature, `:bug:` fix, `:white_check_mark:` tests, `:memo:` docs, `:recycle:` refactor, `:wrench:` config. Branches are named `<type>/<slug>`, such as `feat/route-planner`.
5. **Agents commit and push their own branches and open PRs, and a human merges.** Never push to the default branch, and never merge a PR.
6. **`--force-with-lease` only on your own branch.** Rewrite history nowhere else, and never with a plain `--force`.
7. **No AI attribution in commits, PRs or comments.** No AI as author or co-author, and no "generated with" lines.

**Safety**

8. **Never bypass hooks or CI** (`--no-verify`, disabled hooks, a skipped check).
9. **Secrets stay secret.** Never commit, print or read secrets or key files.
10. **Applies, deploys and publishing happen in CI**, after a human merges, never from a session.
