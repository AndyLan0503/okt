"""The org repo standard, as code: `okt standard init` applies the org layer to a repo, `okt standard check` verifies it.

A repo is bootstrapped with the org's bootstrap tool (okt.org.json `bootstrap`, generic, run once) and then
`okt standard init`, which turns the tool's output into the org's: the org's plugins on (okt.org.json), gitmoji for commits and PR titles, the org working agreement in
AGENTS.md, the org checks in `make check`, handoffs ignored, a manifest in the org's manifest directory. `check` is what `make check` runs
in every repo afterwards, so a repo that drifts from the standard fails its own checks. The runbook is the org's
`new-repo` unit; the standard itself is its `agent-guardrails` unit (core.EXPECTED_UNITS).
"""
from __future__ import annotations

import json
import os
import stat
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import core
from . import org as org_config
from .manifest import MANIFEST_FILE, load_published, manifest_dir, yaml_str

# The bootstrap tool is the org's (okt.org.json `bootstrap`: its repo, the commit every repo is bootstrapped from so
# all repos start from the same files and `init`'s rewrites match what it wrote, its modules, and its command line,
# stacks and extra modules). Moving the pin is a reviewed change to the org config. The engine knows no tool's
# interface.


def bootstrap_tool():
    """The org's bootstrap tool (org.Bootstrap), or None when it names none."""
    return core.org().bootstrap


def bootstrap_name() -> str:
    tool = bootstrap_tool()
    return tool.repo.split("/")[1] if tool else "the org's bootstrap tool"


def set_up(what: str, by_hand: str) -> str:
    """How to add a part of the repo the bootstrap tool writes: with the org's tool, or by hand when it has none."""
    return f"bootstrap with {bootstrap_name()} ({what})" if bootstrap_tool() else f"{by_hand} (`okt get new-repo`)"


def bootstrap_places() -> tuple[str, ...]:
    """Where a local checkout of the tool may be, after $OKT_BOOTSTRAP_HOME. `bootstrap` never downloads it: a human
    clones it once, outside the caches `okt uninstall-local` deletes."""
    if bootstrap_tool() is None:
        return ()
    name = bootstrap_name()
    return (f"~/repos/{name}", f"~/{name}")
HANDOFFS = ".agents/handoff/"
PR_TITLE = Path(".github/workflows/pr-title.yml")
# A repo may run the gitmoji title check as a step of its PR gate instead, so it bills one job, not two.
PR_GATE = Path(".github/workflows/pr-gate.yml")


# The text `okt standard` writes names the org, its content repo and manifest directory, and the SDLC plugin. A repo
# that moves to another org, or whose org renames its plugin, holds that text with other values: `init` recognizes it
# by its fixed words, with each of these fields as any value the org config allows (org.py), and the same value
# wherever a field recurs. Text that differs in anything else is the repo's own, and stays.
FIELDS = {"org": r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?", "owner": r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?",
          "name": r"[a-z0-9._-]{1,100}", "manifest_dir": org_config.MANIFEST_DIR.pattern,
          "plugin": org_config.SLUG.pattern}


def field(name: str) -> str:
    """A stand-in for the field `name` in text `okt standard` writes, which `shape()` turns into a pattern."""
    return f"\0{name}\0"


def shape(text: str) -> str:
    """A pattern for `text`, written with `field()` stand-ins: its fixed parts exactly, each field as any value
    FIELDS allows, and a field that recurs as the value it had first."""
    out, seen = [], set()
    for i, part in enumerate(re.split("\0(\\w+)\0", text)):
        if i % 2 == 0:
            out.append(re.escape(part))
        elif part in seen:
            out.append(f"(?P={part})")
        else:
            seen.add(part)
            out.append(f"(?P<{part}>{FIELDS[part]})")
    return "".join(out)


def _pr_title_mark(org: str) -> str:
    return f"{org} org standard: PR titles start with a gitmoji"


def pr_title_mark() -> str:
    return _pr_title_mark(core.org().org)


# The comment line that carries the mark, in the title workflow `init` writes and in a PR gate that runs the check.
MARK_LINE = re.compile(rf"^(#[ \t]*){shape(_pr_title_mark(field('org')))}", re.M)


def marked(text: str) -> str:
    """`text` with the gitmoji title check's mark, written for any org, naming this one."""
    return MARK_LINE.sub(lambda m: m.group(1) + pr_title_mark(), text)


def replaced() -> list[str]:
    """What the org's bootstrap tool writes that the SDLC plugin provides (okt.org.json `standard.plugin_replaces`)."""
    return list(core.org().plugin_replaces)


def removed_workflows() -> list[str]:
    """Workflows the org can't or won't run (okt.org.json `standard.remove_workflows`): none unless it asks."""
    return list(core.org().remove_workflows)


