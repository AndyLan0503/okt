"""The internal-name scan: an engine that serves any org names none of one org's names (docs/MULTI-ORG.md, Risks).

`okt namescan --names <file> <paths>` reports every occurrence, case-insensitive, of the names in a private list the
content repo keeps, plus the names its config and tree give (`derived_names`), in each file's text, in the path of
every file and folder below the paths given, and in every symlink's target (never followed). A name counts alone or
joined to more of an identifier: by `_` or `-`, a digit, or a change of case (`NAME_HOME`, `name-infra`, `NameClient`,
`name2`); a longer word (`namesake`) is no hit. The list holds a name per line; `~name` is a name that is also a plain
word ("games"), which counts only where it reads as a repo (`@name`, `owner/name`, "`name` repo"); `re:<pattern>` is
a regular expression, matched case-insensitive; `allow <phrase>` is text the scan skips (the engine repo's own URL),
where it stands as a whole (`allow owner/x` skips neither `owner/x-private` nor `owner/xy`), and a name allowed
whole is no name at all; `#` starts a comment. `--export-list` prints the entries alone, comments and blank lines
left out, for the engine repo's secret (docs/MULTI-ORG.md, Risks).
Text with a UTF-16 or UTF-8 byte order mark is decoded by it. `--redact` prints each hit's file and line with the
names hidden, for a list kept secret. Below a folder in a git work tree it reads what git tracks or would add
(`git ls-files -co --exclude-standard`, a submodule's files included): a committed file wherever it is, `node_modules/`
too, and no ignored file never committed (a local `__pycache__`); elsewhere, every file but `.git`. Run in a content repo, it scans the engine paths `make check` names; in the
engine's CI, with the list alone.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import core

# `@` words in a tree that are no GitHub handle: placeholders and a CSS at-rule.
NOT_HANDLES = {"handle", "your-handle", "font-face"}
GITHUB_REPO = re.compile(r"github\.com[/:]([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?![\w.-])")
HANDLE = re.compile(r"(?<![\w.@/-])@([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)(?![\w.-])")


@dataclass
class Names:
    plain: set[str] = field(default_factory=set)  # count anywhere, alone or joined to an identifier
    words: set[str] = field(default_factory=set)  # plain words: count only where they read as a repo
    allow: list[str] = field(default_factory=list)  # phrases skipped
    patterns: set[str] = field(default_factory=set)  # regular expressions, from `re:<pattern>`


def entry_lines(path: Path) -> list[str]:
    """The list's entries, a line each, with comments and blank lines left out (a pattern keeps its `#`)."""
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip() if line.startswith("re:") else line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def load_list(path: Path) -> Names:
    names = Names()
    for line in entry_lines(path):
        if line.startswith("re:"):
            pattern = line[3:].strip()
            re.compile(pattern)
            names.patterns.add(pattern)
        elif line.startswith("allow "):
            names.allow.append(line[6:].strip())
        elif line.startswith("~"):
            names.words.add(line[1:].lower())
        else:
            names.plain.add(line.lower())
    return names


def derived_names(words: set[str] = frozenset()) -> set[str]:
    """The names that tie text to the content repo's org, from its config and its graph: the org, its title, manifest
    directory, marketplaces and their sources but the SDLC plugin's (the engine's own), its plugins but the SDLC one,
    its bootstrap tool, every repo's full name and its short name unless that is a plain word (`words`), the owner
    handles of the tree and its repos, and the GitHub owners and repos the tree names (`@handle`,
    `github.com/<owner>/<repo>`), other than the org's and Anthropic's. A repo's aliases are routing words ("web",
    "ios app"), so they are left out."""
    from .graph import load_graph
    o = core.org()
    names = {o.org, o.title, o.repo, o.manifest_dir, o.manifest_dir.lstrip(".")}
    # The SDLC plugin's marketplace is the engine's (`sdlc@okt`), which every org shares, so it names no one org.
    engine_market = o.sdlc_plugin.split("@")[1]
    names |= {x for n, src in o.marketplaces if n != engine_market for x in (n, src)}
    names |= {p.split("@")[0] for p in o.plugins} - {o.plugin_name}
    short = set()
    for e in load_graph().entities.values():
        names |= {h.lstrip("@").lower() for h in e.get("owners") or [] if isinstance(h, str)}  # GitHub ignores case
        if e["kind"] == "repo":
            names.add(e["full"])
            short.add(e["full"].split("/")[1])
    text = "\n".join([f"github.com/{o.bootstrap.repo}" if o.bootstrap else ""]
                     + [p.read_text(errors="replace") for p in sorted(core.TREE.rglob("*.md"))])
    for owner, repo in GITHUB_REPO.findall(text):
        if owner.lower() not in (o.org, "anthropics"):
            names |= {owner.lower(), repo.lower()}
    names |= {h.lower() for h in HANDLE.findall(text)} - NOT_HANDLES - short - {o.org}
    names |= short - set(words)
    return {n.lower() for n in names if n}


