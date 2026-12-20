---
kind: runbook
title: Set up a new repo
summary: Steps an agent follows to set up a new or empty repo of the org, ending when okt standard check passes.
brief: Ask the human what the repo is for, its stack and owners. Branch chore/bootstrap. Run `okt standard bootstrap`, or with no bootstrap tool in the org config add AGENTS.md, CLAUDE.md, a Makefile with `check` and .github/workflows/pr-gate.yml by hand, then `okt standard init`. Pass make check and okt standard check, and open the PR.
inherit: on-demand
when: [new repo, empty repo, set up the repo, setup, bootstrap, scaffold, no AGENTS.md, okt standard]
owners: ["@<owner>"]
review_by: <YYYY-MM-DD>
---
Follow these steps in order. The goal is a repo that passes `okt standard check`.

1. Ask the human what the repo is for, its stack, and its owners.
2. Create the branch `chore/bootstrap`.
3. Set the repo up, one of two ways:
   - **The org config names a bootstrap tool:** run `okt standard bootstrap --summary "<one line>" --owner <@handle>`, with `--stack <stack>` when the tool takes one. It runs the tool, then `okt standard init`. Go to step 5.
   - **It names none:** add these by hand:
     - `AGENTS.md`: what the repo is, its commands, and where things live.
     - `CLAUDE.md`, holding the line `@AGENTS.md`.
     - `Makefile`, with a `check` target that runs the repo's tests.
     - `.github/workflows/pr-gate.yml`, the PR gate: a workflow that runs `make check` on every pull request.
4. Run `okt standard init --summary "<one line>" --owner <@handle>`. It adds the org working agreement to `AGENTS.md`, turns on the org's plugins, writes the PR-title check (`.github/workflows/pr-title.yml`: titles start with a gitmoji), adds `org-check` to `make check`, ignores `.agents/handoff/`, and writes the repo's manifest.
5. Fill each TODO note the setup left with what the human told you.
6. Run `make check` and `okt standard check` until both pass. `okt standard check` names what is missing and how to add it.
7. Commit, push the branch, and open the PR. A human merges.
