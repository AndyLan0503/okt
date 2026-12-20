"""Queries over the compiled graph: context, search, get, where, tree, who-provides, deps, impact, path, action."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import core
from .core import detect_repo, matches
from .graph import ROOT_ID, Graph, action_from, bm25, coverage, distinctive, load_graph

DEFAULT_BUDGET = core.DEFAULT_BUDGET


class _Trig:
    """Adapter so core.matches() can test a graph entity's triggers."""
    def __init__(self, e: dict):
        self.when = e.get("when", [])


def hits(e: dict, paths: list[str], task: str) -> list[str]:
    return matches(_Trig(e), paths, task)


def age(synced_at: str | None, today: dt.date | None = None) -> str:
    if not synced_at:
        return "never synced"
    days = ((today or dt.date.today()) - dt.date.fromisoformat(synced_at[:10])).days
    return "synced today" if days <= 0 else f"synced {days} day{'s' if days != 1 else ''} ago"


def prov(e: dict) -> str:
    """Where an answer comes from: `repo@sha, synced N days ago` for published entities, nothing for the tree."""
    s = e.get("source", {})
    if s.get("repo"):
        sha = (s.get("sha") or "")[:7]
        return f"{s['repo'].split('/')[-1]}{'@' + sha if sha else ''}, {age(s.get('synced_at'))}"
    return ""


def label(e: dict) -> str:
    p = prov(e)
    return f" ({p})" if p else ""


def resolve_repo(arg: str | None) -> str | None:
    return detect_repo() if arg in (None, "auto") else arg.lower()


# ---------------------------------------------------------------- what a repo can see

@dataclass
class View:
    g: Graph
    repo_full: str | None
    repo: dict | None
    chain: list[dict]
    related: list[dict]
    artifacts: list[dict] = field(default_factory=list)  # units, contracts, actions visible from here
    near: dict[str, float] = field(default_factory=dict)  # entity id -> proximity weight for ranking

    @property
    def registered(self) -> bool:
        return self.repo is not None and bool(self.repo.get("node"))


def view(g: Graph, repo_full: str | None) -> View:
    repo = g.repo(repo_full)
    chain = g.chain(repo.get("node") if repo else None)
    chain_ids = [n["id"] for n in chain]
    related = [g.entities[r] for r in dict.fromkeys(r for n in chain for r in n.get("related", []))
               if r in g.entities and g.entities[r]["kind"] == "node" and r not in chain_ids]
    v = View(g, repo_full, repo, chain, related)
    seen: set[str] = set()

    def take(e: dict, weight: float):
        v.near[e["id"]] = max(v.near.get(e["id"], 1.0), weight)
        if e["id"] not in seen:
            seen.add(e["id"])
            v.artifacts.append(e)

    for n in chain:
        v.near[n["id"]] = 1.5
        for e in g.in_node(n["id"]):
            take(e, 1.5)
        for r in g.repos_in(n["id"]):
            v.near[r["id"]] = 1.5
            for e in g.provided_by(r["id"]):
                take(e, 1.5)
    for n in related:
        v.near[n["id"]] = 1.2
        for e in g.in_node(n["id"]):
            if e["kind"] in ("contract", "action"):
                take(e, 1.2)
        for r in g.repos_in(n["id"]):
            v.near[r["id"]] = 1.2
            for e in g.provided_by(r["id"]):
                take(e, 1.2)
    if repo:
        for ident in deps_of(g, repo["id"]):
            e = g.entities.get(ident)
            if e is None:
                continue
            if e["kind"] == "repo":
                v.near[ident] = max(v.near.get(ident, 1.0), 1.3)
            else:
                take(e, 1.3)
    return v


def deps_of(g: Graph, repo_id: str, transitive: bool = True) -> list[str]:
    """Ids a repo consumes, plus (transitively) their provider repos and what those consume."""
    out, todo, seen = [], [repo_id], {repo_id}
    while todo:
        rid = todo.pop(0)
        for c in g.out[rid]["consumes"]:
            if c not in out:
                out.append(c)
            p = g.provider(c)
            if p and p["id"] not in seen:
                seen.add(p["id"])
                out.append(p["id"])
                if transitive:
                    todo.append(p["id"])
    return out