def references(name: str | None = None) -> list[tuple[str, str]]:
    """How AGENTS.md may refer to what the plugin replaced, and what the reference becomes, with the commands of the
    plugin `name` (the SDLC plugin's by default)."""
    name = name or core.org().plugin_name
    return [(r"Run the `review` skill, which uses the independent `reviewer` subagent,",
             f"Run `/{name}:review`, which dispatches independent reviewers in fresh contexts,"),
            (r"the `handoff` skill writes", f"`/{name}:handoff` writes")]


def handoffs_comment(name: str | None = None) -> str:
    """The line `init` writes in .gitignore above the handoffs folder."""
    return f"# Session handoffs (/{name or core.org().plugin_name}:handoff): working state, never committed"


STALE = [r"`review` skill", r"`handoff` skill", r"`reviewer` subagent", r"Conventional Commits"]
# The SDLC plugin's skills and roles, which an earlier SDLC plugin of the org (`/old:ship` and `old:implementer`
# before `/sdlc:ship` and `sdlc:implementer`) also had. tests/test_plugin_sdlc.py holds them to plugins/sdlc.
SDLC_SKILLS = ("ship", "task-intake", "review", "steward", "handoff", "optimize-tests")
SDLC_ROLES = ("orchestrator", "business-analyst", "product-manager", "implementer", "test-writer", "test-optimizer",
              "interrogator", "security-reviewer", "design-reviewer", "release-captain")
# The text `okt standard` writes, and so may rewrite when the SDLC plugin is renamed: the lines of AGENTS.md's
# "How changes ship" section, the sentences `references()` writes in AGENTS.md and CONTRIBUTING.md, and the handoffs
# comment in .gitignore, each exactly as written with the old plugin's name. Every other line is the repo's own.
MANAGED_SECTION = "## How changes ship"
SECTION_END = re.compile(r"#{1,2} ")  # the section ends at the next heading of level 1 or 2
URL_START = re.compile(r"[^\s(<\[\"'`]*$")  # the part of a token before a match


def managed(lines: list[str]) -> set[int]:
    """The indexes of the lines in AGENTS.md's "How changes ship" section."""
    out, inside = set(), False
    for i, line in enumerate(lines):
        if SECTION_END.match(line):
            inside = line.rstrip() == MANAGED_SECTION
        if inside:
            out.add(i)
    return out


def _section(name: str) -> list[str]:
    """The lines `agreement()` writes after the "How changes ship" heading, with the commands of the plugin `name`."""
    return agreement(name).split(MANAGED_SECTION + "\n", 1)[1].split("\n")


Rewrites = list[tuple[re.Pattern, str]]


def _rewrites(doc: str) -> tuple[Rewrites, Rewrites, Rewrites]:
    """In `doc`, what `okt standard` wrote for any org and with any SDLC plugin's name (an old one in `renamed_from`,
    or another org's), each as a pattern with what it writes now: the whole lines of its section (AGENTS.md's "How
    changes ship"; all of .gitignore), the whole lines it writes elsewhere in AGENTS.md, and the sentences."""
    o = core.org()
    section: Rewrites = []
    lines: Rewrites = []
    sentences: Rewrites = []
    if doc == "AGENTS.md":
        section += [(re.compile(shape(a)), b) for a, b in zip(_section(field("plugin")), _section(o.plugin_name))
                    if a != b]
        lines.append((AGREEMENT_LINE, agreement_line()))
    if doc == ".gitignore":
        section.append((re.compile(shape(handoffs_comment(field("plugin")))), handoffs_comment()))
    if doc in ("AGENTS.md", "CONTRIBUTING.md"):
        sentences += [(re.compile(shape(a)), b) for (_p, a), (_q, b) in zip(references(field("plugin")), references())]
    return section, lines, sentences


def _old_names() -> re.Pattern | None:
    """`/old:ship` or `old:implementer`, for each old plugin name in the config's `renamed_from`, whole."""
    olds = [old for old, _new in core.org().renamed_from]
    if not olds:
        return None
    return re.compile(rf"(?<![\w.:-])(/?)({'|'.join(map(re.escape, olds))}):"
                      rf"({'|'.join(map(re.escape, SDLC_SKILLS + SDLC_ROLES))})(?![\w-])")


def old_names_in(line: str) -> list[re.Match]:
    """The old SDLC names in a line, leaving any inside a URL."""
    pattern = _old_names()
    if pattern is None:
        return []
    return [m for m in pattern.finditer(line) if "://" not in URL_START.search(line[:m.start()]).group(0)]


