"""What a repo publishes about itself in the org's manifest directory (okt.org.json): the manifest, its contracts, and its actions.

The same loader validates a repo's own manifest directory (`okt manifest check`), what `okt sync` collects,
and what `okt build` reads from catalog/, so a repo that passes its own check always syncs.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import core
from .core import Action, Unit, as_list, parse_frontmatter



def manifest_dir() -> str:
    """Where the org's repos publish, from the org config: `.acme` for acme."""
    return core.org().manifest_dir
MANIFEST_FILE = "repo.yaml"
SCHEMA_VERSION = 1
FIELDS = {"schema", "summary", "owners", "node", "aliases", "provides", "consumes", "managed", "description"}
MAX_FILE_BYTES = 256 * 1024
MAX_REPO_BYTES = 2 * 1024 * 1024
CONTRACT_REQUIRED = ("kind", "title", "summary", "owners", "review_by")
ID_RE = re.compile(r"^@[\w.-]+/[\w.-]+$|^[a-z0-9][\w./-]*$")
NAME_RE = re.compile(r"^[\w.-]+$")


@dataclass
class Published:
    repo: str  # OWNER/NAME
    manifest: dict
    contracts: list[Unit] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # paths relative to the manifest directory that make up the publication
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def name(self) -> str: return self.repo.split("/")[-1]
    @property
    def managed(self) -> bool: return self.manifest.get("managed") not in (False, "false")
    @property
    def node(self) -> str: return str(self.manifest.get("node", "") or "").strip("/")
    @property
    def summary(self) -> str:
        v = self.manifest.get("summary", "")
        return v if isinstance(v, str) else ""
    @property
    def consumes(self) -> list[str]: return [str(x) for x in as_list(self.manifest.get("consumes"))]


def parse_yaml(text: str) -> dict:
    """The manifest uses the same YAML subset as unit frontmatter."""
    meta, _ = parse_frontmatter("---\n" + text.rstrip("\n") + "\n---\n")
    return meta


def repo_id(name_or_full: str) -> str:
    return "@" + name_or_full.split("/")[-1].lower()


def artifact_id(repo: str, name: str) -> str:
    return f"{repo_id(repo)}/{name}"


def _inside(base: Path, rel_path: str) -> Path | None:
    """The path under base, or None if it escapes base or passes through a symlink."""
    if not Path(rel_path).parts or rel_path.startswith(("/", "~")) or ".." in Path(rel_path).parts:
        return None
    p = base
    for part in Path(rel_path).parts:
        p = p / part
        if p.is_symlink():
            return None
    return p