def ranked(v: View, query: str, kinds: set[str] | None = None, limit: int = 10) -> list[tuple[float, dict]]:
    scores = bm25(v.g.index, query)
    out = []
    for eid, s in scores.items():
        e = v.g.entities.get(eid)
        if e is None or (kinds and e["kind"] not in kinds):
            continue
        w = v.near.get(eid, 1.0)
        if e["kind"] == "repo" and e.get("status") != "managed":
            w *= 0.8
        out.append((s * w, e))
    out.sort(key=lambda x: (-x[0], x[1]["id"]))
    return out[:limit]


# ---------------------------------------------------------------- context
#
# Two shapes, both small on purpose:
#   start   what a session gets before any task: who this repo is, the rules that always apply as one
#           line each, and how to ask. Paid for in every session, so it carries no bodies and no catalog.
#   answer  what an agent gets for a task: the best one or two matches, each as its author-written brief
#           or its best-matching section, with everything else as one-line pointers.

TOP_K = 2            # matched items shown in full
SECTION_LIMIT = 900  # characters of body shown when an item has no brief
ASK = "`okt ask \"<your task>\"` (MCP tool: okt_ask)"


def header(v: View) -> str:
    node = v.chain[-1] if v.registered else None
    where = f"node `{node['id']}`" if node else "no node"
    status = f", {v.repo['status']}" if v.repo else ""
    return (f"# Org context: {v.repo_full or 'unknown repo'}\n"
            f"{core.org().title} org graph. This repo: {where}{status}. Chain: {' > '.join(n['title'] for n in v.chain)}.\n")


def unregistered_note(v: View) -> str:
    if v.repo_full and not v.registered:
        return (f"> Not registered: publish `{core.org().manifest_dir}/repo.yaml` (`okt manifest init`) and ask for a node in the "
                "knowledge tree.\n")
    return ""


SETUP_NOTE = ("> This repo has no agent setup yet (no AGENTS.md). Before other work, set it up by the org runbook: "
              "`okt get new-repo` (MCP: okt_get, id `new-repo`).\n")


def start_text(g: Graph, repo_full: str | None, budget: int = DEFAULT_BUDGET, setup_needed: bool = False) -> str:
    v = view(g, repo_full)
    chain_ids = {n["id"] for n in v.chain}
    out = [header(v), SETUP_NOTE if setup_needed else unregistered_note(v),
           f"Before work that crosses this repo's boundary (another repo's API or process, cloud projects or "
           f"access, org conventions), ask: {ASK}. `okt catalog` lists what this repo can use.\n"]
    rules = [e for e in v.artifacts if e.get("inherit") == "always" and e.get("node") in chain_ids]
    if rules:
        out.append("Rules that always apply (full text: `okt get <id>`):\n")
        out += [f"- `{e['id']}`: {e['summary']}\n" for e in rules]
    text = "".join(out)
    return text if len(text) <= budget else text[: max(budget - 30, 0)].rstrip() + "\n…(truncated)\n"


def sections(body: str) -> list[tuple[str, str]]:
    """(heading, text) pairs split at `## ` headings; the text before the first heading has heading ''."""
    out, heading, buf = [], "", []
    for line in body.splitlines():
        if line.startswith("## "):
            if buf or heading:
                out.append((heading, "\n".join(buf).strip()))
            heading, buf = line[3:].strip(), []
        else:
            buf.append(line)
    out.append((heading, "\n".join(buf).strip()))
    return [(h, t) for h, t in out if h or t]


def best_text(e: dict, task: str) -> str:
    """The cheapest text that answers: the author's brief, else the whole body if short, else its best section."""
    from .graph import tokens
    if e.get("brief"):
        return e["brief"] + f"\nFull text: `okt get {e['id']}`"
    body = e.get("body", "")
    if len(body) <= SECTION_LIMIT:
        return body
    secs = sections(body)
    want = set(tokens(task))
    scored = sorted(((len(want & set(tokens(h + " " + t))) + 2 * len(want & set(tokens(h))), -i, h, t)
                     for i, (h, t) in enumerate(secs)), reverse=True)
    _score, _i, h, t = scored[0]
    text = (f"### {h}\n" if h else "") + t
    if len(text) > SECTION_LIMIT:
        text = text[:SECTION_LIMIT].rsplit("\n", 1)[0].rstrip() + "\n…"
    others = [x for x, _t in secs if x and x != h]
    more = f" Other sections: {'; '.join(others)}." if others else ""
    return text + f"\nFull text: `okt get {e['id']}`.{more}"