def renamed(text: str, doc: str) -> str:
    """`doc`'s text with the lines and sentences `okt standard` wrote with an old SDLC plugin's names written with
    the SDLC plugin's: a repo standardized before the plugin split moves to the new names. Lines the repo wrote,
    history among them, stay as they are."""
    lines = text.split("\n")
    section, whole, sentences = _rewrites(doc)
    where = managed(lines) if doc == "AGENTS.md" else range(len(lines))
    out = []
    for i, line in enumerate(lines):
        new = next((b for a, b in (section if i in where else []) + whole if a.fullmatch(line)), None)
        if new is None:
            new = line
            for a, b in sentences:
                new = a.sub(lambda _m, b=b: b, new)
        out.append(new)
    return "\n".join(out)


# An SDLC skill or role of any plugin: `/acme:ship`, `acme:implementer`.
ANY_SDLC_NAME = re.compile(rf"(?<![\w.:-])/?{org_config.SLUG.pattern}:"
                           rf"({'|'.join(map(re.escape, SDLC_SKILLS + SDLC_ROLES))})(?![\w-])")


def old_names(text: str, doc: str) -> tuple[list[str], list[tuple[int, str]]]:
    """The old SDLC names in what `okt standard` wrote, which `init` renames, and the (line number, line) of every
    line that names one after that, which stays."""
    ours: set[str] = set()
    after = renamed(text, doc).split("\n")
    for a, b in zip(text.split("\n"), after):
        if a != b:
            gone = {m.group(0) for m in ANY_SDLC_NAME.finditer(a)} - {m.group(0) for m in ANY_SDLC_NAME.finditer(b)}
            ours |= gone or {old for old, _new in core.org().renamed_from if f"`{old}`" in a}
    return sorted(ours), [(i + 1, line.strip()) for i, line in enumerate(after) if old_names_in(line)]


def now_named(line: str) -> str:
    """What the old SDLC names in a line are called now: `/sdlc:ship` for a skill, `sdlc:implementer` for a role."""
    o = core.org()
    return ", ".join(dict.fromkeys(f"{m.group(1)}{o.plugin_name}:{m.group(3)}" for m in old_names_in(line)))


AGREEMENT_HEADING = "## Working agreement for agents"


def agreement_line(org: str | None = None) -> str:
    """The line of the agreement section that names the org (this one by default)."""
    return (f"The {org or core.org().org} org working agreement applies (`okt get working-agreement`; the org guard "
            "enforces it). In short:")


AGREEMENT_LINE = re.compile(shape(agreement_line(field("org"))))  # the line, written for any org


def agreement(name: str | None = None) -> str:
    """The org's agreement section and "How changes ship", naming the commands of the plugin `name` (the SDLC
    plugin's by default; an old name gives the text `init` wrote before a rename)."""
    name = name or core.org().plugin_name
    cmd = lambda skill: f"/{name}:{skill}"  # noqa: E731
    return f"""{AGREEMENT_HEADING}

{agreement_line()}
start from a stated task and stay in scope; tests are the contract; gitmoji commits on a `<type>/<slug>` branch;
agents commit and push their own branches and open PRs, and a human merges; `--force-with-lease` only on your own
branch; never bypass hooks or CI; secrets stay secret; no AI attribution in commits, PRs or comments; applies, deploys and publishing happen in
CI. This section adds the rules specific to this repo:

- (none yet)

## How changes ship

The org SDLC baseline is the `{name}` plugin (`okt get sdlc`): `{cmd('ship')}` for a feature, `{cmd('task-intake')}`
for a small fix, `{cmd('review')}` before any PR you wrote, `{cmd('steward')}` for a red PR, `{cmd('handoff')}` to end a
long session. Specs go in `docs/specs/`, ADRs in `docs/adr/`.
"""


def _org_check(org: str, manifest_dir: str, owner: str, name: str) -> str:
    """The org-check block this engine writes. okt is at engine/tools/okt in a content checkout that holds the engine
    as its submodule, and at tools/okt in one that is the engine's own folder."""
    return f"""
# The {org} org standard and this repo's {manifest_dir}/ manifest (okt comes from a {owner}/{name}
# checkout, at engine/tools/okt or tools/okt there; `make install-local` there sets OKT_HOME). Skipped, with a
# notice, where OKT_HOME is unset; fails where OKT_HOME holds no okt.
org-check: ## The {org} org standard and the {manifest_dir}/ manifest
\t@if [ -z "$(OKT_HOME)" ]; then echo "org-check: skipped (okt not installed; run make install-local in {name})"; \\
\telse okt="$(OKT_HOME)/engine/tools/okt"; [ -x "$$okt" ] || okt="$(OKT_HOME)/tools/okt"; \\
\tif [ -x "$$okt" ]; then "$$okt" standard check && "$$okt" manifest check; \\
\telse echo "org-check: no okt in OKT_HOME ($(OKT_HOME)): run git submodule update --init there" >&2; \\
\texit 1; fi; fi
"""


