"""okt build: compile tree/ and catalog/ into the graph (entities + edges) and its search index. Queries build it in
memory (`load_graph`); `okt build` also writes graph.json and index.json, uncommitted, for inspection.

Pure and deterministic: the same inputs give byte-identical outputs, so `git diff` stays meaningful
and `okt build --check` can tell whether the committed outputs are current.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import core
from .core import Action, Node, Unit, as_list, load_tree, node_label, walk
from .manifest import MANIFEST_FILE, Published, load_published, repo_id

GRAPH_SCHEMA = 2
MAX_SUMMARY = 300
MAX_BRIEF = 400
BROAD_PATHS = re.compile(r"^[*/.]*$")
SYNC_WARN_DAYS = 10
ROOT_ID = "/"
STOPWORDS = set("a an and are as at be by for from how i in is it me my of on or our that the this to we what "
                "when where which who why with you your do does can need want get use using add make new "
                "repo repos should would could please".split())


# ---------------------------------------------------------------- the graph in memory

@dataclass
class Graph:
    entities: dict[str, dict]
    edges: list[list[str]]
    index: dict = field(default_factory=dict)
    out: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(list)))
    inn: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(list)))

    def __post_init__(self):
        for src, rel, dst in self.edges:
            self.out[src][rel].append(dst)
            self.inn[dst][rel].append(src)

    def get(self, ident: str, kind: str | None = None) -> dict | None:
        ident = ident.strip()
        if ident in ("", "/"):
            key = ROOT_ID
        elif ident.startswith("@"):
            key = ident.lower()
        else:
            key = ident.strip("/")
        e = self.entities.get(key)
        return e if e and (kind is None or e["kind"] == kind) else None

    def repo(self, full: str | None) -> dict | None:
        """A repo entity by OWNER/NAME (exact) or by bare NAME."""
        if not full:
            return None
        full = full.lower()
        if "/" in full:
            return next((e for e in self.entities.values() if e["kind"] == "repo" and e["full"] == full), None)
        return self.get(repo_id(full), "repo")

    def chain(self, node_id: str | None) -> list[dict]:
        out, nid = [], node_id or ROOT_ID
        while nid:
            n = self.entities.get(nid)
            if n is None:
                break
            out.append(n)
            nid = n.get("parent")
        return out[::-1] or [self.entities[ROOT_ID]]

    def children(self, node_id: str) -> list[dict]:
        return [self.entities[c] for c in sorted(self.inn[node_id]["child_of"])]

    def in_node(self, node_id: str) -> list[dict]:
        """Units and tree actions defined in a node."""
        return [self.entities[x] for x in sorted(self.inn[node_id]["defined_in"])]

    def repos_in(self, node_id: str) -> list[dict]:
        return [self.entities[x] for x in sorted(self.inn[node_id]["belongs_to"])]

    def provided_by(self, repo_ent_id: str) -> list[dict]:
        return [self.entities[x] for x in sorted(self.out[repo_ent_id]["provides"])]

    def provider(self, ident: str) -> dict | None:
        p = self.inn[ident]["provides"]
        return self.entities[p[0]] if p else None


def action_from(ent: dict) -> Action:
    """Rebuild a runnable Action from its graph entity (tree- or repo-published)."""
    path = core.ROOT / ent["path"]
    spec = json.loads((path / "action.json").read_text())
    return Action(ent["id"], path, spec, None, ent.get("repo", ""))


# ---------------------------------------------------------------- building

def _source_tree(path: Path) -> dict:
    return {"tree": core.rel(path)}


def _unit_entity(u: Unit, node_id: str | None, source: dict, provider: str | None = None) -> dict:
    e = {"id": u.id, "kind": u.kind or "unit", "title": u.title, "summary": u.summary, "body": u.body.strip(),
         "brief": cap(u.meta.get("brief", "") or "", MAX_BRIEF),
         "inherit": u.inherit, "when": [str(x) for x in u.when], "owners": [str(x) for x in as_list(u.meta.get("owners"))],
         "aliases": [str(x) for x in as_list(u.meta.get("aliases"))],
         "review_by": str(u.meta.get("review_by", "") or ""), "source": source}
    if node_id is not None:
        e["node"] = node_id
    if provider:
        e["provider"] = provider
    return e


def _action_entity(a: Action, node_id: str | None, source: dict, provider: str | None = None) -> dict:
    e = {"id": a.id, "kind": "action", "title": a.title, "summary": a.summary, "when": [str(x) for x in a.when],
         "status": a.status, "target_repo": a.target_repo, "path": core.rel(a.path), "inputs": a.inputs,
         "brief": cap(a.spec.get("brief", "") or "", MAX_BRIEF),
         "input_order": list((a.inputs.get("properties") or {}) if isinstance(a.inputs, dict) else []),
         "requires": [str(x) for x in as_list(a.spec.get("requires"))],
         "owners": [str(x) for x in as_list(a.spec.get("owners"))],
         "aliases": [str(x) for x in as_list(a.spec.get("aliases"))], "source": source}
    if node_id is not None:
        e["node"] = node_id
    if provider:
        e["provider"] = provider
        e["repo"] = a.repo
    return e


def load_catalog(today: dt.date) -> tuple[list[tuple[Published, dict]], list[str], list[str]]:
    pubs, errors, warnings = [], [], []
    if not core.CATALOG.is_dir():
        return pubs, errors, warnings
    for d in sorted(p for p in core.CATALOG.iterdir() if p.is_dir() and not p.name.startswith(".")):
        sync_file = d / "_sync.json"
        if not sync_file.exists():
            errors.append(f"{core.rel(d)}: no _sync.json (catalog entries are written by `okt sync`)")
            continue
        sync = json.loads(sync_file.read_text())
        full = str(sync.get("repo", f"{core.org().org}/{d.name}")).lower()
        pub = load_published(d, full, today)
        errors += pub.errors
        warnings += pub.warnings
        if sync.get("status") in ("invalid", "unreachable"):
            last = (sync.get("last_good") or {}).get("sha")
            warnings.append(f"{core.rel(d)}: last sync was {sync['status']}: {sync.get('error', '')}"
                            + (f" (serving last good copy @{last[:7]})" if last else " (no good copy yet)"))
        pubs.append((pub, sync))
    return pubs, errors, warnings


def published_plugins() -> dict[str, Path]:
    """name@marketplace -> the plugin's folder, for every plugin whose source this checkout holds: the marketplace
    of this content repo, and the engine's when the engine is its submodule (`engine/`, docs/MULTI-ORG.md)."""
    out = {}
    for base in (core.ROOT, core.ROOT / "engine"):
        try:
            market = json.loads((base / ".claude-plugin" / "marketplace.json").read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(market, dict):
            continue
        for p in market.get("plugins", []):
            if isinstance(p, dict) and isinstance(p.get("source"), str):
                out[f"{p.get('name')}@{market.get('name')}"] = base / p["source"]
    return out


def ui_skill_errors() -> list[str]:
    """Each of the config's `ui_skills` names a skill its plugin has, when this checkout holds that plugin's source
    (the marketplace of the repo that publishes it): a typo would send every UI task to a skill that doesn't
    exist. A plugin published elsewhere is left to its own repo's checks."""
    published = published_plugins()
    errors = []
    for role, cmd in core.org().ui_skills:
        plugin, skill = cmd[1:].split(":")
        src = next((s for p, s in published.items() if p in core.org().plugins and p.split("@")[0] == plugin), None)
        if src is None:
            continue  # the plugin is published elsewhere
        path = src / "skills" / skill / "SKILL.md"
        if not path.is_file():
            errors.append(f"okt.org.json: `ui_skills` {role}: {cmd} is no skill of the {plugin} plugin "
                          f"({path.relative_to(core.ROOT).as_posix()} is missing)")
    return errors


def build(today: dt.date | None = None, strict: bool = False) -> tuple[Graph, list[str], list[str], list[str]]:
    """Returns (graph, errors, warnings, infos)."""
    from .actions import tool_name
    today = today or dt.date.today()
    core.org()  # the org config is part of the build: a missing or invalid one stops it, with the reason
    errors, warnings = core.validate(today)
    errors += ui_skill_errors()
    warnings += list(core.org().warnings)
    infos: list[str] = []
    root, _ = load_tree()
    ents: dict[str, dict] = {}
    edges: set[tuple[str, str, str]] = set()

    def add(e: dict):
        if e["id"] in ents:
            errors.append(f"duplicate id `{e['id']}` ({e['source']} and {ents[e['id']]['source']})")
            return
        ents[e["id"]] = e

    tree_bindings: dict[str, str] = {}
    for n in walk(root):
        nid = node_label(n.id)
        add({"id": nid, "kind": "node", "title": n.title, "summary": n.summary, "body": n.body.strip(),
             "parent": node_label(n.parent.id) if n.parent else None,
             "related": [str(r).strip("/") for r in n.related],
             "owners": [str(x) for x in as_list(n.meta.get("owners"))],
             "aliases": [str(x) for x in as_list(n.meta.get("aliases"))], "source": _source_tree(n.path)})
        if n.parent:
            edges.add((nid, "child_of", node_label(n.parent.id)))
        for r in n.related:
            edges.add((nid, "relates_to", str(r).strip("/")))
        for u in n.units:
            add(_unit_entity(u, nid, _source_tree(u.path)))
            edges.add((u.id, "defined_in", nid))
        for a in n.actions:
            add(_action_entity(a, nid, _source_tree(a.path / "action.json")))
            edges.add((a.id, "defined_in", nid))
        for r in n.repos:
            tree_bindings[r] = nid

    for uid, purpose in core.EXPECTED_UNITS.items():
        if uid not in ents:
            elsewhere = sorted(e for e in ents if e.endswith(f"/{uid}") and ents[e]["kind"] in core.KINDS - {"node"})
            warnings.append(f"tree: no unit `{uid}` at the root node ({purpose}); the engine names it "
                            "(docs/MULTI-ORG.md, \"What an org's tree provides\")"
                            + (f"; move {', '.join(f'`{e}`' for e in elsewhere)} to the root node" if elsewhere else ""))

    # Everything below comes from other repos. A problem in one repo's publication is reported as a
    # warning and that part is left out, so one repo can never block the org's build.
    pubs, cerr, cwarn = load_catalog(today)
    warnings += cwarn + [f"{e} (left out of the graph)" for e in cerr]
    seen_full = set()
    catalog_ids: set[str] = set()
    for pub, sync in pubs:
        rid = repo_id(pub.repo)
        seen_full.add(pub.repo)
        source = {"repo": pub.repo, "sha": sync.get("sha"), "synced_at": sync.get("synced_at"),
                  "status": sync.get("status")}
        if pub.errors:  # keep the repo visible, drop what it publishes
            pub.contracts, pub.actions, pub.manifest = [], [], {**pub.manifest, "consumes": []}
        # Placement is the tree's to grant: a repo's own `node:` is honoured only when the tree binds it there,
        # because a node decides whose sessions a repo's contracts reach.
        node = tree_bindings.get(pub.repo)
        if pub.node and pub.node != node:
            warnings.append(f"{rid}: claims node `{pub.node}`, not confirmed by the tree"
                            + (f" (bound to `{node}`)" if node else "")
                            + f"; to confirm, add {pub.repo} to `repos:` in tree/{pub.node}/NODE.md")
        summary = cap(pub.summary)
        if (not pub.managed or sync.get("status") == "empty") and summary.startswith("(") and node in ents:
            summary = f"{ents[node]['summary']} [summary from tree node `{node}`; {summary.strip('()')}]"
        add({"id": rid, "kind": "repo", "full": pub.repo, "title": pub.name, "summary": summary, "body": "",
             "status": "managed" if pub.managed and sync.get("status") != "empty" else sync.get("status", "unmanaged"),
             "node": node, "owners": [str(x) for x in as_list(pub.manifest.get("owners"))],
             "aliases": [str(x) for x in as_list(pub.manifest.get("aliases"))],
             "consumes": pub.consumes, "source": source})
        if node:
            edges.add((rid, "belongs_to", node))
        for u in pub.contracts:
            add(sanitize(_unit_entity(u, None, {**source, "path": f"{core.org().manifest_dir}/contracts/{u.path.name}"}, provider=rid),
                         warnings))
            edges.add((rid, "provides", u.id))
            catalog_ids.add(u.id)
        for a in pub.actions:
            add(sanitize(_action_entity(a, None, {**source, "path": f"{core.org().manifest_dir}/actions/{a.path.name}"}, provider=rid),
                         warnings))
            edges.add((rid, "provides", a.id))
            catalog_ids.add(a.id)
        for c in pub.consumes:
            edges.add((rid, "consumes", c))
        catalog_ids.add(rid)
    for full, nid in sorted(tree_bindings.items()):
        if full not in seen_full:
            rid = repo_id(full)
            add({"id": rid, "kind": "repo", "full": full, "title": full.split("/")[-1], "status": "unsynced",
                 "summary": ents[nid]["summary"], "body": "", "node": nid, "owners": [], "aliases": [], "consumes": [],
                 "source": {"tree": ents[nid]["source"]["tree"]}})
            edges.add((rid, "belongs_to", nid))
    for e in list(ents.values()):
        for o in e.get("owners", []):
            oid = f"owner:{o.lstrip('@').lower()}"
            ents.setdefault(oid, {"id": oid, "kind": "owner", "title": o, "summary": "", "source": {}})
            edges.add((oid, "owns", e["id"]))

    # ---- checks across the org: errors for the tree (reviewed here), dropped + warned for repos
    for edge in sorted(edges):
        src, rel, dst = edge
        if rel in ("belongs_to", "relates_to", "child_of", "defined_in") and dst not in ents:
            errors.append(f"{src}: {rel.replace('_', ' ')} `{dst}`, which does not exist")
        if rel == "consumes" and dst not in ents:
            warnings.append(f"{src}: consumes `{dst}`, which no repo or tree node provides (dependency left out)")
            edges.discard(edge)
            ents[src]["consumes"] = [c for c in ents[src].get("consumes", []) if c != dst]
    for e in list(ents.values()):
        if e["kind"] == "action" and e.get("provider") and e["target_repo"] != ents[e["provider"]]["full"]:
            warnings.append(f"{e['id']}: targets {e['target_repo']} but is published by "
                            f"{ents[e['provider']]['full']} (left out)")
            drop(ents, edges, e["id"])
    tools: dict[str, str] = {}
    actions = sorted((e for e in ents.values() if e["kind"] == "action"), key=lambda e: (e["id"] in catalog_ids, e["id"]))
    for e in actions:
        other = tools.setdefault(tool_name(e["id"]), e["id"])
        if other != e["id"]:
            if e["id"] in catalog_ids:
                warnings.append(f"{e['id']}: MCP tool name collides with `{other}` (left out)")
                drop(ents, edges, e["id"])
            else:
                errors.append(f"{e['id']}: MCP tool name collides with `{other}`")
    deps = repo_dependencies(ents, edges)
    for cycle in find_cycles(deps):
        warnings.append("dependency cycle between repos: " + " -> ".join(cycle))
    for e in sorted(ents.values(), key=lambda e: e["id"]):
        if e["kind"] in ("contract", "action") and not e.get("brief"):
            infos.append(f"{e['id']}: no `brief`; agents get its best-matching section instead of an exact short answer")
    consumed = {dst for _s, rel, dst in edges if rel == "consumes"}
    for e in sorted(ents.values(), key=lambda e: e["id"]):
        if e.get("provider") and e["id"] not in consumed:
            infos.append(f"{e['id']}: provided but no repo declares it in `consumes`")
    newest = max((e["source"].get("synced_at") or "" for e in ents.values() if e["kind"] == "repo"), default="")
    if newest:
        age = (today - dt.date.fromisoformat(newest[:10])).days
        if age > SYNC_WARN_DAYS:
            (errors if strict else warnings).append(f"catalog: last sync was {age} days ago; run `make sync`")
    elif pubs == [] and tree_bindings:
        infos.append("catalog: empty; run `make sync` to collect what each repo publishes")

    edge_list = sorted([list(x) for x in edges])
    g = Graph(dict(sorted(ents.items())), edge_list)
    g.index = build_index(g)
    return g, errors, warnings, infos


def cap(text: str, limit: int = MAX_SUMMARY) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def sanitize(e: dict, warnings: list[str]) -> dict:
    """Published entities: cap one-line fields and drop triggers that would match almost any task."""
    e["summary"], e["title"] = cap(e.get("summary", "")), cap(e.get("title", ""), 120)
    kept = []
    for t in e.get("when", []):
        if t.startswith("path:"):
            pat = t[5:]
            broad = BROAD_PATHS.match(pat) or len(re.sub(r"[*?/\[\].]", "", pat)) < 3
        else:
            broad = len(t.strip()) < 3 or all(w in STOPWORDS for w in re.findall(r"[a-z0-9]+", t.lower()))
        if broad:
            warnings.append(f"{e['id']}: trigger {t!r} matches almost any task (dropped)")
        else:
            kept.append(t)
    e["when"] = kept
    return e


def drop(ents: dict, edges: set, ident: str) -> None:
    ents.pop(ident, None)
    for edge in [x for x in edges if ident in (x[0], x[2])]:
        edges.discard(edge)


def repo_dependencies(ents: dict, edges) -> dict[str, set[str]]:
    """repo id -> repo ids it depends on (through what it consumes)."""
    provider = {dst: src for src, rel, dst in edges if rel == "provides"}
    deps: dict[str, set[str]] = defaultdict(set)
    for src, rel, dst in edges:
        if rel == "consumes" and dst in provider and provider[dst] != src:
            deps[src].add(provider[dst])
    return deps


def find_cycles(deps: dict[str, set[str]]) -> list[list[str]]:
    cycles, state = [], {}

    def visit(n: str, stack: list[str]):
        state[n] = 1
        for m in sorted(deps.get(n, ())):
            if state.get(m) == 1:
                cyc = stack[stack.index(m):] + [m]
                if sorted(cyc) not in [sorted(c) for c in cycles]:
                    cycles.append(cyc)
            elif m not in state:
                visit(m, stack + [m])
        state[n] = 2
    for n in sorted(deps):
        if n not in state:
            visit(n, [n])
    return cycles


# ---------------------------------------------------------------- search index (BM25, standard library)

def tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z0-9]+", text.lower()):
        if t in STOPWORDS:
            continue
        if len(t) > 4 and t.endswith("ies"):
            t = t[:-3] + "y"
        elif len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def doc_fields(e: dict) -> list[tuple[float, str]]:
    head = f"{e.get('title', '')} {e.get('summary', '')} {e.get('full', '')} {e['id']}"
    return [(3.0, head), (2.0, " ".join(e.get("aliases", []) + e.get("when", []))),
            (1.0, e.get("brief", "") + " " + e.get("body", ""))]


