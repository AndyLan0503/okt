# Manifest format: the manifest directory

What a repo publishes about itself to the org knowledge graph, in the org's manifest directory: `manifest_dir` in the org config (`okt.org.json`, docs/MULTI-ORG.md). The examples use an org whose manifest directory is `.acme/`. `okt manifest init` writes a starter; `okt manifest check` validates it exactly as `okt sync` and `okt build` will.

```
.acme/
├── repo.yaml                 the manifest (required to be "managed")
├── contracts/<name>.md       what you promise other repos            → id @<repo>/<name>
└── actions/<name>/           typed requests other repos can plan     → id @<repo>/<name>
    ├── action.json
    └── *.tmpl
```

Only files listed in `provides` are published. Anything else in `.acme/` stays private to the repo.

## `repo.yaml`

The same YAML subset as unit frontmatter: `key: value`, inline lists `[a, b]`, and block lists (`- a`). Comments go **on their own lines**; a `#` after a value is part of the value.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `schema` | yes | `1` | Format version |
| `summary` | yes | string | One line. Search and routing lean on it. |
| `owners` | recommended | list | GitHub handles or teams |
| `node` | no | tree path | The home node you ask for, e.g. `products/acme`. **The tree confirms it:** a repo is placed only where `repos:` in that node's `NODE.md` lists it, because a node decides whose sessions your contracts reach. Until then the repo is unregistered (it still sees org-wide context, and its contracts are found by search and by repos that `consumes` them). |
| `aliases` | no | list | Other names people use. Indexed for search. |
| `provides` | no | list | `contracts/<name>.md` and `actions/<name>` under `.acme/` |
| `consumes` | no | list | Ids you depend on: `@repo/name`, or a tree path |

## Contracts

The same frontmatter as tree units, with `kind: contract`:

```markdown
---
kind: contract
title: How to call the orders API
summary: One line other repos route on.
when: [orders api, "path:clients/orders/**"]
brief: GET /orders returns the caller's orders, newest first, 50 per page. Auth is the service token. Never call it in a loop per user; use the batch endpoint.
aliases: [order service]
owners: ["@you"]
review_by: 2027-01-31
---
Body: what you promise, how to use it, what not to do.
```

**`brief`** (up to 400 characters) is the answer most agents need. It is what they are shown when the contract matches their task; the body is fetched only on request (`okt get <id>`). Without a brief, they are shown the `##` section that best matches their task, so give long contracts clear section headings. `summary` is one line for routing, `brief` is the short answer, and the body is the reference.

## Actions

An action takes a `"brief"` in `action.json` the same way. Agents are shown a compact input list (name, type, required, default, and the **first sentence** of each description), so put what matters most first, such as "Permanent: ...". The full rules, with patterns, come from `okt action show`.

As in [ACTIONS.md](ACTIONS.md), with one difference: `target_repo` may be omitted, because it is always the publishing repo. If it is given, it must match the publishing repo.

## Rules `okt manifest check` enforces

- `schema` is `1`; `summary` is a non-empty one-line string; list fields are lists.
- `provides` paths stay inside `.acme/`: no `..`, no absolute paths, no symlinks.
- Each contract has `kind`, `title`, `summary`, `owners`, and `review_by` in YYYY-MM-DD form.
- Each action passes every action safety rule (closed schema, a pattern or enum on inputs that reach files, `allowed_paths`, an example that plans).
- A file is at most 256 KB; a publication totals at most 2 MB.
- `node` must exist in the tree; an unconfirmed claim is a warning that names the `repos:` line to add.
- Unknown `consumes` ids are a warning, because the provider may not be synced yet.
- Free-text inputs that reach a PR body should use `{{input|fenced}}`.

At org build time, a problem in one repo's publication is a **warning**, and the bad part is left out: a dangling `consumes`, an unconfirmed node, an action whose MCP tool name collides with another, or an invalid entry. One repo can never block the org's build. Summaries are capped at 300 characters, and triggers that would match almost any task (stopwords, one or two letters, `path:*`) are dropped.

## How it reaches the graph

`okt sync` in the knowledge tree reads each repo's **default branch, as committed**. It reads git objects, never a working tree, and never runs repo code. It copies the published files into `catalog/<repo>/` along with `_sync.json` (sha, time, status). `okt build` then compiles everything into `graph.json`. A repo whose new publication fails validation keeps its last good copy in the catalog, still labelled with that copy's sha and sync time. The failed attempt is recorded separately. Sync never removes a catalog entry unless run with `--prune`.