def _first_org_check(org: str, manifest_dir: str, owner: str, name: str) -> str:
    """The org-check block the first engine wrote."""
    return f"""
# The {org} org standard and this repo's {manifest_dir}/ manifest (okt comes from a {owner}/{name}
# checkout; `make install-local` there sets OKT_HOME). Skipped, with a notice, where okt isn't installed.
OKT ?= $(OKT_HOME)/tools/okt
org-check: ## The {org} org standard and the {manifest_dir}/ manifest
\t@if [ -n "$(OKT_HOME)" ] && [ -x "$(OKT)" ]; then "$(OKT)" standard check && "$(OKT)" manifest check; \\
\telse echo "org-check: skipped (okt not installed; run make install-local in {name})"; fi
"""


# Every org-check block an engine has written, oldest first, the current one last.
ORG_CHECKS = (_first_org_check, _org_check)


def _for_this_org(render) -> str:
    o = core.org()
    return render(o.org, o.manifest_dir, *o.repo.split("/"))


def make_target() -> str:
    """The Makefile's org-check block, for this org."""
    return _for_this_org(_org_check)


def previous_make_targets() -> list[str]:
    """The org-check blocks earlier engines wrote for this org, each exactly as written, oldest first."""
    return [_for_this_org(render) for render in ORG_CHECKS[:-1]]


# Each org-check block an engine wrote, for any org, standing whole from the start of a line.
ORG_CHECK_SHAPES = [re.compile("^" + shape(render(*map(field, ("org", "manifest_dir", "owner", "name"))).lstrip("\n")),
                               re.M) for render in ORG_CHECKS]


def upgraded_make(make: str) -> str:
    """The Makefile with each org-check block `okt standard` wrote, by any engine and for any org (a repo that moved
    from another org holds that org's), replaced by this org's current one. A block the repo edited is its own."""
    for pattern in ORG_CHECK_SHAPES:
        make = pattern.sub(lambda _m: make_target().lstrip("\n"), make)
    return make


def pr_title_workflow() -> str:
    return f"""# {pr_title_mark()} (https://gitmoji.dev), because a squash merge
# uses the title as the commit message. Written by `okt standard init`.
name: PR title

on:
  pull_request:
    types: [opened, edited, synchronize, reopened]

permissions: {{}}

jobs:
  gitmoji:
    runs-on: ubuntu-latest
    steps:
      - name: The title starts with a gitmoji
        env:
          TITLE: ${{{{ github.event.pull_request.title }}}}
        run: |
          if printf '%s' "$TITLE" | grep -Eq '^(:[a-z0-9_+-]+:|[^ -~]+) [^ ]'; then
            echo "ok: $TITLE"
          else
            echo "::error::Start the PR title with a gitmoji, for example ':sparkles: add the route planner' (https://gitmoji.dev)."
            exit 1
          fi
"""


def git_top(cwd: str) -> Path | None:
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def is_ignored(top: Path, path: str) -> bool:
    return subprocess.run(["git", "-C", str(top), "check-ignore", "-q", path]).returncode == 0


def settings(top: Path) -> dict:
    p = top / ".claude" / "settings.json"
    return json.loads(p.read_text()) if p.exists() else {}


def agents_md(top: Path) -> str:
    p = top / "AGENTS.md"
    return p.read_text() if p.exists() else ""


def _title_checked(top: Path) -> bool:
    """The gitmoji title check is in its own workflow, or a step of the PR gate."""
    return any(pr_title_mark() in ((top / p).read_text() if (top / p).exists() else "") for p in (PR_TITLE, PR_GATE))


def plugins_on(s: dict) -> bool:
    """Every org plugin is enabled and none it retired, and every marketplace is known from the org's source."""
    o = core.org()
    markets = s.get("extraKnownMarketplaces", {})
    return (all(s.get("enabledPlugins", {}).get(p) is True for p in o.plugins)
            and not any(s.get("enabledPlugins", {}).get(p) is True for p in o.retired_plugins)
            and all(isinstance(markets.get(n), dict)
                    and markets[n].get("source") == o.marketplace_source(n)["source"] for n, _r in o.marketplaces))


def check_target(makefile: str) -> str | None:
    m = re.search(r"^check:([^\n#]*)", makefile, re.M)
    return m.group(1) if m else None


# ---------------------------------------------------------------- check