def compact_inputs(e: dict) -> str:
    """One short line per input. Patterns are left out: `plan` reports exactly what is wrong with a value."""
    schema = e.get("inputs") or {}
    req = set(schema.get("required", []))
    lines = []
    props = schema.get("properties") or {}
    for k in [k for k in e.get("input_order", []) if k in props] or list(props):
        p = props[k]
        bits = [p.get("type", "string")]
        if "enum" in p:
            bits = ["|".join(map(str, p["enum"]))]
        elif p.get("type") == "array" and "enum" in p.get("items", {}):
            bits = ["list of " + "|".join(map(str, p["items"]["enum"]))]
        if "minimum" in p or "maximum" in p:
            bits.append(f"{p.get('minimum', '')}..{p.get('maximum', '')}")
        if "default" in p:
            bits.append(f"default {json.dumps(p['default'])}")
        desc = str(p.get("description", "")).split(". ")[0].rstrip(".")
        lines.append(f"- `{k}`{'*' if k in req else ''} ({', '.join(bits)}): {desc}")
    return "\n".join(lines)


def action_text(e: dict) -> str:
    requires = "".join(f"\nRequires: {r}" for r in e.get("requires", []))
    return (f"{e.get('brief') or e['summary']}\n"
            f"Target: `{e['target_repo']}` (a PR there; a human merges). Status: {e['status']}.{requires}\n"
            f"Inputs (* required):\n{compact_inputs(e)}\n"
            f"Plan: `okt action plan {e['id']} --set key=value ...` (MCP: okt_plan). "
            f"Exact rules per input: `okt action show {e['id']}`.")


def pointer(e: dict, note: str = "") -> str:
    kind = f"action, {e['status']}" if e["kind"] == "action" else e["kind"]
    summary = e["summary"] if len(e["summary"]) <= 160 else e["summary"][:159].rstrip() + "…"
    if e["kind"] == "repo" and e.get("status") != "managed":
        # Nothing more to fetch from the graph: say so, and say where the answer is.
        note += (f" This repo publishes nothing to the graph yet: read {e['full']} itself, and ask its owners "
                 f"to publish what you needed (`okt manifest init` in that repo starts its "
                 f"`{core.org().manifest_dir}/`).")
    elif e["kind"] == "repo":
        note += f" `okt get {e['id']}` lists what it provides."
    return f"- `{e['id']}` [{kind}]: {summary}{note}"


def owner_of(e: dict) -> str:
    """What groups an action with its contract: the publishing repo, or the tree node."""
    return e.get("provider") or f"node:{e.get('node')}"


