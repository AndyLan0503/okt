# Typed actions

> **v2:** actions are published by the repo that owns them, in its manifest directory (`manifest_dir` in `okt.org.json`; `.acme/` in these examples), as `.acme/actions/<verb>/` (see [MANIFEST.md](MANIFEST.md)), with ids `@<repo>/<verb>`. Actions defined in `tree/<node>/actions/` still work, but a repo's own verbs belong in its `.acme/`.

An action is a `contract` made executable. A prose contract tells a consumer *how to ask*. An action is the ask itself: a typed input schema, plus templates that render those inputs into a PR against the provider repo. It is the knowledge tree's version of an ontology "action type". The provider defines the verb once, and every consumer invokes it the same way, with validated inputs.

```
infra/.acme/
├── repo.yaml                          provides: [contracts/status-pages.md, actions/register-status-page]
├── contracts/status-pages.md          the prose contract (when and why)
└── actions/register-status-page/      the typed action (what exactly)  → @infra/register-status-page
    ├── action.json                    schema, triggers, output (an edit to pages/status-pages.auto.tfvars)
    ├── entry.hcl.tmpl                 the registry entry
    └── pr-body.md.tmpl                the PR description, in that repo's template
```

**Output** is any mix of:
- `files`: new files from templates. Apply refuses to overwrite.
- `edits` of kind `hcl_map_entry`: add one entry to a top-level HCL map in an existing file, such as a registry. The entry template must start with `<key> = {`. Apply computes the edit against the base branch's copy and refuses an existing key, a non-literal map, or a missing file, all before anything changes.

## Lifecycle

```
okt action show  →  okt action plan  →  okt action apply (or the agent writes the files)  →  PR  →  human review  →  provider's pipeline
   inputs            validated,           files on a new branch in a checkout                    the provider's
   + requires        rendered JSON        of the target repo; no commit, no push                 CI and hooks apply
```

- **Plan is pure.** It validates every input against the schema, reports all errors at once, and renders the branch, title, body, and files. It writes nothing. This is the step to show a human when an input is permanent, such as a project ID.
- **Apply only writes files.** Before changing anything, it checks that the directory is the top of a checkout of the target repo, that the checkout is clean, that the branch doesn't exist yet, and that no file would be overwritten. Then it branches from the target's default branch (`origin/HEAD`, else `origin/main`, else `main`, or `--base`), never from whatever happens to be checked out. It writes the files and stops. If a write fails, it says exactly what was left behind and how to undo it. Worktrees are supported. Commit, push, and the PR go through the target repo's own rules, hooks, CI gate, and human review. An action can't do anything a well-behaved agent couldn't already do. It just does it the same correct way every time.
- **MCP.** `tools/okt-mcp` has one tool for every action, `okt_plan`. Called with only `action`, it returns that action's inputs and rules. Called with `inputs`, it validates them and returns the rendered PR. Action schemas are fetched only when an agent decides to use an action, so adding actions to the org adds nothing to any session's fixed cost. MCP has no apply: agents write the planned files with their own edit tools, so the target repo's path guards still see every write.

## Who sees which actions

Same rule as contracts: actions on the repo's own chain, plus actions of the nodes it lists in `related:`. A product repo sees the infra repo's actions because `products/` is related to `platform/infra`. `okt context` inlines an action's signature when its `when` triggers match the task, and lists it in the catalog otherwise.

## Safety invariants (enforced by `okt validate`)

- `target_repo` must be bound to the node that defines the action. Only the provider defines its own verbs.
- `inputs` is `type: object` with `additionalProperties: false`.
- **Every string input that reaches a file or the branch name has a `pattern` or `enum`.** Inputs flow into code such as HCL, and a constrained input can't inject. Free text, like `reason`, can only go to the PR title or body. As a second layer, the `hcl` filter escapes `${` and `%{`, so even a too-loose pattern can't produce an HCL interpolation.
- Inputs are scalars or arrays of scalars: no nested arrays or objects, and only the types `string`, `integer`, `boolean`, `array`.
- Two output files can't render to the same path, and no two actions can map to the same MCP tool name.
- Rendered file paths must be relative, without `..`, and match `allowed_paths`.
- The `example` must plan cleanly, so CI catches a broken template or schema on every PR.
- `status: draft` actions list what they `require`, and `apply` refuses them without `--allow-draft`.

## Template language

Templates are files inside the action's own directory: no absolute paths, no `..`, no symlinks. Output paths can never be inside `.git/`, and apply refuses any path that the base commit has as a symlink or submodule.

`{{ input }}` or `{{ input | filter }}`. Filters:
- `raw` (default): the string as is.
- `hcl`: a JSON literal (a string or a list of strings is valid HCL), with `${` and `%{` escaped.
- `snake`: an identifier-safe form.
- `bullets`: a markdown list of an array.
- `fenced`: free text inside a `~~~text` fence, so it can't add headings, ticked checklists, or links to a PR body. Validation warns when free text reaches the body without it.

Using an undeclared input or an unknown filter is an error.

## Adding an action

Copy `templates/action/` to `tree/<provider node>/actions/<verb>/` and fill it in. Write the schema first: patterns from the provider's own validation (for example, the provider's Terraform `variable` validation blocks), descriptions that warn about anything permanent, and defaults for baselines. Then run `make check`, and preview the result with `okt action plan` and `okt context --repo <a consumer> --task "<realistic ask>"`. Start as `draft` until the target repo has what the templates assume, and set `active` in the same PR that confirms the generated files pass the target repo's `make check` and plan.

## Not yet

- **Edits beyond one map entry.** Besides new files, an action can add one entry to a top-level HCL map (`hcl_map_entry`, above). Appending to a list, or editing any other shape, needs a structured editor of its own.
- **Facts-backed enums.** For example, `folder` should become an enum generated from the provider's real folders. That is roadmap step 1, generating facts from systems of record.