def load_published(base: Path, repo: str, today: dt.date | None = None) -> Published:
    """Load and validate a publication rooted at base (a repo's manifest directory, or catalog/<repo>/)."""
    from .actions import tool_name, validate_action
    today = today or dt.date.today()
    pub = Published(repo=repo.lower(), manifest={})
    f = core.rel(base / MANIFEST_FILE)
    mf = base / MANIFEST_FILE
    if not mf.is_file() or mf.is_symlink():
        pub.errors.append(f"{f}: missing (run `okt manifest init`)")
        return pub
    try:
        pub.manifest = parse_yaml(mf.read_text())
    except (ValueError, UnicodeDecodeError) as e:
        pub.errors.append(f"{f}: {e}")
        return pub
    pub.files.append(MANIFEST_FILE)
    m = pub.manifest
    if str(m.get("schema", "")) != str(SCHEMA_VERSION):
        pub.errors.append(f"{f}: schema must be {SCHEMA_VERSION} (got {m.get('schema')!r})")
    if not pub.summary.strip():
        pub.errors.append(f"{f}: `summary` is required (one line other repos route on)")
    elif len(pub.summary) > 300:
        pub.warnings.append(f"{f}: summary is {len(pub.summary)} chars; keep it to one line")
    for k in sorted(set(m) - FIELDS):
        pub.warnings.append(f"{f}: unknown field `{k}`")
    for k in ("owners", "aliases", "provides", "consumes"):
        if k in m and not isinstance(m[k], list):
            pub.errors.append(f"{f}: `{k}` must be a list")
    if pub.managed and not as_list(m.get("owners")):
        pub.warnings.append(f"{f}: no `owners`; other repos won't know whom to ask")
    if pub.node and not re.fullmatch(r"[a-z0-9][\w./-]*", pub.node):
        pub.errors.append(f"{f}: node {pub.node!r} is not a tree path")
    for c in pub.consumes:
        if not ID_RE.match(c):
            pub.errors.append(f"{f}: consumes {c!r} is not an id (`@repo/name` or a tree path)")

    total = 0
    tools: dict[str, str] = {}
    for entry in [str(x) for x in as_list(m.get("provides")) if isinstance(m.get("provides"), list)]:
        entry = entry.strip().rstrip("/")
        target = _inside(base, entry)
        if target is None:
            pub.errors.append(f"{f}: provides {entry!r} must be a relative path inside {manifest_dir()}/ (no .., no symlinks)")
            continue
        parts = Path(entry).parts
        if parts[0] == "contracts" and len(parts) == 2 and entry.endswith(".md"):
            if not target.is_file():
                pub.errors.append(f"{f}: provides {entry!r} does not exist")
                continue
            total += target.stat().st_size
            if target.stat().st_size > MAX_FILE_BYTES:
                pub.errors.append(f"{core.rel(target)}: larger than {MAX_FILE_BYTES} bytes")
                continue
            try:
                meta, body = parse_frontmatter(target.read_text())
            except (ValueError, UnicodeDecodeError) as e:
                pub.errors.append(f"{core.rel(target)}: {e}")
                continue
            uid = artifact_id(repo, target.stem)
            for k in CONTRACT_REQUIRED:
                if not meta.get(k):
                    pub.errors.append(f"{core.rel(target)}: missing `{k}`")
            if meta.get("kind") and meta.get("kind") != "contract":
                pub.errors.append(f"{core.rel(target)}: kind must be contract")
            if not as_list(meta.get("when")):
                pub.warnings.append(f"{core.rel(target)}: no `when` triggers; agents only find it by search")
            if len(str(meta.get("brief", "") or "")) > 400:
                pub.errors.append(f"{core.rel(target)}: `brief` is over 400 characters")
            rb = meta.get("review_by")
            if rb:
                try:
                    if dt.date.fromisoformat(str(rb)) < today:
                        pub.warnings.append(f"{core.rel(target)}: review_by {rb} has passed; re-verify or update it")
                except ValueError:
                    pub.errors.append(f"{core.rel(target)}: review_by {rb!r} is not YYYY-MM-DD")
            meta.setdefault("inherit", "on-demand")
            pub.contracts.append(Unit(uid, target, meta, body))
            pub.files.append(entry)
        elif parts[0] == "actions" and len(parts) == 2:
            if not (target / "action.json").is_file():
                pub.errors.append(f"{f}: provides {entry!r} has no action.json")
                continue
            files = sorted(p for p in target.rglob("*") if p.is_file())
            if any(p.is_symlink() for p in target.rglob("*")):
                pub.errors.append(f"{core.rel(target)}: symlinks are not allowed in a published action")
                continue
            size = sum(p.stat().st_size for p in files)
            total += size
            try:
                spec = json.loads((target / "action.json").read_text())
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                pub.errors.append(f"{core.rel(target / 'action.json')}: invalid JSON: {e}")
                continue
            if not isinstance(spec, dict):
                pub.errors.append(f"{core.rel(target / 'action.json')}: must be a JSON object")
                continue
            a = Action(artifact_id(repo, parts[1]), target, spec, None, pub.repo)
            ae, aw = validate_action(a, None, today)
            if len(str(spec.get("brief", "") or "")) > 400:
                ae.append(f"{core.rel(target / 'action.json')}: `brief` is over 400 characters")
            pub.errors += ae
            pub.warnings += aw
            other = tools.setdefault(tool_name(a.id), a.id)
            if other != a.id:
                pub.errors.append(f"{core.rel(target)}: MCP tool name collides with `{other}`")
            pub.actions.append(a)
            pub.files += [str(Path(entry) / p.relative_to(target)) for p in files]
        else:
            pub.errors.append(f"{f}: provides {entry!r} must be contracts/<name>.md or actions/<name>")
    if total > MAX_REPO_BYTES:
        pub.errors.append(f"{f}: published files total {total} bytes (limit {MAX_REPO_BYTES})")
    ids = [x.id for x in [*pub.contracts, *pub.actions]]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        pub.errors.append(f"{f}: `{dup}` is published twice (a contract and an action share a name)")
    pub.files = sorted(set(pub.files))
    return pub


