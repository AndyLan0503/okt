"""Core model of the knowledge tree: parsing, nodes, units, loading, matching, and tree validation."""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .org import Org, OrgError, load as load_org  # noqa: F401 (OrgError is re-exported)

# The engine's own folder: the one holding tools/. In a content repo it is the `engine/` submodule. The path as found,
# so an `engine` that is a link to a local engine checkout still sits in the content repo that links it.
ENGINE_DIR = Path(os.path.abspath(__file__)).parent.parent.parent


def _submodule(d: Path) -> bool:
    """`d` is a submodule's checkout: its .git is a file into the superproject's git folder (`.../modules/...`)."""
    try:
        return (d / ".git").is_file() and "/modules/" in (d / ".git").read_text(errors="replace").replace("\\", "/")
    except OSError:
        return False


def searched(start: Path) -> list[Path]:
    """The folders `find_root` looks in, nearest first: from `start` upward to the first git repository root, so the
    search never climbs out of a repo. It passes `start` when that is a submodule's checkout, a link, or a repo of its
    own whose parent holds okt.org.json (an engine cloned in place): the engine at `<content>/engine/`."""
    out = []
    for d in (start, *start.parents):
        out.append(d)
        if (d / "okt.org.json").is_file():
            break
        if (d / ".git").exists() and not (d == start and (_submodule(d) or d.is_symlink()
                                                          or (d.parent / "okt.org.json").is_file())):
            break
    return out


def find_root(start: Path) -> Path | None:
    """The nearest folder, from `start` upward, that holds the org config: the content repo the engine serves."""
    found = searched(start)[-1]
    return found if (found / "okt.org.json").is_file() else None


# The content checkout: OKT_ROOT when set, else the nearest folder above the engine that holds okt.org.json. The
# router sets OKT_ROOT to the org's checkout when it runs that org's installed engine (docs/MULTI-ORG.md). With
# neither, ROOT is the engine's folder and every command that reads the org fails, naming the file it looked for.
# OKT_HOME only helps callers find the tools.
ROOT = (Path(os.environ["OKT_ROOT"]).resolve() if os.environ.get("OKT_ROOT")
        else find_root(ENGINE_DIR) or find_root(ENGINE_DIR.resolve()) or ENGINE_DIR)
TREE = ROOT / "tree"
CATALOG = ROOT / "catalog"
GRAPH = ROOT / "graph.json"
INDEX = ROOT / "index.json"
_ORG: dict[Path, "Org"] = {}


def set_root(root: Path) -> Path:
    """Point every path at another checkout (tests, scratch trees). Returns the previous root."""
    global ROOT, TREE, CATALOG, GRAPH, INDEX
    prev = ROOT
    ROOT = Path(root)
    TREE, CATALOG, GRAPH, INDEX = ROOT / "tree", ROOT / "catalog", ROOT / "graph.json", ROOT / "index.json"
    return prev


def org() -> "Org":
    """The org this checkout serves, from its okt.org.json. Raises OrgError when it is missing or invalid."""
    if ROOT not in _ORG:
        if ROOT == ENGINE_DIR and not (ROOT / "okt.org.json").is_file() and not os.environ.get("OKT_ROOT"):
            looked = searched(ENGINE_DIR)
            where = (f"in {ENGINE_DIR}" if len(looked) == 1 else
                     f"in {ENGINE_DIR} or the folders above it up to {looked[-1]}")
            raise OrgError(f"no okt.org.json {where} (the search stops at a git repository root): the engine "
                           "serves the content repo that holds it (as a submodule, link or clone at engine/), or the "
                           "one OKT_ROOT names; see docs/MULTI-ORG.md")
        _ORG[ROOT] = load_org(ROOT)
    return _ORG[ROOT]

# The units the engine names by id (`okt get <id>`, the session start, `okt standard`, the SDLC plugin): the contract
# an org's tree provides at its root node (docs/MULTI-ORG.md, "What an org's tree provides"). `okt build` warns for
# each one missing there.
# templates/content/tree/ holds a starter for each.
EXPECTED_UNITS = {
    "working-agreement": "the rules every session in the org's repos follows; the AGENTS.md `okt standard` writes points to it",
    "agent-guardrails": "the org repo standard and what the org guard refuses; `okt standard check` points to it",
    "new-repo": "the runbook that sets up a new repo; the session start and `okt standard` point to it",
    "sdlc": "how changes ship with the SDLC plugin; the AGENTS.md section `okt standard` writes points to it",
    "house-style": "the look every app's UI shares, with its scoring rubric; UI work and design review read it",
}

