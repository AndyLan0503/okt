# Connecting a repo to the knowledge tree

**Local machines don't need this kit.** Run `make install-local` once in the org's knowledge tree checkout, and every repo you open in Claude Code gets the org context hook and the `okt` MCP server. This kit is for **cloud sessions** (Claude Code on the web), which don't have your user settings.

To make a repo *visible* to others, it publishes `repo.yaml` in the org's manifest directory instead (`okt manifest init`; see `docs/MANIFEST.md`).

The files here are templates: `{{org}}`, `{{title}}`, `{{repo}}` and `{{manifest_dir}}` are the org's, from `okt.org.json`.

1. Register the repo: add `OWNER/NAME` to `repos:` in its node's `NODE.md` in the tree. For a new product, first create `tree/products/<product>/` from `templates/node/`.
2. Render the kit into the repo: `okt consumer render --dir <repo>`. It writes `.agents/hooks/org-context.sh` and `.agents/skills/org-context/` (`.claude/skills` links there), and prints the rest for you to merge. It never writes through a link, and when a file there differs from the kit (a hook you changed), it prints the difference and writes nothing; `--force` replaces it:
   - the AGENTS snippet into `AGENTS.md`, with the node id filled in,
   - the `SessionStart` entry into `.claude/settings.json`, next to any existing SessionStart hooks,
   - optional: the `okt` entry into `.mcp.json`, which gives agents the tree and its typed actions as MCP tools.
3. Check from the repo: `.agents/hooks/org-context.sh` prints the repo's chain with no "not registered" warning.

In cloud sessions the hook clones the tree, with its engine submodule, into `~/.cache/okt/<org>/tree`, so the session needs read access to the org's knowledge tree repo. If the tree is already checked out beside the repo, with the org's knowledge tree repo as its origin, the hook uses that checkout.
