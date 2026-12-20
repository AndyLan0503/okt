---
# kind: rule | guide | decision | contract | glossary | runbook | reference
# inherit: always = loaded in every descendant session (keep it short); on-demand = loaded when triggered
kind: guide
title: <Title>
summary: <One line. Agents decide whether to load the unit from this line alone.>
brief: <Up to 400 characters: the answer most agents need. Shown first; the body only on request.>
inherit: on-demand
when: [<keyword>, "path:<glob>"]
owners: ["@<github-handle>"]
review_by: <YYYY-MM-DD>
---
<Body. Write instructions an agent can act on: exact names, commands, paths. Link to sources of truth instead of copying them.>