KINDS = {"node", "rule", "guide", "decision", "contract", "glossary", "runbook", "reference"}
INHERIT = {"always", "on-demand"}
NODE_REQUIRED = ("kind", "title", "summary", "owners")
UNIT_REQUIRED = ("kind", "title", "summary", "inherit", "owners", "review_by")
# Characters for one `okt context` answer. Small on purpose: an answer shows the best one or two matches
# as briefs or single sections, and points at the rest.
DEFAULT_BUDGET = 4000
ACTIONS_DIR = "actions"


# ---------------------------------------------------------------- parsing

def parse_scalar(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [parse_scalar(x) for x in split_inline(inner)] if inner else []
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def split_inline(s: str) -> list[str]:
    out, buf, quote = [], "", None
    for ch in s:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote, buf = ch, buf + ch
        elif ch == ",":
            out.append(buf)
            buf = ""
        else:
            buf += ch
    out.append(buf)
    return [x.strip() for x in out if x.strip()]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """A small YAML subset: `key: scalar`, `key: [a, b]`, block lists, and `#` comment lines.

    `#` inside a value is kept as text; there are no trailing comments.
    """
    if not text.startswith("---\n"):
        return {}, text
    m = re.search(r"^---[ \t]*$", text[4:], re.M)
    if m is None:
        raise ValueError("unterminated frontmatter")
    head, rest = text[4:4 + m.start()], text[4 + m.end():]
    meta: dict = {}
    key = None
    for lineno, line in enumerate(head.splitlines(), 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^\s+-\s+(.*)$", line)
        if m and key is not None:
            if not isinstance(meta[key], list):
                meta[key] = []
            meta[key].append(parse_scalar(m.group(1)))
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not m:
            raise ValueError(f"frontmatter line {lineno}: cannot parse {line!r}")
        key, value = m.group(1), m.group(2)
        meta[key] = parse_scalar(value) if value.strip() else []
    body = rest.lstrip("\n")
    return meta, body


# ---------------------------------------------------------------- model

@dataclass
class Unit:
    id: str
    path: Path
    meta: dict
    body: str

    @property
    def kind(self) -> str: return self.meta.get("kind", "")
    @property
    def title(self) -> str: return self.meta.get("title", self.id)
    @property
    def summary(self) -> str: return self.meta.get("summary", "")
    @property
    def inherit(self) -> str: return self.meta.get("inherit", "on-demand")
    @property
    def when(self) -> list[str]: return as_list(self.meta.get("when"))


@dataclass
class Node:
    id: str  # "" for the root
    path: Path
    meta: dict
    body: str
    units: list[Unit] = field(default_factory=list)
    actions: list["Action"] = field(default_factory=list)
    children: list["Node"] = field(default_factory=list)
    parent: "Node | None" = None

    @property
    def title(self) -> str: return self.meta.get("title", self.id or "root")
    @property
    def summary(self) -> str: return self.meta.get("summary", "")
    @property
    def repos(self) -> list[str]: return [r.lower() for r in as_list(self.meta.get("repos"))]
    @property
    def related(self) -> list[str]: return as_list(self.meta.get("related"))

    def chain(self) -> list["Node"]:
        out, n = [], self
        while n is not None:
            out.append(n)
            n = n.parent
        return out[::-1]


def as_list(v) -> list:
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


@dataclass
class Action:
    """A typed contract: inputs with a schema, rendered into a PR against the provider repo."""
    id: str
    path: Path  # the action directory
    spec: dict
    node: "Node | None" = None  # set for actions defined in the tree
    repo: str = ""  # OWNER/NAME, set for actions a repo publishes in its manifest directory

    @property
    def kind(self) -> str: return "action"
    @property
    def title(self) -> str: return self.spec.get("title", self.id)
    @property
    def summary(self) -> str: return self.spec.get("summary", "")
    @property
    def when(self) -> list[str]: return as_list(self.spec.get("when"))
    @property
    def status(self) -> str: return self.spec.get("status", "draft")
    @property
    def target_repo(self) -> str: return str(self.spec.get("target_repo") or self.repo).lower()
    @property
    def inputs(self) -> dict: return self.spec.get("inputs") or {}
    @property
    def body(self) -> str:
        from .actions import signature
        return signature(self)


def node_label(node_id: str) -> str:
    return node_id or "/"


def load_tree(root: Path | None = None) -> tuple[Node, list[str]]:
    root = root or TREE
    errors: list[str] = []

    def load(dirpath: Path, node_id: str, parent: Node | None) -> Node | None:
        node_file = dirpath / "NODE.md"
        if not node_file.exists():
            errors.append(f"{rel(dirpath)}: directory has no NODE.md")
            return None
        try:
            meta, body = parse_frontmatter(node_file.read_text())
        except ValueError as e:
            errors.append(f"{rel(node_file)}: {e}")
            meta, body = {}, ""
        node = Node(node_id, node_file, meta, body, parent=parent)
        for f in sorted(dirpath.glob("*.md")):
            if f.name == "NODE.md":
                continue
            uid = f"{node_id}/{f.stem}" if node_id else f.stem
            try:
                umeta, ubody = parse_frontmatter(f.read_text())
            except ValueError as e:
                errors.append(f"{rel(f)}: {e}")
                continue
            node.units.append(Unit(uid, f, umeta, ubody))
        actions_dir = dirpath / ACTIONS_DIR
        if actions_dir.is_dir():
            for d in sorted(p for p in actions_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
                aid = f"{node_id}/{d.name}" if node_id else d.name
                spec_file = d / "action.json"
                try:
                    spec = json.loads(spec_file.read_text())
                except FileNotFoundError:
                    errors.append(f"{rel(d)}: action directory has no action.json")
                    continue
                except json.JSONDecodeError as e:
                    errors.append(f"{rel(spec_file)}: invalid JSON: {e}")
                    continue
                node.actions.append(Action(aid, d, spec, node))
        for d in sorted(p for p in dirpath.iterdir()
                        if p.is_dir() and not p.name.startswith((".", "_")) and p.name != ACTIONS_DIR):
            child = load(d, f"{node_id}/{d.name}" if node_id else d.name, node)
            if child:
                node.children.append(child)
        return node

    root_node = load(root, "", None)
    if root_node is None:
        raise SystemExit(f"okt: no tree at {root}")
    return root_node, errors


def walk(node: Node):
    yield node
    for c in node.children:
        yield from walk(c)


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def find(root: Node, ident: str) -> "Node | Unit | Action | None":
    ident = ident.strip("/")
    for n in walk(root):
        if n.id == ident:
            return n
        for u in [*n.units, *n.actions]:
            if u.id == ident:
                return u
    return None


def node_for_repo(root: Node, repo: str) -> Node | None:
    repo = repo.lower()
    for n in walk(root):
        if repo in n.repos:
            return n
    return None


def detect_repo(cwd: str = ".") -> str | None:
    try:
        url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return repo_from_url(url)


def repo_from_url(url: str) -> str | None:
    m = re.search(r"[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


# ---------------------------------------------------------------- matching

def matches(unit: "Unit | Action", paths: list[str], task: str) -> list[str]:
    hits = []
    task_l = task.lower()
    for trig in unit.when:
        trig = str(trig)
        if trig.startswith("path:"):
            pat = trig[5:]
            if any(fnmatch.fnmatch(p, pat) for p in paths):
                hits.append(trig)
        # Whole words, allowing a plural on the last one: "gcp project" matches "gcp projects".
        elif task_l and re.search(rf"(?<!\w){re.escape(trig.lower())}(?:s|es)?(?!\w)", task_l):
            hits.append(trig)
    return hits




# ---------------------------------------------------------------- tree validation

# A starter's placeholder (templates/content/tree/) left in: `<` and a capital in a title, summary or brief (`<Org
# title>`; a lower-case `<name>` there is a pattern the text teaches), and anything in `<>` in owners or review_by.
PLACEHOLDER = re.compile(r"<[A-Z][^<>\n]*>")
ANY_PLACEHOLDER = re.compile(r"<[^<>\n]+>")


def placeholders(meta: dict, prose: tuple[str, ...], f: str) -> list[str]:
    """A warning for each placeholder left in `meta`'s `prose` keys, owners and review_by."""
    out = []
    for key, pattern in [(k, PLACEHOLDER) for k in prose] + [("owners", ANY_PLACEHOLDER), ("review_by", ANY_PLACEHOLDER)]:
        value = meta.get(key)
        for m in pattern.findall(" ".join(map(str, value)) if isinstance(value, list) else str(value or "")):
            out.append(f"{f}: `{key}` holds the placeholder {m}; write the org's own")
    return out


def validate(today: dt.date | None = None) -> tuple[list[str], list[str]]:
    from .actions import tool_name, validate_action
    today = today or dt.date.today()
    root, errors = load_tree()
    warnings: list[str] = []
    repo_owner: dict[str, str] = {}
    tool_names: dict[str, str] = {}
    for n in walk(root):
        f = rel(n.path)
        for k in NODE_REQUIRED:
            if not n.meta.get(k):
                errors.append(f"{f}: missing `{k}`")
        if n.meta.get("kind") not in (None, "", "node"):
            errors.append(f"{f}: NODE.md must have kind: node")
        warnings += placeholders(n.meta, ("title", "summary") if n.parent is None else (), f)
        for r in n.repos:
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", r):
                errors.append(f"{f}: repo {r!r} is not OWNER/NAME")
            if r in repo_owner:
                errors.append(f"{f}: repo {r} is already bound to `{repo_owner[r]}`; a repo has one home node")
            repo_owner[r] = node_label(n.id)
        for r in n.related:
            if not isinstance(find(root, r), Node):
                errors.append(f"{f}: related `{r}` is not a node")
        for u in n.units:
            uf = rel(u.path)
            for k in UNIT_REQUIRED:
                if not u.meta.get(k):
                    errors.append(f"{uf}: missing `{k}`")
            if u.kind and u.kind not in KINDS - {"node"}:
                errors.append(f"{uf}: unknown kind {u.kind!r} (one of {', '.join(sorted(KINDS - {'node'}))})")
            if u.inherit not in INHERIT:
                errors.append(f"{uf}: inherit must be one of {sorted(INHERIT)}")
            if u.inherit == "on-demand" and not u.when:
                warnings.append(f"{uf}: on-demand unit has no `when` triggers; agents only find it by search")
            # An always rule is sent to every session as its one-line summary; that line is the rule.
            if u.inherit == "always" and len(u.summary) > 200:
                errors.append(f"{uf}: an `always` rule's summary is sent to every session; keep it to 200 "
                              f"characters (it is {len(u.summary)})")
            if len(str(u.meta.get("brief", "") or "")) > 400:
                errors.append(f"{uf}: `brief` is over 400 characters")
            warnings += placeholders(u.meta, ("title", "summary", "brief"), uf)
            rb = u.meta.get("review_by")
            if rb and not ANY_PLACEHOLDER.search(str(rb)):
                try:
                    if dt.date.fromisoformat(str(rb)) < today:
                        warnings.append(f"{uf}: review_by {rb} has passed; re-verify or update it")
                except ValueError:
                    errors.append(f"{uf}: review_by {rb!r} is not YYYY-MM-DD")
            for target in re.findall(r"\]\((?!https?:|#|mailto:)([^)\s]+)\)", u.body):
                if not (u.path.parent / target.split("#")[0]).exists():
                    errors.append(f"{uf}: broken link {target}")
        for a in n.actions:
            other = tool_names.setdefault(tool_name(a.id), a.id)
            if other != a.id:
                errors.append(f"{rel(a.path)}: MCP tool name {tool_name(a.id)} collides with `{other}`; shorten the id")
        unit_ids = {u.id for u in n.units}
        for a in n.actions:
            if a.id in unit_ids:
                errors.append(f"{rel(a.path)}: action id `{a.id}` collides with a unit of the same name")
            ae, aw = validate_action(a, root, today)
            errors += ae
            warnings += aw
    return errors, warnings


def cmd_validate(args) -> int:
    errors, warnings = validate()
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    failed = bool(errors) or (args.strict and bool(warnings))
    print(f"okt validate: {len(errors)} error(s), {len(warnings)} warning(s)"
          + (" [strict]" if args.strict else ""))
    return 1 if failed else 0