def answer_text(g: Graph, repo_full: str | None, task: str = "", paths: list[str] | None = None,
                budget: int = DEFAULT_BUDGET, seen: set[str] | None = None) -> str:
    paths = paths or []
    v = view(g, repo_full)
    out = [header(v)]
    budget -= len(out[0])

    def emit(s: str) -> bool:
        nonlocal budget
        if len(s) > budget:
            return False
        out.append(s)
        budget -= len(s)
        return True

    emit(unregistered_note(v))
    scores = bm25(g.index, task) if task else {}
    matched = []
    for e in v.artifacts:
        h = hits(e, paths, task)
        if h:
            rank = scores.get(e["id"], 0.0) * v.near.get(e["id"], 1.0) + len(h) + (0.5 if e["kind"] == "action" else 0)
            matched.append((rank, e, h))
    matched.sort(key=lambda x: (-x[0], x[1]["id"]))

    shown, pointers, owners = [], [], set()
    for _rank, e, h in matched:
        if seen is not None and e["id"] in seen:
            pointers.append(pointer(e, " (already shown earlier in this session)"))
            if e["kind"] == "action":
                owners.add(owner_of(e))  # the contract behind an action already shown stays a pointer
        elif len(shown) >= TOP_K:
            pointers.append(pointer(e))
        elif e["kind"] != "action" and owner_of(e) in owners:
            # An action is the direct answer; the same provider's prose is background, one line.
            pointers.append(pointer(e, " (same provider as the action; read it for the background)"))
        else:
            if e["kind"] == "action":
                block = f"\n## Action: {e['title']} (`{e['id']}`; matched {', '.join(h)}){label(e)}\n\n{action_text(e)}\n"
            else:
                block = (f"\n## {e['title']} (`{e['id']}`, {e['kind']}; matched {', '.join(h)}){label(e)}\n\n"
                         f"{best_text(e, task)}\n")
            if emit(block):
                shown.append(e)
                if e["kind"] == "action":
                    owners.add(owner_of(e))
                if seen is not None:
                    seen.add(e["id"])
            else:
                pointers.append(pointer(e, f" (applies here but did not fit: `okt get {e['id']}`)"))

    listed = {e["id"] for e in shown} | {e["id"] for _r, e, _h in matched}
    if task and not matched:
        # No author-declared trigger matched, so fall back to search. A result earns a line if it covers
        # most of the task's meaningful words, or contains a word so rare in the graph that it names the
        # entry (a product or repo name). One shared common word is not a match.
        chain_ids = {n["id"] for n in v.chain}
        own = {v.repo["id"]} if v.repo else set()  # a pointer to the asking repo itself tells it nothing
        cov, named = coverage(g.index, task), distinctive(g, task)
        extra = [e for _s, e in ranked(v, task, limit=8)
                 if (cov.get(e["id"], 0) >= 0.6 or e["id"] in named) and e["id"] not in chain_ids | own
                 and e["kind"] not in ("node", "owner") and e.get("inherit") != "always"][:3]
        # The agent asked, and the best match is a contract the task names or mostly describes: answer
        # with its brief, marked as a search match. Only contracts, which exist to be read by other repos;
        # a provider's internal guides stay pointers. Triggers still only fire for entries this repo can
        # see, so no repo can push text into another's sessions; this only answers a direct question.
        top = extra[0] if extra else None
        if top and top["kind"] == "contract" and (top["id"] in named or cov.get(top["id"], 0) >= 0.8) \
                and not (seen is not None and top["id"] in seen):
            uses = "" if not v.repo else (" If this repo relies on it, list it under `consumes` in "
                                            f"{core.org().manifest_dir}/repo.yaml.")
            if emit(f"\n## {top['title']} (`{top['id']}`, {top['kind']}; search match){label(top)}\n\n"
                    f"{best_text(top, task)}\n{uses.strip()}\n"):
                shown.append(top)
                extra = extra[1:]
                if seen is not None:
                    seen.add(top["id"])
        providers = {e.get("provider") for e in shown}
        pointers += [pointer(e, f" (search match){label(e)}") for e in extra if e["id"] not in providers]
    if pointers:
        block = "\n## Also relevant (`okt get <id>`)\n\n" + "\n".join(pointers) + "\n"
        if not emit(block):
            out.append(block[:max(budget, 0)] + "\n…(truncated: raise --budget)\n")
    elif not shown:
        emit("\nNothing in the org graph matches this. Try `okt search <words>` or `okt catalog`.\n")
    return "".join(out)


def context_text(g: Graph, repo_full: str | None, task: str = "", paths: list[str] | None = None,
                 budget: int = DEFAULT_BUDGET, seen: set[str] | None = None, setup_needed: bool = False) -> str:
    """No task and no paths: the session-start index. Otherwise: the answer for that task."""
    if not task and not paths:
        return start_text(g, repo_full, budget, setup_needed)
    return answer_text(g, repo_full, task, paths, budget, seen)


def catalog_text(g: Graph, repo_full: str | None) -> str:
    """Everything this repo can use, one line each. On demand only: never sent at session start."""
    v = view(g, repo_full)
    lines = [header(v).rstrip()]
    for e in v.artifacts:
        trig = f" (when: {', '.join(e['when'])})" if e.get("when") else ""
        always = " [always]" if e.get("inherit") == "always" else ""
        lines.append(pointer(e, f"{always}{trig}{label(e)}"))
    lines += [f"- `{n['id']}` [related node]: {n['summary']}" for n in v.related]
    if v.registered:
        lines += [f"- `{c['id']}` [child node]: {c['summary']}" for c in g.children(v.chain[-1]["id"])]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- rules delivered when a file is touched

