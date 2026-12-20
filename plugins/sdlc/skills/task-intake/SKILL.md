---
name: task-intake
description: The light path for a small, well-understood change - acceptance criteria, blast radius, branch, test first, smallest change, verify, open the PR. Use instead of /sdlc:ship when analysis and spec would be ceremony.
argument-hint: <task or issue>
---

# Task intake

1. **Read the task fully**, including issue comments. Write the acceptance criteria in your own words. If there are none, propose them and ask before coding.
2. **Find the blast radius.** Locate the code involved and its tests, and note what the change could break. If it is more than a handful of files, touches a public interface, or is unclear, switch to `/sdlc:ship`.
3. **Branch** from an up-to-date default branch: `<type>/<short-slug>`.
4. **Test first** where practical: a failing test that captures the criteria, end to end if the repo can.
5. **Implement** the smallest change that passes. UI code follows the org's house style (`okt get house-style`) and the build skill `okt ui-skills` (or `okt_get house-style`) names (with none, the platform's conventions); if the change alters how the app looks, it isn't small: switch to `/sdlc:ship`, which shows the options and waits for the human's pick first. No drive-by refactors; list them in the PR as follow-ups.
6. **Verify**: `make check`, and report the result honestly.
7. **Review**: run the `review` skill, so a fresh context looks at the diff.
8. **Open the PR** with commits in the org's commit convention (working agreement). Link the issue, list what you verified, and name anything you are unsure about. Then use `steward` until it is green; it dispatches the test optimizer when CI's test budget step fails. A human merges.