def checks(top: Path) -> list[tuple[bool, str, str]]:
    """(ok, requirement, how to fix) for each part of the standard."""
    out: list[tuple[bool, str, str]] = []

    def need(ok: bool, what: str, fix: str = "run `okt standard init`"):
        out.append((bool(ok), what, fix))

    text = agents_md(top)
    need(text, "AGENTS.md exists", "run `okt standard bootstrap` (`okt get new-repo`)")
    imports = [p for p in (top / "CLAUDE.md", top / ".claude" / "CLAUDE.md") if p.exists() and "AGENTS.md" in p.read_text()]
    need(imports, "CLAUDE.md imports AGENTS.md", "add `@AGENTS.md` to CLAUDE.md")
    other_org = [line for line in text.split("\n") if AGREEMENT_LINE.fullmatch(line) and line != agreement_line()]
    need(AGREEMENT_HEADING in text and "okt get working-agreement" in text and not other_org,
         "AGENTS.md points to the org working agreement")
    o = core.org()
    need(o.command("ship") in text, f"AGENTS.md says how changes ship ({o.command('ship')})",
         f"edit the \"How changes ship\" section of AGENTS.md to name {o.command('ship')}; `okt standard init` "
         "rewrites only the lines it wrote there"
         if MANAGED_SECTION in text and o.command("ship") not in renamed(text, "AGENTS.md")
         else "run `okt standard init`")
    for doc in ("AGENTS.md", "CONTRIBUTING.md", ".gitignore"):
        body = (top / doc).read_text() if (top / doc).exists() else ""
        stale = [s.replace("\\", "") for s in STALE if re.search(s, body)]
        ours, _theirs = old_names(body, doc)
        fixes = ([f"remove or reword: {', '.join(stale)}"] if stale else []) + (
            [f"run `okt standard init`, which renames {', '.join(ours)} to the {o.plugin_name} plugin's names"]
            if ours else [])
        need(not stale and not ours, f"{doc} names nothing the org replaced", "; ".join(fixes))
    left = [p for p in replaced() if (top / p).exists()]
    need(not left, f"no repo copies of what the {o.plugin_name} plugin provides", f"remove {', '.join(left)}")
    s = settings(top)
    need(plugins_on(s), f"the org's plugins ({', '.join(o.plugins)}) are enabled in .claude/settings.json"
         + (f", and none it retired ({', '.join(o.retired_plugins)})" if o.retired_plugins else ""))
    hooks_off = [p.name for p in (top / ".claude").glob("settings*.json") if "disableAllHooks" in p.read_text()]
    need(not hooks_off, "no settings file turns hooks off", f"remove disableAllHooks from {', '.join(hooks_off)}")
    need(is_ignored(top, HANDOFFS + "x.md"), f"{HANDOFFS} is git-ignored")
    unwanted = [p for p in removed_workflows() if (top / p).exists()]
    need(not unwanted, "no workflow the org standard removes", f"remove {', '.join(unwanted)}")
    need(_title_checked(top), "PR titles are checked for a gitmoji")
    need((top / PR_GATE).exists(), "a PR gate workflow",
         set_up("its PR gate", f"add {PR_GATE}, a workflow that runs `make check` on every pull request"))
    make = (top / "Makefile").read_text() if (top / "Makefile").exists() else ""
    target = check_target(make)
    need(target is not None, "`make check` exists",
         set_up("its Makefile", "add a Makefile with a `check` target that runs the repo's tests"))
    need(target is not None and "org-check" in target.split() and "\norg-check:" in make,
         "`make check` runs the org checks (org-check)")
    # Current only as `init` writes it for this org, byte for byte.
    need(make_target().lstrip("\n") in make, "the org-check block is the current one (it finds okt at engine/tools/okt)",
         "run `okt standard init`, which replaces it with the current one"
         if "\norg-check:" not in make or upgraded_make(make) != make else
         "it was edited by hand, so `okt standard init` leaves it: update it by hand, or delete it and run "
         "`okt standard init`, which writes the current one")
    mf = top / manifest_dir() / MANIFEST_FILE
    if mf.exists():
        errors = load_published(top / manifest_dir(), core.detect_repo(str(top)) or f"{o.org}/{top.name}").errors
        need(not errors, f"{manifest_dir()}/{MANIFEST_FILE} is valid", "; ".join(errors))
        need("TODO" not in mf.read_text(), f"{manifest_dir()}/{MANIFEST_FILE} has a real summary and owners",
             "write the summary and owners")
    else:
        need(False, f"{manifest_dir()}/{MANIFEST_FILE} exists", "run `okt standard init --summary '...'`")
    return out


# Where a repo keeps its own skills, roles and commands, which may name the old SDLC commands too.
OWN_DIRS = (".agents/skills", ".claude/agents", ".claude/commands", ".claude/skills")


