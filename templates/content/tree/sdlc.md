---
kind: guide
title: The org SDLC baseline
summary: How changes move from request to merged PR in every repo of the org - the sdlc plugin's roles and skills, and how a repo turns them on.
brief: Use /sdlc:ship for a feature, /sdlc:task-intake for a small fix, /sdlc:review before any PR you wrote, /sdlc:handoff when a session ends. `okt standard init` turns the plugin on in .claude/settings.json. A human merges.
inherit: on-demand
when: [ship, sdlc, feature, review, steward, task intake, handoff, roles, plugin]
owners: ["@<owner>"]
review_by: <YYYY-MM-DD>
---
The `sdlc` plugin carries the roles (analyst, implementer, reviewers) and the skills that move a change from request to merged PR:

- `/sdlc:ship`: a feature, from spec to a PR stewarded to green.
- `/sdlc:task-intake`: a small fix.
- `/sdlc:review`: an independent review before any PR you wrote.
- `/sdlc:steward`: watch a PR until it merges.
- `/sdlc:handoff`: write the state down when a session ends.

`okt standard init` enables the org's plugins in a repo's `.claude/settings.json`. The org's UI skills, when it has them, are in `okt ui-skills`.