def build_index(g: Graph) -> dict:
    docs = [e["id"] for e in g.entities.values() if e["kind"] != "owner"]
    postings: dict[str, list] = defaultdict(list)
    lengths = []
    for i, eid in enumerate(docs):
        tf: dict[str, float] = defaultdict(float)
        for weight, text in doc_fields(g.entities[eid]):
            for t in tokens(text):
                tf[t] += weight
        lengths.append(round(sum(tf.values()), 3))
        for t, v in tf.items():
            postings[t].append([i, round(v, 3)])
    avg = round(sum(lengths) / len(lengths), 3) if lengths else 0.0
    return {"schema": 1, "docs": docs, "lengths": lengths, "avgdl": avg, "postings": dict(sorted(postings.items()))}


def bm25(index: dict, query: str, k1: float = 1.2, b: float = 0.75) -> dict[str, float]:
    n = len(index.get("docs", []))
    scores: dict[str, float] = defaultdict(float)
    for t in dict.fromkeys(tokens(query)):
        plist = index["postings"].get(t)
        if not plist:
            continue
        idf = math.log(1 + (n - len(plist) + 0.5) / (len(plist) + 0.5))
        for i, tf in plist:
            dl = index["lengths"][i] or 1
            scores[index["docs"][i]] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / (index["avgdl"] or 1)))
    return dict(scores)