def readme_summary(text: str, limit: int = 300) -> str:
    """The first prose paragraph of a README: no headings, badges, HTML, or code. Mechanical, no summarizing."""
    paragraphs = re.split(r"\n\s*\n", text.replace("\r", ""))
    in_code = False
    for para in paragraphs:
        if para.strip().startswith("```"):
            in_code = not in_code if para.count("```") % 2 else in_code
            continue
        if in_code:
            continue
        lines = [ln.strip() for ln in para.strip().splitlines()]
        lines = [ln for ln in lines if ln and not ln.startswith(("#", "<", "[![", "![", "|", ">", "---", "==="))]
        if not lines:
            continue
        s = " ".join(lines)
        s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
        s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
        s = re.sub(r"[`*_]", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        if s:
            return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"
    return ""


def yaml_str(s: str) -> str:
    """A value the YAML subset reads back exactly: one line, double-quoted, no double quotes inside."""
    return '"' + re.sub(r"\s+", " ", s).replace('"', "'").strip() + '"'


# ---------------------------------------------------------------- commands

def _git_top(cwd: str = ".") -> Path | None:
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def cmd_manifest_init(args) -> int:
    top = _git_top(args.dir or ".")
    if top is None:
        print("okt: not inside a git checkout", file=sys.stderr)
        return 1
    mf = top / manifest_dir() / MANIFEST_FILE
    if mf.exists():
        print(f"okt: {mf} already exists; edit it, then run `okt manifest check`", file=sys.stderr)
        return 1
    readme = next((top / n for n in ("README.md", "README", "readme.md") if (top / n).is_file()), None)
    summary = readme_summary(readme.read_text(errors="replace")) if readme else ""
    mf.parent.mkdir(parents=True, exist_ok=True)
    mf.write_text(
        f"# What this repo publishes to the org knowledge tree. Format: docs/MANIFEST.md in "
        f"{core.org().repo}.\n"
        f"schema: {SCHEMA_VERSION}\n"
        f"summary: {yaml_str(summary or 'TODO: one line on what this repo is and does')}\n"
        f"owners: []\n"
        f"# Your home node in the tree, if it has one:\n"
        f"# node: products/<product>\n"
        f"# Other names people use for this repo:\n"
        f"# aliases: [name one, name two]\n"
        f"# What you offer: contracts/<name>.md and actions/<name> under {manifest_dir()}/\n"
        f"provides: []\n"
        f"# Ids you depend on, e.g. \"@infra/request-project\":\n"
        f"consumes: []\n")
    print(f"okt: wrote {mf}\nNext: fill in summary and owners, then `okt manifest check` (add it to `make check`).")
    return 0


def cmd_manifest_check(args) -> int:
    top = _git_top(args.dir or ".")
    if top is None:
        print("okt: not inside a git checkout", file=sys.stderr)
        return 1
    base = top / manifest_dir()
    if not (base / MANIFEST_FILE).exists():
        print(f"okt manifest check: no {manifest_dir()}/{MANIFEST_FILE}; this repo is unmanaged "
              "(run `okt manifest init` to publish what it offers)")
        return 0
    repo = args.repo or core.detect_repo(str(top)) or f"{core.org().org}/{top.name}"
    pub = load_published(base, repo)
    # Cross-checks against the org, from this checkout of the knowledge tree.
    from .graph import load_graph
    g = load_graph()
    if pub.node and g.get(pub.node, "node") is None:
        pub.errors.append(f"{manifest_dir()}/{MANIFEST_FILE}: node `{pub.node}` does not exist in the knowledge tree")
    elif pub.node:
        bound = g.repo(repo)
        if not bound or bound.get("node") != pub.node:
            pub.warnings.append(f"{manifest_dir()}/{MANIFEST_FILE}: node `{pub.node}` is not confirmed yet; the tree "
                                f"places a repo only where `repos:` in tree/{pub.node}/NODE.md lists it")
    for c in pub.consumes:
        if g.get(c) is None and not c.startswith(repo_id(repo) + "/"):
            pub.warnings.append(f"{manifest_dir()}/{MANIFEST_FILE}: consumes `{c}` is not in the knowledge tree's graph "
                                "(new, misspelled, or not synced yet)")
    for w in pub.warnings:
        print(f"warning: {w}")
    for e in pub.errors:
        print(f"error: {e}")
    print(f"okt manifest check: {repo}: {len(pub.contracts)} contract(s), {len(pub.actions)} action(s), "
          f"{len(pub.errors)} error(s), {len(pub.warnings)} warning(s)")
    return 1 if pub.errors or (args.strict and pub.warnings) else 0