def own_files(top: Path) -> list[tuple[str, Path]]:
    """(path from the repo root, file) for every file under OWN_DIRS. A linked folder among them (`.claude/skills`
    is often a link to `.agents/skills`) is read where it points, once, when that is inside the repo; no other link
    is followed."""
    root = top.resolve()
    found: dict[Path, None] = {}
    for rel in OWN_DIRS:
        try:
            real = (top / rel).resolve(strict=True)
        except OSError:
            continue
        # Only a folder below the repo root: a link to the root itself, or above an own folder, would walk the
        # whole repo, .git and dependencies included.
        if not real.is_dir() or not real.is_relative_to(root) or real == root:
            continue
        for dirpath, dirnames, filenames in os.walk(real):  # never descends into a linked folder
            dirnames.sort()
            found.update((Path(dirpath) / f, None) for f in sorted(filenames)
                         if not (Path(dirpath) / f).is_symlink())
    return [(p.relative_to(root).as_posix(), p) for p in sorted(found)]


TEXT_LIMIT = 1 << 20  # a skill, role or command file larger than this is not prose to scan


def _text(path: Path) -> str:
    """A regular file's text, at most TEXT_LIMIT bytes; "" for a binary or special file (a FIFO would block)."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return ""
        with path.open("rb") as f:
            data = f.read(TEXT_LIMIT)
    except OSError:
        return ""
    return "" if b"\0" in data else data.decode("utf-8", "replace")


def warnings(top: Path) -> list[str]:
    """Old SDLC names in lines the repo wrote, in its docs and its own skills, roles and commands: shown, never
    failed, so history prose stays."""
    found = [(doc, old_names((top / doc).read_text() if (top / doc).exists() else "", doc)[1])
             for doc in ("AGENTS.md", "CONTRIBUTING.md", ".gitignore")]
    found += [(rel, [(i + 1, line.strip()) for i, line in enumerate(_text(path).split("\n")) if old_names_in(line)])
              for rel, path in own_files(top)]
    return [f"{where}:{n} names an old SDLC command, left as the repo wrote it (now {now_named(line)}): {line}"
            for where, lines in found for n, line in lines]


def cmd_standard_check(args) -> int:
    top = git_top(args.dir or ".")
    if top is None:
        print("okt standard check: not inside a git checkout", file=sys.stderr)
        return 1
    results = checks(top)
    for ok, what, fix in results:
        print(f"[{'ok  ' if ok else 'FAIL'}] {what}" + ("" if ok else f": {fix}"))
    for w in warnings(top):
        print(f"[warn] {w}")
    failed = sum(not ok for ok, _w, _f in results)
    print(f"okt standard check: {len(results) - failed}/{len(results)} met" + (" (`okt get agent-guardrails`)" if failed else ""))
    return 1 if failed else 0


# ---------------------------------------------------------------- init

def _write(path: Path, text: str, done: list[str], what: str):
    if not path.exists() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        done.append(what)


def init(top: Path, summary: str = "", owners: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Apply the org layer. Returns (what changed, what a human or agent still has to do). Idempotent."""
    done: list[str] = []
    todo: list[str] = []
    o = core.org()
    # The org's plugins, from their marketplaces
    sp = top / ".claude" / "settings.json"
    s = settings(top)
    if not plugins_on(s):
        for name, _repo in o.marketplaces:
            s.setdefault("extraKnownMarketplaces", {})[name] = o.marketplace_source(name)
        for plugin in o.plugins:
            s.setdefault("enabledPlugins", {})[plugin] = True
        retired = [p for p in o.retired_plugins if s["enabledPlugins"].pop(p, None) is not None]
        _write(sp, json.dumps(s, indent=2) + "\n", done, f"enabled {', '.join(o.plugins)} in .claude/settings.json"
               + (f", and removed {', '.join(retired)}" if retired else ""))
    # Handoffs stay out of git
    gi = top / ".gitignore"
    lines = gi.read_text().splitlines() if gi.exists() else []
    if gi.exists() and renamed(gi.read_text(), ".gitignore") != gi.read_text():
        _write(gi, renamed(gi.read_text(), ".gitignore"), done, f"renamed the SDLC commands in .gitignore to {o.plugin_name}'s")
        lines = gi.read_text().splitlines()
    if HANDOFFS not in lines and HANDOFFS.rstrip("/") not in lines:
        _write(gi, "\n".join(lines + ["", handoffs_comment(),
                                      HANDOFFS]).lstrip("\n") + "\n", done, f"ignored {HANDOFFS}")
    # What the plugin replaces, and the workflows the org removes
    for rel in replaced() + removed_workflows():
        p = top / rel
        why = "the org standard removes it" if rel in removed_workflows() else f"the {o.plugin_name} plugin provides it"
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
            done.append(f"removed {rel} ({why})")
        elif p.exists() or p.is_symlink():
            p.unlink()
            done.append(f"removed {rel} ({why})")
    # Gitmoji PR titles
    for rel in (PR_TITLE, PR_GATE):
        text = (top / rel).read_text() if (top / rel).exists() else ""
        if marked(text) != text:
            _write(top / rel, marked(text), done, f"named {o.org} in the gitmoji title check's mark in {rel}")
    pt = top / PR_TITLE
    current = pt.read_text() if pt.exists() else ""
    if not _title_checked(top):
        if current and "semantic-pull-request" not in current:
            todo.append(f"{PR_TITLE} is custom: replace its check with a gitmoji one (see `okt get new-repo`)")
        else:
            _write(pt, pr_title_workflow(), done, f"wrote {PR_TITLE} (gitmoji)")
    # AGENTS.md and CONTRIBUTING.md
    am = top / "AGENTS.md"
    if am.exists():
        text = am.read_text()
        new = renamed(text, "AGENTS.md")
        for old, repl in references():
            new = re.sub(old, repl, new)
        if AGREEMENT_HEADING in new and "okt get working-agreement" not in new:
            # Replace the bootstrap tool's copy of the agreement, up to the next section, with the org's.
            new = re.sub(rf"^{re.escape(AGREEMENT_HEADING)}\n.*?(?=^## )", agreement() + "\n", new, count=1,
                         flags=re.M | re.S)
        elif AGREEMENT_HEADING not in new:
            new = new.rstrip("\n") + "\n\n" + agreement()
        if new != text:
            _write(am, new, done, f"pointed AGENTS.md at the org working agreement and the {o.plugin_name} plugin")
    else:
        todo.append("AGENTS.md is missing: run `okt standard bootstrap` first (`okt get new-repo`)")
    cm = top / "CONTRIBUTING.md"
    if cm.exists():
        text = cm.read_text()
        new = text
        for old, repl in references():
            new = re.sub(old, repl, new)
        new = re.sub(r"[^\n]*Conventional Commits[^\n]*",
                     "3. **Commit** with a [gitmoji](https://gitmoji.dev) first: `:sparkles:` feature, `:bug:` fix, "
                     "`:white_check_mark:` tests, `:memo:` docs, `:recycle:` refactor, `:wrench:` config.", new)
        new = renamed(new, "CONTRIBUTING.md")
        if new != text:
            _write(cm, new, done, f"switched CONTRIBUTING.md to gitmoji and the {o.plugin_name} plugin")
    # make check runs the org checks
    mk = top / "Makefile"
    if mk.exists():
        make = mk.read_text()
        new = upgraded_make(make)
        if new != make:
            _write(mk, new, done, "updated the org-check block in the Makefile")
            make = new
        new = make if "\norg-check:" in make else make.rstrip("\n") + "\n" + make_target()
        target = check_target(new)
        if target is not None and "org-check" not in target.split():
            new = re.sub(r"^check:([^\n#]*?)(\s*)(##|$)", lambda m: f"check:{m.group(1)} org-check{m.group(2)}{m.group(3)}",
                         new, count=1, flags=re.M)
        if new != make:
            _write(mk, new, done, "added org-check to `make check`")
        if target is None:
            todo.append("the Makefile has no `check` target: add one that runs org-check")
    else:
        todo.append("Makefile is missing: " + set_up("its Makefile", "add a Makefile with a `check` target"))
    # The manifest
    mf = top / manifest_dir() / MANIFEST_FILE
    if not mf.exists():
        _write(mf, "# What this repo publishes to the org knowledge tree. Format: docs/MANIFEST.md in "
                   f"{o.repo}.\nschema: 1\n"
                   f"summary: {yaml_str(summary or 'TODO: one line on what this repo is and does')}\n"
                   f"owners: [{', '.join(json.dumps(o) for o in owners or [])}]\n"
                   "# The home node this repo asks for, once the knowledge tree has it:\n"
                   "# node: products/<product>\n"
                   "provides: []\nconsumes: []\n", done, f"wrote {manifest_dir()}/{MANIFEST_FILE}")
    if "TODO" in mf.read_text() or "owners: []" in mf.read_text():
        todo.append(f"write the summary and owners in {manifest_dir()}/{MANIFEST_FILE}")
    return done, todo