# Where a name may start and end: beside anything but a letter (`_`, `-`, a digit, punctuation), at a change from
# lower to upper case, or where an acronym meets a capitalized word (`XMLName`, `NAMEClient`). A plain word keeps the
# strict bounds: beside no word character and no `-`.
CASE = r"(?-i:(?<=[a-z])(?=[A-Z]))|(?-i:(?<=[A-Z])(?=[A-Z][a-z]))"
START = rf"(?:(?<![^\W\d_])|{CASE})"
END = rf"(?:(?![^\W\d_])|{CASE})"
# An allowed phrase stands as a whole: after no letter or digit (an escape such as `\n` counts as none), and before no
# word character, `-` or `.word`, but for `.git`.
ALLOW_START = r"(?:(?<![^\W_])|(?<=\\[ntr]))"
ALLOW_END = r"(?![\w-]|\.(?!git\b)\w)"


def _spans(text: str, names: Names) -> list[tuple[str, int, int]]:
    """(entry, start, end) for every hit in `text`, after the allowed phrases are blanked."""
    for phrase in names.allow:
        text = re.sub(ALLOW_START + re.escape(phrase) + ALLOW_END, lambda m: " " * len(m.group()), text, flags=re.I)
    out, generic = [], {a.lower() for a in names.allow}
    for n in names.plain - generic:  # a name the list allows whole names no one org (`allow org-knowledge-tree`)
        out += [(n, m.start(), m.end()) for m in re.finditer(START + re.escape(n) + END, text, re.I)]
    for n in names.words:
        w = re.escape(n)
        out += [(n, m.start(), m.end()) for m in re.finditer(
            rf"(?<![\w-])@{w}(?![\w-])|[\w.-]/{w}(?![\w-])|(?<![\w-])`?{w}`? repo\b", text, re.I)]
    for p in names.patterns:
        out += [(f"re:{p}", m.start(), m.end()) for m in re.finditer(p, text, re.I) if m.end() > m.start()]
    return out


def hits(text: str, names: Names) -> list[str]:
    """The names in `text`, once each, sorted."""
    return sorted({n for n, _, _ in _spans(text, names)})


def redacted(text: str, names: Names) -> str:
    """`text` with every hit replaced by `[redacted]`."""
    spans = sorted((a, b) for _, a, b in _spans(text, names))
    out, at = [], 0
    for a, b in spans:
        if b <= at:
            continue
        out.append(text[at:max(a, at)] + "[redacted]")
        at = b
    return "".join(out) + text[at:]


def read_text(f: Path) -> str:
    """A file's text: by its byte order mark when it has one (UTF-16, UTF-8), else UTF-8 with errors replaced."""
    data = f.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


@dataclass
class Entry:
    path: Path  # as found, never resolved
    rel: str  # the part the scan reads: below a folder given, or a file's name
    kind: str  # "file", "folder" or "link"


