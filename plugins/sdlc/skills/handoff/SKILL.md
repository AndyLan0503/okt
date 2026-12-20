---
name: handoff
description: Write a handoff file so a fresh session can continue the work - goal, exact key facts, decisions, current state with honest verification status, risks, next steps. Use when a session is long, ending, or a role hits its budget.
argument-hint: "[topic]"
---

# Handoff

Write `.agents/handoff/<YYYY-MM-DD>-<topic-slug>.md`. It is working state and must never be committed: if `git check-ignore -q .agents/handoff/x.md` fails, add `.agents/handoff/` to the repo's `.gitignore` first and say so. Use exactly these sections:

1. **Goal**: what we are trying to achieve, and the acceptance criteria.
2. **Key facts**: exact values that must not be paraphrased: numbers, IDs, paths, commands, error messages, dates.
3. **Decisions**: what was decided and why, including rejected alternatives.
4. **Current state**: branch, files changed, what works, and what is verified and how (`make check` result). "Not run" is a valid entry; a false green is not.
5. **Open questions and risks.**
6. **Next steps**: concrete, ordered, small.

Keep it under about 60 lines; link to files instead of pasting them.

Then sweep for durable facts: anything learned this session that belongs in the repo's AGENTS.md, an ADR in `docs/adr/`, or the org knowledge tree goes there now, or is listed under next steps if it needs discussion. Nothing durable lives only in the handoff.

Finally, tell the human how to continue: start a new session and say "Read .agents/handoff/<file> and continue from Next steps", naming any files that changed since.
