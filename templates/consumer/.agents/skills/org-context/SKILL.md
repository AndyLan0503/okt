---
name: org-context
description: "Pull org-level context from the {{title}} knowledge tree. Use before work that crosses this repo's boundary (cloud projects or access, another product's API, shared conventions), when you meet an org term you don't know, or when you learn something sibling repos should know."
argument-hint: "[task or question]"
---

# Org context

Your session started with a short index: which node this repo is, the org rules that always apply (one line each), and how to ask. Everything else is fetched when you need it, so that it costs nothing when you don't.

`okt` is the MCP tools `okt_ask`, `okt_get` and `okt_plan`, or the CLI at `$OKT_HOME/engine/tools/okt` (`$OKT_HOME/tools/okt` where the checkout is the engine itself).

## When to ask

- **Before work that crosses this repo's boundary** (another repo's API or process, cloud projects or access, org conventions): `okt ask <the task in a sentence>`. You get the best match as a short answer with its source.
- **You need the detail behind an answer or a rule:** `okt get <id>`.
- **"Who does X?"** `okt who-provides <words>`. **"What do we depend on?"** `okt deps --transitive`. **Everything available here:** `okt catalog`.
- **Before changing anything other repos use:** `okt impact <id>`, and name the affected repos in your PR.
- **Answers carry a source** (`repo@sha, synced N days ago`). For anything that may have changed since then, confirm it in the provider repo itself.
- **When sources disagree:** this repo's `AGENTS.md` wins on repo-local detail, a deeper tree node wins over a shallower one, and a `rule` wins over a `guide`. If the conflict looks like a mistake, say so in your PR.

Some rules reach you on their own: the first time you edit a file a rule is tied to (for example anything under `{{manifest_dir}}/`), a short note with that rule appears.

## Asking another repo for something: actions

Some contracts are **typed actions**. Their inputs have a schema, and they render into a PR against the provider repo. For example, a request for a cloud project or for access, made to the repo that provides it. If the context catalog lists an `[action]`, or `okt action list` shows one for your need, use it rather than writing the change by hand:

1. `okt action show <id>`: read the inputs, and any `Requires:` that is still missing (a *draft* action can't be applied yet).
2. `okt action plan <id> --set key=value ...` (or the `okt_plan` MCP tool with `inputs`): every input is checked at once, and the output is the exact PR (branch, title, body, files). Show it to the user when the decision is theirs, for example a permanent project ID.
3. In a checkout of the target repo: `okt action apply <id> --checkout <dir> --set ...` writes the files on a new branch. Or write the planned files with your own tools. Then follow **that repo's** `AGENTS.md`: run its checks, commit, push, and open the PR. A human merges. Never apply infrastructure changes yourself.

## When to push knowledge back

Propose a change to `{{repo}}` (a PR, or a note to the user if you can't open one) when:
- you learned a fact a sibling repo would need, such as how another service's API behaves or a cross-repo gotcha;
- you corrected a mistake that the tree's context led you into, or that agents keep repeating;
- a tree unit is wrong or past its `review_by`.

Follow the tree's rule on where knowledge goes (`okt ask where does this knowledge belong`). Never copy tree content into this repo's files. Point to the unit id instead.
