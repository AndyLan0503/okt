# okt

okt is an org knowledge tree engine. Every repo in a GitHub organization publishes its interface (what it is, what it provides, what it consumes) in a folder of its own, and the org keeps curated knowledge in a tree. okt collects both into one graph that agents query at the start of each session and through an MCP server. It also ships an org guard for agent sessions, typed actions that render files, and `sdlc`, a generic SDLC plugin for Claude Code.

okt is Python, standard library only. It never calls an LLM or a paid API.

## Use it in an org

Each org keeps its knowledge in a content repo of its own (for example `acme/org-knowledge-tree`) and pins okt there as a git submodule at `engine/`:

```
git submodule add https://github.com/AndyLan0503/okt engine
```

The content repo holds `okt.org.json` (the org config), `tree/` (curated knowledge), `catalog/` (what `okt sync` collects) and the org's own plugins; okt finds them from where its code lives. `engine/templates/content/tree/` has starter units for a new org's tree. Upgrading okt is a pull request in the content repo that moves the submodule.

Run okt from the content repo:

```
engine/tools/okt build
engine/tools/okt ask "add a status page"
engine/tools/okt install-local
```

The design, the org config, the install and the name scan are in [docs/MULTI-ORG.md](docs/MULTI-ORG.md); the architecture in [docs/DESIGN.md](docs/DESIGN.md).

## Tests

```
python3 -m unittest discover -s tests -t tests
```

The tests use invented orgs (acme, globex) only.

## License

MIT, see [LICENSE](LICENSE).