def touch_text(g: Graph, repo_full: str | None, rel_path: str, seen: set[str], limit: int = 700) -> str:
    """Rules and contracts whose `path:` triggers match a file being edited, once per session each."""
    v = view(g, repo_full)
    parts = []
    for e in v.artifacts:
        if e["id"] in seen or e["kind"] == "action" or not hits(e, [rel_path], ""):
            continue
        text = f"Org {e['kind']} for `{rel_path}`: {e['title']} (`{e['id']}`). {e.get('brief') or e['summary']}"
        if sum(map(len, parts)) + len(text) > limit:
            break
        parts.append(text)
        seen.add(e["id"])
    return "\n".join(parts)


def cmd_catalog(args) -> int:
    sys.stdout.write(catalog_text(load_graph(), resolve_repo(args.repo)))
    return 0


def signature_of(e: dict) -> str:
    from .actions import signature
    return signature(action_from(e))


def cmd_context(args) -> int:
    g = load_graph()
    # Session start in a checkout with no AGENTS.md: point the agent at the setup runbook first.
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    top = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    setup_needed = args.repo == "auto" and top is not None and not (top / "AGENTS.md").exists()
    sys.stdout.write(context_text(g, resolve_repo(args.repo), args.task or "", args.path or [], args.budget,
                                  setup_needed=setup_needed))
    return 0


# ---------------------------------------------------------------- lookups

HOUSE_STYLE = "house-style"  # the root unit every org's UI work reads (docs/MULTI-ORG.md, "The plugin split")


def get_text(g: Graph, ident: str) -> str | None:
    e = g.get(ident)
    if e is None or e["kind"] == "owner":
        return None
    lines = []
    if e["kind"] == "node":
        lines.append(f"# {e['title']} (`{e['id']}`)\n\n{e['body']}\n")
        units = [x for x in g.in_node(e["id"]) if x["kind"] != "action"]
        acts = [x for x in g.in_node(e["id"]) if x["kind"] == "action"]
        repos = g.repos_in(e["id"])
        if units:
            lines.append("Units:")
            lines += [f"- `{u['id']}` [{u['kind']}, {u.get('inherit')}]: {u['summary']}" for u in units]
        if acts:
            lines.append("Actions:")
            lines += [f"- `{a['id']}` [{a['status']}]: {a['summary']}" for a in acts]
        if repos:
            lines.append("Repos:")
            lines += [f"- `{r['id']}` [{r['status']}]: {r['summary']}" for r in repos]
        kids = g.children(e["id"])
        if kids:
            lines.append("Children:")
            lines += [f"- `{c['id']}`: {c['summary']}" for c in kids]
    elif e["kind"] == "repo":
        lines.append(f"# {e['full']} (`{e['id']}`, repo, {e['status']}){label(e)}\n\n{e['summary']}\n")
        lines.append(f"Node: `{e['node']}`" if e.get("node") else "Node: none (unregistered)")
        if e.get("owners"):
            lines.append(f"Owners: {', '.join(e['owners'])}")
        prov_ = g.provided_by(e["id"])
        if prov_:
            lines.append("Provides:")
            lines += [f"- `{p['id']}` [{p['kind']}]: {p['summary']}" for p in prov_]
        if e.get("consumes"):
            lines.append("Consumes:")
            lines += [f"- `{c}`" for c in e["consumes"]]
        users = dependents(g, e["id"], transitive=False)
        if users:
            lines.append("Used by: " + ", ".join(f"`{u}`" for u in users))
    elif e["kind"] == "action":
        lines.append(f"# {e['title']} (`{e['id']}`, action){label(e)}\n\n{e['summary']}\n\n{signature_of(e)}")
    else:
        lines.append(f"# {e['title']} (`{e['id']}`, {e['kind']}){label(e)}\n\n{e['body']}")
        p = g.provider(e["id"])
        users = [s for s in g.inn[e["id"]]["consumes"]]
        if p:
            lines.append(f"\nProvided by `{p['id']}`." + (f" Used by: {', '.join(f'`{u}`' for u in users)}." if users else ""))
    if e["id"] == HOUSE_STYLE:
        # The org's UI skills come with the house style, so a session with only the MCP tool (okt_get) finds them.
        lines.append("\n" + ui_skills_text().rstrip("\n"))
    return "\n".join(lines) + "\n"