def cmd_standard_init(args) -> int:
    top = git_top(args.dir or ".")
    if top is None:
        print("okt standard init: not inside a git checkout", file=sys.stderr)
        return 1
    done, todo = init(top, args.summary or "", args.owner or [])
    for d in done:
        print(f"+ {d}")
    if not done:
        print("okt standard init: nothing to change")
    for t in todo:
        print(f"TODO: {t}")
    print("Next: `okt standard check`.")
    return 0


# ---------------------------------------------------------------- bootstrap

def find_bootstrap() -> tuple[Path | None, str]:
    """A local checkout of the org's bootstrap tool holding the pinned commit, or None and what a human should do."""
    tool = bootstrap_tool()
    if tool is None:
        return None, "okt.org.json names no `bootstrap` tool: set up the repo by hand, then `okt standard init`."
    repo, pin = tool.repo, tool.commit
    places = [os.environ.get("OKT_BOOTSTRAP_HOME", "")] + list(bootstrap_places())
    found = [Path(p).expanduser() for p in places if p and (Path(p).expanduser() / tool.command[0]).is_file()]
    for p in found:
        if subprocess.run(["git", "-C", str(p), "cat-file", "-e", f"{pin}^{{commit}}"],
                          capture_output=True).returncode == 0:
            return p, ""
    if found:
        return None, (f"{found[0]} does not have the org's pinned commit {pin[:12]}. Ask the human to run "
                      f"`git -C {found[0]} fetch origin`, then try again.")
    return None, (f"No {bootstrap_name()} checkout found (looked at $OKT_BOOTSTRAP_HOME and "
                  f"{', '.join(bootstrap_places())}). Ask the human to clone it once: "
                  f"`git clone https://github.com/{repo} ~/repos/{bootstrap_name()}`, then try again.")


