---
kind: reference
title: Org repo standard and the org guard
summary: What every repo of the org must have for agents and CI, and what the org guard refuses in every repo.
brief: Every repo needs AGENTS.md pointing to the working agreement, a manifest in the org's manifest directory, make check and a PR gate; `okt standard check` verifies it and `okt standard init` applies it. The org guard (installed by make install-local) refuses force-push, pushes to main, merges, --no-verify, secret reads and deploys in every org repo.
inherit: on-demand
when: [guard, guardrails, blocked by, org guard, standard, okt standard, pr gate, AGENTS.md, "path:AGENTS.md", "path:.claude/**"]
owners: ["@<owner>"]
review_by: <YYYY-MM-DD>
---
## The repo standard

`okt standard check` runs in every repo's `make check`; `okt standard init` applies what is missing. A repo has:

- `AGENTS.md`, with the org working agreement section (`okt get working-agreement`).
- The org's plugins enabled in `.claude/settings.json`.
- A manifest in the org's manifest directory (`okt manifest init`).
- `make check`, which runs the org checks, and a PR gate in CI.

## The org guard

On a machine that ran `make install-local`, the org guard runs before every tool call in the org's repos. It refuses force-push, pushes to the default branch, merges, `--no-verify`, reading secret and key files, and commands that deploy or apply. When it refuses a command you need, ask the human to run it.