def cmd_get(args) -> int:
    text = get_text(load_graph(), args.id)
    if text is None:
        print(f"okt: no entity {args.id!r}; try `okt search`", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


NO_UI_SKILLS = "No org UI skills: build with the platform's conventions and the house style (`okt get house-style`)."


def ui_skills_text() -> str:
    """The org's UI skills from okt.org.json, which the SDLC plugin's ship and task-intake use for screens."""
    skills = core.org().ui_skills
    if not skills:
        return NO_UI_SKILLS + "\n"
    return "".join([f"The {core.org().title} UI skills (okt.org.json):\n"] + [f"- {r}: {c}\n" for r, c in skills])


def cmd_ui_skills(args) -> int:
    sys.stdout.write(ui_skills_text())
    return 0


def search_lines(g: Graph, query: str, repo_full: str | None, limit: int = 10,
                 kinds: set[str] | None = None) -> list[str]:
    v = view(g, repo_full)
    return [f"- `{e['id']}` [{e['kind']}]: {e['summary']}{label(e)}" for _s, e in ranked(v, query, kinds, limit)]


def cmd_search(args) -> int:
    lines = search_lines(load_graph(), " ".join(args.query), resolve_repo(getattr(args, "repo", None)), args.limit)
    print("\n".join(lines)) if lines else None
    return 0 if lines else 1


def cmd_where(args) -> int:
    r = load_graph().repo(args.repo)
    if not r or not r.get("node"):
        print(f"okt: {args.repo} is not registered in the tree", file=sys.stderr)
        return 1
    print(r["node"])
    return 0


def cmd_tree(args) -> int:
    g = load_graph()

    def show(n: dict, depth: int):
        pad = "  " * depth
        print(f"{pad}{n['id'].rsplit('/', 1)[-1] if n['id'] != ROOT_ID else '/'}: {n['summary']}")
        for e in g.in_node(n["id"]):
            mark = ">" if e["kind"] == "action" else "*" if e.get("inherit") == "always" else "-"
            extra = f", {e['status']} -> {e['target_repo']}" if e["kind"] == "action" else ""
            print(f"{pad}  {mark} {e['id'].rsplit('/', 1)[-1]} ({e['kind']}{extra})")
        for r in g.repos_in(n["id"]):
            print(f"{pad}  @ {r['full']} [{r['status']}]")
            for p in g.provided_by(r["id"]):
                print(f"{pad}      {'>' if p['kind'] == 'action' else '-'} {p['id']} ({p['kind']})")
        for c in g.children(n["id"]):
            show(c, depth + 1)
    show(g.entities[ROOT_ID], 0)
    loose = [e for e in g.entities.values() if e["kind"] == "repo" and not e.get("node")]
    if loose:
        print("unregistered repos:")
        for r in loose:
            print(f"  @ {r['full']} [{r['status']}]: {r['summary']}")
    return 0


# ---------------------------------------------------------------- graph questions

def dependents(g: Graph, ident: str, transitive: bool = True) -> list[str]:
    """Repo ids that depend on ident (a repo, contract, or action), nearest first."""
    targets = [ident] + ([p["id"] for p in g.provided_by(ident)] if g.get(ident, "repo") else [])
    out, todo = [], list(targets)
    while todo:
        t = todo.pop(0)
        for user in sorted(g.inn[t]["consumes"]):
            if user not in out and user != ident:
                out.append(user)
                if transitive:
                    todo += [user] + [p["id"] for p in g.provided_by(user)]
    return out


def cmd_who_provides(args) -> int:
    g = load_graph()
    v = view(g, resolve_repo(args.repo))
    res = ranked(v, " ".join(args.query), {"contract", "action", "repo"}, args.limit)
    if not res:
        print("okt: nothing matches; try `okt search`", file=sys.stderr)
        return 1
    for _s, e in res:
        p = g.provider(e["id"])
        by = f" — provided by `{p['id']}`" if p else (f" — tree node `{e['node']}`" if e.get("node") and e["kind"] != "repo" else "")
        print(f"- `{e['id']}` [{e['kind']}]: {e['summary']}{by}{label(e)}")
    return 0


def cmd_deps(args) -> int:
    g = load_graph()
    full = resolve_repo(args.repo)
    r = g.repo(full)
    if r is None:
        print(f"okt: {full} is not in the graph; run `make sync`", file=sys.stderr)
        return 1
    direct = r.get("consumes", [])
    print(f"{r['full']} uses:" if direct else f"{r['full']} declares no dependencies (`consumes` in {core.org().manifest_dir}/repo.yaml)")
    for c in direct:
        e, p = g.get(c), g.provider(c)
        print(f"- `{c}`" + (f": {e['summary']}" if e else " (missing!)") + (f" — from `{p['id']}`" if p else ""))
    indirect = [x for x in deps_of(g, r["id"]) if x not in direct and g.get(x) and g.get(x)["kind"] != "repo"]
    if args.transitive and indirect:
        print("indirectly:")
        for c in indirect:
            p = g.provider(c)
            print(f"- `{c}`" + (f" — from `{p['id']}`" if p else ""))
    return 0


def cmd_impact(args) -> int:
    g = load_graph()
    e = g.get(args.id)
    if e is None:
        print(f"okt: no entity {args.id!r}", file=sys.stderr)
        return 1
    direct = dependents(g, e["id"], transitive=False)
    allr = dependents(g, e["id"], transitive=True)
    if not allr:
        print(f"`{e['id']}`: no repo declares a dependency on it (check `consumes` in their manifests)")
        return 0
    print(f"Changing `{e['id']}` affects:")
    for rid in allr:
        r = g.entities[rid]
        print(f"- `{rid}` ({'direct' if rid in direct else 'indirect'}): {r.get('summary', '')}"
              + (f" — owners {', '.join(r['owners'])}" if r.get("owners") else ""))
    return 0


def cmd_path(args) -> int:
    g = load_graph()
    a, b = g.repo(args.a), g.repo(args.b)
    for name, r in ((args.a, a), (args.b, b)):
        if r is None:
            print(f"okt: {name} is not in the graph", file=sys.stderr)
            return 1
    ca, cb = [n["id"] for n in g.chain(a.get("node"))], [n["id"] for n in g.chain(b.get("node"))]
    lca = [x for x, y in zip(ca, cb) if x == y][-1]
    print(f"{a['full']}: {' > '.join(ca)}\n{b['full']}: {' > '.join(cb)}")
    print(f"Nearest shared node: `{lca}` (knowledge both need belongs here)")
    between = [(x, y, c) for x, y in ((a, b), (b, a)) for c in x.get("consumes", [])
               if (p := g.provider(c)) and p["id"] == y["id"]]
    if between:
        print("Contracts between them:")
        for x, y, c in between:
            print(f"- `{x['id']}` uses `{c}` from `{y['id']}`")
    else:
        print("Contracts between them: none declared")
    return 0


# ---------------------------------------------------------------- actions

def visible_action_entities(g: Graph, repo_full: str | None) -> list[dict]:
    return [e for e in view(g, repo_full).artifacts if e["kind"] == "action"]


def cmd_action(args) -> int:
    from .actions import InputError, apply_plan, coerce_cli, plan_action, signature
    g = load_graph()
    if args.action_cmd == "list":
        ents = sorted((e for e in g.entities.values() if e["kind"] == "action"), key=lambda e: e["id"]) \
            if args.all else visible_action_entities(g, resolve_repo(args.repo))
        for e in ents:
            print(f"- `{e['id']}` [{e['status']}] → {e['target_repo']}: {e['summary']}{label(e)}")
        return 0
    e = g.get(args.id, "action")
    if e is None:
        print(f"okt: no action {args.id!r}; try `okt action list --all`", file=sys.stderr)
        return 1
    a = action_from(e)
    if args.action_cmd == "show":
        import shlex
        print(f"# {a.title} (`{a.id}`, action){label(e)}\n\n{a.summary}\n\n{signature(a)}")
        print(f"\nExample:\n  okt action plan {a.id} " + " ".join(
            "--set " + shlex.quote(f"{k}={','.join(v) if isinstance(v, list) else v}")
            for k, v in a.spec.get("example", {}).items()))
        return 0
    try:
        given = json.loads(Path(args.input).read_text()) if args.input else {}
        if not isinstance(given, dict):
            raise InputError("--input must hold a JSON object")
        given.update(coerce_cli(a, args.set or []))
        plan = plan_action(a, given)
    except (InputError, OSError, json.JSONDecodeError) as err:
        print(f"okt: invalid input for {a.id}: {err}", file=sys.stderr)
        return 2
    if args.action_cmd == "plan":
        print(json.dumps(plan, indent=2))
        return 0
    return apply_plan(a, plan, Path(args.checkout), args.allow_draft, args.base)