def coverage(index: dict, query: str) -> dict[str, float]:
    """For each document, the share of the query's distinct meaningful words it contains."""
    terms = list(dict.fromkeys(tokens(query)))
    if not terms:
        return {}
    found: dict[str, int] = defaultdict(int)
    for t in terms:
        for i, _tf in index["postings"].get(t, []):
            found[index["docs"][i]] += 1
    return {d: n / len(terms) for d, n in found.items()}


def distinctive(g: "Graph", query: str, max_docs: int = 2) -> set[str]:
    """Entries the query names: they carry a rare word from it in their title, summary, id or aliases.

    A word found in only one or two entries of the whole graph identifies them, however long the query
    is. A rare word that only occurs somewhere in a body does not count: that is a coincidence, not a name.
    """
    out: set[str] = set()
    for t in dict.fromkeys(tokens(query)):
        plist = g.index["postings"].get(t, [])
        if not 0 < len(plist) <= max_docs:
            continue
        for i, _tf in plist:
            e = g.entities.get(g.index["docs"][i])
            if e and t in tokens(" ".join([e.get("title", ""), e.get("summary", ""), e["id"], *e.get("aliases", [])])):
                out.add(e["id"])
    return out


# ---------------------------------------------------------------- files

def serialize(g: Graph) -> tuple[str, str]:
    graph = {"schema": GRAPH_SCHEMA, "entities": list(g.entities.values()), "edges": g.edges}
    return (json.dumps(graph, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
            json.dumps(g.index, separators=(",", ":"), sort_keys=True) + "\n")


_cache: dict = {}


def sources_key() -> tuple:
    """What the graph is built from, as (path, mtime, size) for every file under tree/ and catalog/."""
    files = sorted(p for d in (core.TREE, core.CATALOG) if d.is_dir() for p in d.rglob("*") if p.is_file())
    return (str(core.ROOT), tuple((str(p), *(lambda s: (s.st_mtime_ns, s.st_size))(p.stat())) for p in files))


def load_graph() -> Graph:
    """The graph, built from tree/ and catalog/ in memory. A build takes milliseconds, so nothing is read from
    graph.json or index.json (they are written only for inspection, and not committed). Cached per process until a
    source file changes, so a long-running server picks up a `git pull` on its next query."""
    key = sources_key()
    if _cache.get("key") != key:
        g, *_ = build()
        _cache.update(key=key, graph=g)
    return _cache["graph"]


def report(errors: list[str], warnings: list[str], infos: list[str], verbose: bool = False) -> None:
    for i in infos if verbose else []:
        print(f"info: {i}")
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")


def cmd_build(args) -> int:
    g, errors, warnings, infos = build(strict=args.strict)
    report(errors, warnings, infos, args.verbose)
    graph_txt, index_txt = serialize(g)
    counts = defaultdict(int)
    for e in g.entities.values():
        counts[e["kind"]] += 1
    summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
    failed = bool(errors) or (args.strict and bool(warnings))
    if args.check:
        print(f"okt build --check: {summary}; {len(errors)} error(s), {len(warnings)} warning(s)")
        return 1 if failed else 0
    if errors:
        print(f"okt build: {len(errors)} error(s); outputs not written")
        return 1
    core.GRAPH.write_text(graph_txt)
    core.INDEX.write_text(index_txt)
    print(f"okt build: wrote {core.rel(core.GRAPH)} and {core.rel(core.INDEX)} ({summary}); {len(warnings)} warning(s)")
    return 1 if failed else 0


def cmd_validate(args) -> int:
    _g, errors, warnings, infos = build(strict=args.strict)
    report(errors, warnings, infos, getattr(args, "verbose", False))
    print(f"okt validate: {len(errors)} error(s), {len(warnings)} warning(s)" + (" [strict]" if args.strict else ""))
    return 1 if errors or (args.strict and warnings) else 0