def git_files(folder: Path) -> list[Path] | None:
    """The files below `folder` that its git work tree tracks or would add (`git ls-files -co --exclude-standard`),
    a submodule's own included; None when `folder` is in no work tree. What git ignores and has not committed (a
    local `__pycache__`) is never published, so it is never scanned; a committed file is, ignored or not."""
    try:
        r = subprocess.run(["git", "-C", str(folder), "ls-files", "-co", "--exclude-standard", "-z"],
                           capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    out = []
    for rel in sorted(set(os.fsdecode(x) for x in r.stdout.split(b"\0") if x)):
        f = folder / rel
        if f.is_dir() and not f.is_symlink():  # a submodule: its own work tree's files
            out += git_files(f) or []
        elif f.exists() or f.is_symlink():  # a tracked file deleted in the work tree is not there to read
            out.append(f)
    return out


def entries(paths: list[Path]) -> list[Entry]:
    """Every file, folder and symlink below `paths`, sorted, never following a link: in a git work tree, what git
    tracks or would add (`git_files`), else everything but `.git`."""
    out = []
    for p in paths:
        if p.is_symlink():
            out.append(Entry(p, p.name, "link"))
        elif p.is_file():
            out.append(Entry(p, p.name, "file"))
        elif p.is_dir():
            files = git_files(p)
            if files is None:
                found = [f for f in p.rglob("*") if ".git" not in f.relative_to(p).parts]  # never into a linked folder
            else:
                found = set(files)  # and the folders that hold them, for their names
                for f in files:
                    found |= {p / q for q in f.relative_to(p).parents if q != Path(".")}
            for f in sorted(found):
                kind = "link" if f.is_symlink() else "folder" if f.is_dir() else "file" if f.is_file() else ""
                if kind:
                    out.append(Entry(f, f.relative_to(p).as_posix(), kind))
    return out


def scan(paths: list[Path], names: Names, redact: bool = False) -> tuple[int, int, list[str]]:
    """(files examined, paths examined, `path:line: name` for every hit). A path's own hits read `path: name (path)`,
    a symlink's target's `path: name (link target)`. With `redact`, the names are hidden in all of it."""
    listed, found = entries(paths), []
    for e in listed:
        shown = str(e.path)
        if redact:
            shown = shown[:len(shown) - len(e.rel)] + redacted(e.rel, names)

        def report(where: str, hit: list[str], note: str = "") -> None:
            found.extend(f"{where}: {'[redacted]' if redact else n}{note}" for n in hit)

        report(shown, hits(e.rel, names), " (path)")
        if e.kind == "link":
            report(shown, hits(os.readlink(e.path), names), " (link target)")
        if e.kind != "file":
            continue
        text = read_text(e.path)
        if not hits(text, names):
            continue
        before = len(found)
        for i, line in enumerate(text.splitlines(), 1):
            report(f"{shown}:{i}", hits(line, names))
        if len(found) == before:  # a name across lines
            report(shown, hits(text, names))
    return sum(e.kind == "file" for e in listed), len(listed), found


def cmd_namescan(args) -> int:
    if args.export_list:  # what the engine repo's secret holds: the entries alone, no comment to leak or mask
        load_list(Path(args.names))  # a bad pattern stops it here, not in CI
        print("\n".join(entry_lines(Path(args.names))))
        return 0
    if not args.paths:
        print("okt namescan: give the paths to scan", file=sys.stderr)
        return 2
    paths = [Path(p) for p in args.paths]
    missing = [p for p in paths if not p.exists() and not p.is_symlink()]
    for p in missing:
        print(f"okt namescan: {p} does not exist", file=sys.stderr)
    if missing:
        return 1
    names = load_list(Path(args.names))
    derived = "no content repo (only the list)"
    try:
        extra = derived_names(names.words)
        names.plain |= extra
        derived = f"{len(extra)} from {core.ROOT}'s config and tree"
    except core.OrgError:
        pass
    count, listed, found = scan(paths, names, args.redact)
    for line in found:
        print(line)
    total = len(names.plain) + len(names.words) + len(names.patterns)
    print(f"okt namescan: {count} files examined, {listed} paths, {total} names ({derived}), {len(found)} hits",
          file=sys.stderr)
    if count == 0:
        print("okt namescan: no files examined: check the paths", file=sys.stderr)
        return 1
    return 1 if found else 0