def command_line(tool, stack: str | None, owners: list[str], extra: list[str]) -> tuple[list[str], str]:
    """The tool's arguments from okt.org.json `bootstrap.command`, with `{stack}`, `{owners}` and `{modules}` filled
    in; or ([], the problem) for a stack or an extra module the config doesn't list."""
    if "{stack}" in tool.command and stack not in tool.stacks:
        return [], f"--stack must be one of {', '.join(tool.stacks)} (okt.org.json `bootstrap.stacks`)"
    if "{stack}" not in tool.command and stack:
        return [], f"{bootstrap_name()} takes no --stack (okt.org.json `bootstrap.command`)"
    bad = [x for x in extra if x not in tool.extras]
    if bad:
        return [], (f"--with {', '.join(bad)}: the extras are {', '.join(tool.extras) or 'none'} "
                    "(okt.org.json `bootstrap.extras`)")
    values = {"{stack}": stack or "", "{owners}": " ".join(owners), "{modules}": ",".join([tool.modules, *extra])}
    return [values.get(a, a) for a in tool.command[1:]], ""


def bootstrap(top: Path, stack: str | None, owners: list[str], summary: str, extra: list[str]) -> tuple[int, str]:
    """The org's bootstrap tool at the pinned commit, from a local checkout and without the network, then the org
    layer."""
    if (top / "AGENTS.md").exists():
        return 1, "AGENTS.md already exists: this repo is bootstrapped. Use `okt standard init` and `okt standard check`."
    tool = bootstrap_tool()
    if tool is not None:
        args, problem = command_line(tool, stack, owners, extra)
        if problem:
            return 1, problem
    source, problem = find_bootstrap()
    if source is None:
        return 1, problem
    pin = tool.commit
    name = bootstrap_name()
    with tempfile.TemporaryDirectory(prefix="okt-bootstrap-") as tmp:
        # A local copy at the pin, so the human's checkout stays on whatever branch it is on.
        copy = Path(tmp) / "tool"
        steps = [["git", "clone", "-q", "--no-checkout", "--shared", str(source), str(copy)],
                 ["git", "-C", str(copy), "checkout", "-q", "--detach", pin]]
        for cmd in steps:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                return 1, f"could not copy {name} at the pin: {r.stderr.strip()}"
        modules = ",".join([tool.modules, *extra])
        r = subprocess.run([str(copy / tool.command[0]), *args], cwd=top, capture_output=True, text=True, timeout=600)
        if r.returncode:
            return 1, f"{name} failed:\n{r.stdout[-2000:]}{r.stderr[-2000:]}"
    done, todo = init(top, summary, owners)
    lines = [f"+ {name} {pin[:12]} from {source} (modules {modules})"] + [f"+ {d}" for d in done]
    lines += [f"TODO: {t}" for t in todo]
    lines.append(f"TODO: fill in the notes {name} left to fill (its TODO markers), then `make check` and "
                 "`okt standard check`.")
    return 0, "\n".join(lines)


def cmd_standard_bootstrap(args) -> int:
    top = git_top(args.dir or ".")
    if top is None:
        print("okt standard bootstrap: not inside a git checkout", file=sys.stderr)
        return 1
    code, text = bootstrap(top, args.stack, args.owner, args.summary, args.with_ or [])
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code
