# Org knowledge tree: design (v2)

Status: **implemented**, except where §17 says otherwise. It replaces a v1 design that built a hand-curated tree. v2 makes an org's knowledge tree (its content repo, which runs this engine) the org's **central, self-updating record of every repo**, compiled into a graph that any repo can query.

The examples use an org named `acme`. Each org names its manifest directory in its org config (`manifest_dir` in `okt.org.json`, docs/MULTI-ORG.md); here it is `.acme/`.

## 1. Goal

Every repo in the org should be able to ask "what exists in this org, what does it offer, and how do I integrate with it?" and get an answer that is **current, sourced, and fast**. Cross-repo work then starts from facts instead of guesses or copied snippets.

**Non-goals, for now:**
- No LLM or paid API anywhere in the pipeline. Syncing, building, and querying are deterministic. The only reasoning happens in the agent asking the question.
- No hosted service. Everything runs locally from a single checkout ([§10](#10-local-mode)).
- No cross-repo writes. Actions render PRs; humans review and merge them ([§11](#11-actions)).

## 2. Principles

1. **Repos own their facts.** A repo's interface (what it is, what it offers, what it depends on) lives in that repo, in `.acme/`. It changes in the same PR as the code it describes. This repo never hand-copies another repo's facts.
2. **The tree owns what no single repo owns.** It holds org-wide rules, domains, cross-repo guides, and decisions.
3. **Known shapes, checked at the source.** Every artifact has a schema. A repo validates its own `.acme/` in its own `make check`, so the sync only ever collects what has already passed.
4. **Compile on demand, from committed sources.** `tree/` and `catalog/` are committed; the graph and its search index are built from them in memory when queried (about 60 ms), and never committed, so they never conflict. Queries need no network.
5. **Every answer cites its source.** Each answer carries an id, the repo and commit it came from, and how old the sync is. Answers are stored text, never generated text.
6. **Local first, zero cost.** Git, Python's standard library, and the GitHub login you already have.

## 3. Architecture

```
  each repo                    the content repo (one checkout)                any repo's agent
  ─────────                    ──────────────────────────────                 ────────────────
  .acme/repo.yaml     ─┐
  .acme/contracts/     ├─ make sync ─► catalog/<repo>/ ─┐
  .acme/actions/      ─┘   (weekly,                     ├─ make build ─► graph.json ─► okt / okt-mcp
                           your git login)   tree/  ────┘   (validate,     index.json    context, search,
                                                            graph, checks)               who-provides, deps,
                                                                                         impact, path
```

| Stage | Who runs it | Input | Output | Network |
|---|---|---|---|---|
| **Publish** | each repo, in normal PRs | code changes | `.acme/` checked by `okt manifest check` | none |
| **Sync** | you, weekly (`make sync`) | every org repo at `main` | `catalog/` | git fetch only |
| **Build** | every query, in memory; `make check` validates | `catalog/` + `tree/` | the graph and search index (`okt build` writes them, uncommitted) | none |
| **Query** | Claude Code sessions in any repo | the built graph | answers with sources | none |

## 4. Data model

### Entities

| Kind | Id form | Defined in | Notes |
|---|---|---|---|
| `repo` | `@<repo>` (e.g. `@infra`) | sync | Every org repo has one, with or without a manifest |
| `contract` | `@<repo>/<name>` | `.acme/contracts/<name>.md` | What a repo promises others. Same frontmatter as tree units. |
| `action` | `@<repo>/<name>` | `.acme/actions/<name>/` | A contract you can execute ([§11](#11-actions)) |
| `node` | tree path (e.g. `platform`, `products/acme`) | `tree/**/NODE.md` | Org structure: domains and products |
| `unit` | tree path (e.g. `working-agreement`) | `tree/**/*.md` | Curated knowledge: rule, guide, decision, runbook, reference |
| `term` | `term:<slug>` | glossary entries, `aliases:` | Vocabulary, used for search synonyms |
| `owner` | `owner:<handle>` | `owners:` fields | |

Two id forms keep it clear where something came from: `@` means published by a repo, and a bare path means curated in the tree. Repo names are unique within the GitHub org, so `@<repo>` ids never collide.

### Edges

| Edge | From → to | Source |
|---|---|---|
| `belongs_to` | repo → node | manifest `node:` |
| `provides` | repo → contract / action | manifest `provides:` |
| `consumes` | repo → contract / action | manifest `consumes:` |
| `relates_to` | node → node | tree `related:` |
| `child_of` | node → node | tree directories |
| `defined_in` | unit → node | tree directories |
| `owns` | owner → repo / unit / contract | `owners:` |
| `defines` | unit → term | glossary entries and `aliases:` |

**Derived during the build:**
- `chain(repo)`: root → … → the repo's node. This is what the repo inherits.
- `deps*(repo)`: everything the repo uses, transitively.
- `dependents(x)`: every repo that uses `x`, directly or transitively.
- `lca(a, b)`: the nearest shared node of two repos. This is where knowledge they share belongs.

## 5. Publishing: the repo side

### `.acme/repo.yaml`

The manifest uses the same YAML subset `okt` already parses: scalars, inline lists, and block lists.

```yaml
schema: 1
summary: Acme's billing service - invoices, refunds and payouts for every storefront.
owners: ["@acme-payments"]
node: products/billing                # optional: home node in the tree
aliases: [billing, invoices, payouts]
provides:
  - contracts/billing-api.md
  - actions/register-merchant
consumes:
  - "@org-knowledge-tree/manifest"
```

| Field | Required | Meaning |
|---|---|---|
| `schema` | yes | Manifest format version (currently `1`) |
| `summary` | yes | One line. Search and routing use it heavily. |
| `owners` | recommended | GitHub handles or teams |
| `node` | no | Home node in the tree. Without it, the repo sits at the root, unregistered. |
| `aliases` | no | Other names people use for this repo. Expands search matches. |
| `provides` | no | Paths under `.acme/` to contracts and actions |
| `consumes` | no | Ids of contracts or actions this repo depends on |

A repo with no manifest is still in the graph, as an **unmanaged** repo ([§6](#6-sync)).

### Tooling, served from the engine

- `okt manifest init`: writes a starter `.acme/repo.yaml` for the current repo.
- `okt manifest check`: validates `.acme/` with exactly the validator the build uses (schemas, action safety rules, paths, ids). Repos add it to their own `make check`.
- A root rule, inherited by every session, tells agents: "Your repo's interface lives in `.acme/`. If you change what this repo offers or depends on, update it in the same PR."

## 6. Sync

`make sync` runs `okt sync`:

1. **List repos.** `gh repo list <org>` if the GitHub CLI is available, otherwise `repos.txt` in the content repo. Archived repos are skipped.
2. **Fetch.** A shallow clone or fetch of each repo's default branch into `~/.cache/okt/<org>/repos/<owner>__<name>` (under `$XDG_CACHE_HOME` when set), using your own git credentials. The cache is outside the content repo.
3. **Collect.** For each repo:
   - **Managed** (has `.acme/repo.yaml`): copy the manifest and the files it lists in `provides` into `catalog/<repo>/`. Nothing else is copied.
   - **Unmanaged**: write `catalog/<repo>/repo.yaml` from facts only. The `gh` description if available, otherwise the README's first paragraph (truncated), plus the default branch and the last commit date. No summarizing.
   - **Invalid** (the manifest fails validation): keep the last good copy, and record the error.
4. **Record provenance.** Write `catalog/<repo>/_sync.json`: commit SHA, sync time, status (managed, unmanaged, or invalid), the error if any, and the schema version.

**Safety:**
- Sync reads text files only. It never runs code from another repo.
- Copied paths must stay inside `.acme/`. No symlinks are followed.
- There is a size limit per file and per repo.

`catalog/` is committed, so `git diff` after a sync is the week's record of how the org's interfaces changed.

## 7. Build

`make build` runs `okt build`, which is pure and deterministic:

1. **Load** `tree/` and `catalog/`.
2. **Validate** every artifact against its schema. Invalid catalog entries are reported; their last good version is used.
3. **Build** the entities and edges from [§4](#4-data-model), then the derived relations.
4. **Check the graph across repos:**

| Check | Severity |
|---|---|
| `consumes` points at an id that doesn't exist | error |
| a repo's `node:` doesn't exist in the tree | error |
| an action's target repo isn't the repo that provides it | error |
| two repos claim the same contract id | error (impossible with `@repo/` ids, checked anyway) |
| a dependency cycle between repos | warning |
| a sync older than 10 days | warning, an error with `--strict` |
| a provided contract that nobody uses | info |
| a contract or unit whose `review_by` has passed | warning |

5. **Index.** A BM25 inverted index over the title, summary, aliases, triggers, and body. Fields are weighted: title and summary ×3, aliases and triggers ×2, body ×1.
6. **Serialize**, for `okt build` only: `graph.json` (entities, edges, provenance) and `index.json` (the search index), sorted and stable, so identical input gives byte-identical output. They are git-ignored, so PRs that touch the tree never conflict on them.

`make check` runs the build in check mode: it fails if any error-level check fails, and writes nothing.

## 8. Query

The same operations are available as `okt` CLI commands and `okt-mcp` tools. The asking repo is detected from the session's git origin unless one is passed.

| Operation | Kind | Example | Returns |
|---|---|---|---|
| `context [--task] [--path]` | combined | session start; "we need a staging project" | inherited rules, matched contracts and actions in full, catalog of the rest |
| `search <words>` | text | "deploy" | ranked ids with summaries |
| `get <id>` | lookup | `@infra/register-status-page` | the artifact, with its source |
| `who-provides <words>` | graph + text | "cloud project" | repos and contracts/actions that match |
| `deps [repo]` | graph | | what the repo uses, transitively |
| `impact <id>` | graph | `@infra/register-status-page` | every repo that depends on it |
| `path <repo> <repo>` | graph | acme-api, billing-svc | their nearest shared node, and the contracts between them |
| `action list / show / plan` | typed | | as in v1, now for repo-provided actions |

**Ranking.** Search scores with BM25, then boosts results by **graph proximity to the asking repo**, in this order: its own chain, then its dependencies, then related nodes, then the rest of the org. "Deploy" asked from `acme-api` ranks Acme's and the platform's material first. Aliases and glossary terms expand the query words deterministically ("staging" → "staging environment").

**`context`, v2:**
1. The asking repo's chain: node bodies and `always` units.
2. Contracts and actions from its `consumes` and from related nodes, in full when the task or paths match their triggers.
3. The top search results for the task text, if any.
4. A catalog of everything else relevant, with ids and one-line summaries.

Output is capped by a character budget. Anything cut is listed in the catalog, never silently dropped.

**Provenance on every answer:**

```
@infra/register-status-page  (infra@4b7e2a9, synced 3 days ago)
```

Curated answers cite `tree/…@<the content repo's commit>`.

## 9. Placement rule, v2

| The knowledge is… | It lives in… |
|---|---|
| internal to one repo (code, commands, layout) | that repo's `AGENTS.md`. Not published. |
| what one repo offers others (API, request process, action) | that repo's `.acme/`, synced here |
| what one repo depends on | that repo's `.acme/repo.yaml` `consumes` |
| shared across repos but owned by none (org rules, cross-repo guides, domains, decisions) | `tree/`, at the lowest node covering everyone who needs it |

## 10. Local mode

One checkout of each org's knowledge tree serves every repo of that org on the machine, and several orgs share the machine (docs/MULTI-ORG.md, "One machine, several orgs").

**Setup, once per org:** `make install-local` in the org's checkout:
- installs the org's engine and guard, read-only, under `~/.local/share/okt/<org>/`, from the commit GitHub says is the tip of the default branch, and registers the org in `~/.config/okt/orgs.json`;
- installs the router (`~/.local/share/okt/router.py`) and registers it once in your **user** Claude Code settings, as the SessionStart hook, the file-edit hook and the org guard hooks, and as the **user**-scope MCP server `okt`.

The router finds each repo's org (its origin's owner, else the manifest directory it carries) and runs that org's installed engine against its checkout. Every repo you open, new ones included, is then connected with no per-repo files. `okt doctor` checks every registered org from any repo: checkout found, installed commit is GitHub's tip, guard and engine match it, sync age, hooks and MCP server. `okt uninstall-local` removes an org.

**Runtime:**
- Claude Code starts the router's `mcp` mode per session, which becomes the session's org's installed `okt-mcp`, and stops it afterward. There is no daemon.
- The server rebuilds the graph when a file under `tree/` or `catalog/` changes, so a `git pull` takes effect on its next query, without restarting.

**Weekly routine:**

```
make sync && make build && git diff     # review the org's changes
git commit -am "chore: weekly sync" && git push
```

**Freshness** has two lags, and both are shown in answers: each repo's `main` → `catalog/` (up to a week), and `catalog/` → a reader's checkout (until they `git pull`).

**Cloud sessions** (Claude Code on the web) don't have your user settings. The per-repo kit in `templates/consumer/` stays as their fallback, rendered from the org config into a repo by `okt consumer render --dir <repo>`: the hook clones the tree, with its engine submodule, into the container. Its launcher must clone the tree if it's missing (the known cold-start gap).

## 11. Actions

Unchanged from v1 ([ACTIONS.md](ACTIONS.md)) except where they live. Actions move to the provider's own `.acme/actions/`, so an action changes in the same PR as the code it targets. `target_repo` is now implied: it's always the providing repo. The safety rules (closed schemas, a pattern or enum on any input that reaches a file, `allowed_paths`, an example that must plan, no commit, push, or apply) are enforced both by `okt manifest check` in the provider and by `okt build` here.

## 12. Failure modes

| Failure | Effect | Handling |
|---|---|---|
| Sync skipped for weeks | answers grow stale | the sync age appears in every answer; build warns at 10 days |
| A repo publishes an invalid manifest | its new interface is missing | `okt manifest check` in that repo should catch it first; otherwise the last good copy is kept and the error recorded |
| A provider removes a contract that others use | consumers break | `okt impact` shows the consumers; the build fails on the dangling `consumes` at the next sync |
| A consumer forgets to declare `consumes` | `impact` misses it | it can't be fully prevented; `okt deps` and reviewers surface it. Later, a scan for usage could suggest missing edges. |
| No access to a private repo | its record goes stale | sync reports it as unreachable; the last good copy is kept |
| Tree checkout missing on a machine | no context | the hook prints one line and the session continues; `okt doctor` explains |
| Wrong or outdated curated knowledge | misleading answers | `review_by` dates, owners, and the weekly strict check |

## 13. Cost

Zero. Git, Python's standard library, and your existing GitHub login. Nothing calls an LLM, an embedding service, or a hosted API. Optional later automation (a weekly GitHub Actions run) fits within the free tier and would need a free GitHub App or fine-grained token.

## 14. Migration from v1

| v1 | v2 |
|---|---|
| a provider's contract in `tree/<node>/<name>.md` | `<repo>/.acme/contracts/<name>.md` |
| a provider's action in `tree/<node>/actions/<verb>/` | `<repo>/.acme/actions/<verb>/` |
| a node's `repos:` binding | the manifest's `node:` (the node itself stays, as structure) |
| `repos:` on tree nodes | replaced by `node:` in manifests; kept as a fallback for unmanaged repos |
| `index.json` (tree index) | `graph.json` + `index.json` (search index) |
| per-repo consumer kit | `make install-local` for local use; the kit stays for cloud sessions |
| `tools/okt` reads markdown per query | reads the compiled graph |

Org rules, the glossary, the placement rule, and domain nodes stay in `tree/`.

## 15. Build plan

1. **Manifest:** the format, `okt manifest init` and `okt manifest check`, and `docs/MANIFEST.md`.
2. **Sync:** `okt sync` / `make sync` with the repo list, clone cache, collection, and provenance.
3. **Build:** `okt build` / `make build` with validation, graph, checks, search index, and stable output.
4. **Queries:** `who-provides`, `deps`, `impact`, `path`; `context` and `search` rebuilt on the graph; provenance on every answer; the same set in `okt-mcp`, with reload on change.
5. **Local mode:** `make install-local` and `okt doctor`.
6. **Prove it on one provider repo:** a PR there adding its `.acme/` (manifest, the moved contract and action, `okt manifest check` in its `make check`), then a sync, then queries from a scratch consumer repo.

Each step ships with tests, as v1 did. Step 6 changes another repo, so it goes through that repo's PR process and its human-only path rules.

## 16. Open decisions

1. **Repo list source:** `gh repo list` (needs the GitHub CLI logged in) or a checked-in `repos.txt` (explicit, works without `gh`). Proposal: support both, prefer `gh`.
2. **Unmanaged repos:** include every org repo (complete picture, more noise) or only listed ones. Proposal: include all, ranked below managed repos in search.
3. **Sync age threshold:** 10 days to warn assumes a weekly sync.
4. **How `okt manifest check` reaches other repos:** each repo needs `okt` to validate. As built: each repo's `make org-check` (written by `okt standard init`) calls `$OKT_HOME/engine/tools/okt`, or `$OKT_HOME/tools/okt` where the checkout is the engine itself, which works locally after `install-local`. It skips the check with a notice when `OKT_HOME` is unset, and fails when `OKT_HOME` holds no okt.

## 17. Implementation notes

What shipped, and where it differs from the sections above:

- **Code:** `tools/okt` is a thin entry point over `tools/okt_lib/` (`core`, `actions`, `manifest`, `sync`, `graph`, `query`, `local`, `cli`). `tools/okt-mcp` serves the same queries over MCP and rebuilds the graph when `tree/` or `catalog/` changes.
- **Terms:** there are no separate `term` entities or `defines` edges. Synonyms come from `aliases:` on repos, contracts, actions, and units, which are indexed at weight 2.
- **The content repo publishes from its tree.** It has no manifest directory of its own: its contracts (how to publish a repo, say) are tree units, since the tree is where its knowledge already lives. Relating the root to the node that holds them lets every repo see how to publish.
- **Unmanaged repos with no description or README** borrow their tree node's summary at build time, marked as borrowed.
- **The repo list** is `gh repo list` if available, otherwise `repos.txt`.
- **Sync clones over the same host and protocol as this checkout's origin**, so it works with an ssh or an https git login.
- **Actions can edit one thing besides creating files:** add an entry to a top-level HCL map (`hcl_map_entry`). The edit is computed against the base branch before anything changes, and refuses existing keys and unexpected file shapes. Integer inputs take `minimum`/`maximum`.
- **Context ordering:** a matched action is shown before matched prose, and anything that doesn't fit the budget is listed, never dropped (tested across budgets).
- **Hardening after independent review** (each with a test):
  - **Actions can't read local files or write outside a checkout.** Templates are confined to the action's directory; output paths can't touch `.git/`; apply refuses paths the base commit has as symlinks or submodules.
  - **No single repo can stop the org's sync or build.** A malformed `action.json` makes that repo `invalid` and sync carries on. Cross-repo problems that come from a repo (dangling `consumes`, unconfirmed node, tool-name collision) are warnings, and that part is left out. Problems in `tree/` are still errors, because the tree is reviewed here.
  - **Node placement is the tree's to grant (a change to §5).** A manifest's `node:` is a request; only `repos:` in the tree places a repo. This stops a repo from inserting its contracts into other repos' sessions. Published triggers that would match almost any task are dropped, and summaries are capped at 300 characters.
  - **Provenance stays honest.** A failed sync keeps the last good copy's sha and time; the failed attempt is recorded apart.
  - **Sync never prunes by default (`--prune`), and fails loudly when `gh` fails** instead of falling back to a partial list. Clones are `--no-checkout`, and tree paths with `.` or `..` parts are refused.
  - **Free text in PR bodies goes through `|fenced`.** `install-local` refuses settings it doesn't understand and keeps a timestamped backup on every change.
- **The user-level hook is scoped to the org.** Installed once per machine, it runs in every repo, so it stays silent unless the repo's origin is under the org (the router passes `OKT_ORG`) or the repo carries the org's manifest directory. Personal repos get no org context.

## 18. Context efficiency

Everything okt hands an agent costs tokens, and some of it is paid in every session. The design rule: **send the least that is always true, and deliver the rest at the moment it applies.**

| Cost | When it is paid | What it holds | Limit (tested on the real tree) |
|---|---|---|---|
| MCP tool definitions | every session | three tools: `okt_ask`, `okt_get`, `okt_plan` | 1,600 characters |
| Session start | every session in an org repo | who this repo is, each always rule as its one-line `summary`, how to ask | 1,200 characters |
| A rule on file edit | once per session, when a matching file is first edited | that rule's `brief` | 700 characters per edit |
| A task answer | when the agent asks | the best one or two matches, as `brief` or best section; the rest as one-line pointers | 2,500 characters |
| Full text | when the agent asks for one id | the whole entry | none |

How each part works:

- **Three tiers of text per entry.** `summary` (one line, for routing and pointers), `brief` (up to 400 characters, the answer most agents need, written by the owner), and the body (reference, on request). An entry without a brief is answered with the `##` section that best matches the task.
- **An always rule is its summary.** The summary is the instruction, capped at 200 characters by `okt build`. The body is never sent unasked.
- **Rules arrive on touch.** A unit with a `path:` trigger is delivered by a PreToolUse hook the first time a matching file is edited in a session (`okt hook edit`). The hook adds context and leaves the permission decision alone, never blocks an edit, and is silent outside the org. Rules that must never be broken should also be enforced by a guard hook or CI in the repo they protect; text alone is not enforcement.
- **Answers are ranked and capped.** Items whose author-declared triggers match are scored against the task; the top two are shown. When an action is shown, the same provider's prose becomes one pointer line. Search is the fallback only when no trigger matched, and a result must contain most of the task's meaningful words.
- **Actions are shown compactly.** One line per input with type, default, and the first sentence of its description. Patterns stay out, because `plan` reports exactly what is wrong with a value.
- **Nothing is sent twice.** The MCP server and the edit hook each remember what they delivered in a session and send a pointer on a repeat.
- **`okt catalog`** lists everything a repo can use. It is on demand and never part of session start.

## 19. The org standard and the org guard

When repos copy their agent guardrails from each other, the copies drift, and a guard fix made in one repo never reaches the others. Two choices fix that.

1. **The standard is text in the tree, and its enforcement is code shipped from the engine.** The `working-agreement` unit (always) states how agents work in every repo; an on-demand unit can state what every repo carries and why. Repos keep their own hooks only for repo-specific rules.
2. **The org guard runs at the user level.** `okt install-local` registers the router's `guard bash` (matcher `Bash`) and `guard paths` (the edit tools) as PreToolUse hooks in the user's Claude Code settings, and the router runs every registered org's installed guard. Every org repo on the machine gets them, whatever it carries, and `bypassPermissions` runs too, because hooks fire in every permission mode. It stays silent outside the org, with the same scope as the other hooks.

**The installed guard.** The hooks run the router, and the router runs every registered org's read-only copy of `tools/okt_lib/guard.py` in `~/.local/share/okt/<org>/guard/`, with the org it guards beside it (`org.json`), and refuses when any refuses. `install-local` reads the guard, the org and the engine as raw objects (`git cat-file --batch`, never through `git replace`, filters or attributes), each checked against its id from the commit GitHub says is the tip of the default branch (`gh api` by its absolute path, else `git ls-remote` run outside the checkout), never from the working tree or a local ref, and refuses unless the engine running it is that commit's, byte for byte. That commit must have been fetched, and the checkout's `okt.org.json` must equal its. Each file is written to a new temp file and renamed into place, 0444 in 0555 folders. So a change takes effect after a human merges it on GitHub and re-runs `make install-local`.

What this holds against (`docs/MULTI-ORG.md`): the guard and the installed copies stop an agent's mistakes and shortcuts. Working-tree edits, planted bytecode, local refs, git filters and attributes, `git replace` objects, a `gh` under the home folder and the user's site-packages change nothing installed: after the first install the router finds the org by the checkout's path and runs an installed engine. `make install-local` still runs the checkout's Makefile, so in a checkout you don't trust, run the command doctor prints. The interpreter and git are recorded at install by absolute path, outside the home folder, and trusted as installed (git falls back to the one on PATH when the recorded one is gone); other tools come from PATH as the user set it. A determined agent running as the same user can defeat any local guard (PATH, the interpreter, the user settings, the user's files); nothing local stops that, and the boundary that holds is GitHub: branch protection, required review, CI and a human merge. The guard refuses, as written and through `cd`, shell keywords and function bodies, variables, globs, `bash -c`, `eval` and `xargs`: writing to the registry, the router, every installed engine and guard, the caches and the user-level settings, handing one of them to any program but a reader, writing into a folder that holds them a name that would create or replace one, git that discards or moves a whole work tree holding them (`stash`, `checkout .`, `reset --hard`, `pull`), `disableAllHooks` anywhere, and running `install-local` or `uninstall-local`, in every directory; reading them, and ordinary work in the folders that hold them, are fine. The router fails closed: a missing, broken or late guard refuses every tool call in its org's repos, and a router error or an unreadable registry in every git repo the call touches; a git error or timeout counts as being in the org. `okt doctor` reports an installed commit behind GitHub's tip, installed files that differ from it, writable installed files, an interpreter or git that does not run, and hook commands that are not exactly the current ones. `guard.py` and `router.py` are self-contained and standard library only, so the copies run without the checkout.

**Scope.** The org rules apply when the session's directory is in an org repo, when the command `cd`s, `pushd`es or `git -C`s into one, and when an edited file is in one.

**Matching.** Rules are regular expressions applied line by line to the command as written, after joining `\`-continued lines and blanking the values of `-m`, `--title`, `--body` and heredoc bodies, so a message describing a refused command passes. A heredoc fed to a shell or an interpreter (`bash <<EOF`, `python3 <<EOF`) is code, and its body is judged. The tree-wide discards (`reset --hard`, `clean -f`, `checkout -- .`) pass after a `git stash` in the same command. A push that names no branch, or pushes `HEAD`, is refused while the default branch is checked out. Every bypass found in any repo is a case in `tests/test_guard.py`, run end to end through the router and the installed guard.

**Known limits.** It is a guard against mistakes and shortcuts. It cannot follow commands built at run time (command substitution, a script that pushes), and a repo's own wrappers (`make deploy`) are the repo's to guard. Cloud sessions have no user settings, so they rely on the repo's own hooks. Installing it as managed settings would also stop a user-level settings edit outside Claude Code; that needs admin rights, and is left for later.

**Next:** one PR gate shared by every repo as a reusable workflow; `okt standard check` in each repo's `make check`, and a report from the weekly sync of which repos lack the standard's pieces. A new repo is set up by `okt standard bootstrap`, with the org's bootstrap tool (`bootstrap` in `okt.org.json`), and `okt standard init` adds the org pieces.
