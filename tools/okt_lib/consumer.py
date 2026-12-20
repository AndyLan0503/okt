"""The consumer kit for cloud sessions, rendered from the org config (templates/consumer/, docs/MULTI-ORG.md).

Local machines get the hook and the MCP server from `make install-local`. A cloud session has no user settings, so
the repo carries the kit: `okt consumer render --dir <repo>` writes the session hook and the org-context skill with
the org's values, and prints the snippets a human merges into AGENTS.md, .claude/settings.json and .mcp.json.

It writes only inside `--dir`: never through a link, each file through a temp file renamed into place, and never over
a file that differs (a hook the repo changed) unless `--force`; then it prints what would change and writes nothing.
"""
from __future__ import annotations

import difflib
import os
import sys
import tempfile
from pathlib import Path

from . import core

KIT = core.ENGINE_DIR / "templates" / "consumer"
WRITTEN = (".agents/hooks/org-context.sh", ".agents/skills/org-context/SKILL.md")
PRINTED = ("AGENTS.snippet.md", "settings.snippet.json", "mcp.snippet.json")
# The values a shell file may hold: each matches a pattern in okt.org.json's validation that keeps quotes, `$`,
# backticks and newlines out. The title is any one line of text, so it goes only into Markdown.
SHELL_KEYS = ("org", "repo", "manifest_dir")


class RenderError(Exception):
    pass


def values(o=None) -> dict[str, str]:
    """The placeholders and the org's values. `org`, `repo` and `manifest_dir` match patterns safe in a shell file
    (SHELL_KEYS); `title` is one plain line of text, which `render` quotes inside YAML frontmatter."""
    o = o or core.org()
    return {"org": o.org, "title": o.title, "repo": o.repo, "manifest_dir": o.manifest_dir}


def yaml_quoted(value: str) -> str:
    """`value` inside a YAML double-quoted scalar: `\\` and `"` escaped (the title has no control characters)."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def render(text: str, o=None) -> str:
    """The template with the org's values. In YAML frontmatter, which the templates write as double-quoted scalars,
    each value is escaped for that quoting."""
    vals = values(o)

    def fill(part: str, esc=lambda v: v) -> str:
        for key, value in vals.items():
            part = part.replace("{{" + key + "}}", esc(value))
        return part

    if text.startswith("---\n") and "\n---\n" in text[4:]:
        end = text.index("\n---\n", 4) + 5
        return fill(text[:end], yaml_quoted) + fill(text[end:])
    return fill(text)


def _target(dest: Path, rel: str) -> Path:
    """`dest/rel`, refused when `dest` or any folder or file below it on the way is a link, or when the path would
    land outside `dest`."""
    out, cur = dest / rel, dest
    for part in ("", *Path(rel).parts):
        cur = cur / part if part else cur
        if cur.is_symlink():
            raise RenderError(f"{cur} is a link: the kit is written only inside {dest}, never through a link")
    if not str(out.resolve(strict=False)).startswith(str(dest.resolve()) + os.sep):
        raise RenderError(f"{out} resolves outside {dest}")
    return out


def _write(out: Path, text: str, mode: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=f".{out.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def render_kit(dest: Path, o=None, force: bool = False) -> tuple[list[str], str]:
    """Write the kit's files into `dest`; returns (a line per file, the snippets to merge). Raises RenderError, having
    written nothing, when a path goes through a link or out of `dest`, or a file there differs and `force` is off."""
    planned, refused = [], []
    for rel in WRITTEN:
        out = _target(dest, rel)
        text = render((KIT / rel).read_text(), o)
        old = out.read_text(errors="replace") if out.is_file() else None
        if out.exists() and old is None:
            raise RenderError(f"{out} exists and is not a file")
        if old is not None and old != text and not force:
            refused.append("".join(difflib.unified_diff(old.splitlines(True), text.splitlines(True),
                                                        f"a/{rel}", f"b/{rel}")))
        planned.append((rel, out, text, old))
    if refused:
        raise RenderError("these files differ from the kit; nothing was written. Keep your changes, or run again "
                          "with --force to replace them:\n" + "".join(refused))
    lines = []
    for rel, out, text, old in planned:
        mode = 0o755 if rel.endswith(".sh") else 0o644
        if old == text:
            if mode & 0o100 and not out.stat().st_mode & 0o100:  # an unchanged hook that lost its execute bit
                os.chmod(out, mode)
                lines.append(f"~ {rel} (made executable)")
            else:
                lines.append(f"= {rel}")
            continue
        _write(out, text, mode)
        lines.append(f"+ {rel}" if old is None else f"~ {rel}")
    snippets = "\n".join(f"--- {name}\n{render((KIT / name).read_text(), o)}" for name in PRINTED)
    return lines, snippets


def cmd_consumer_render(args) -> int:
    dest = Path(os.path.abspath(args.dir or "."))
    if not dest.is_dir():
        print(f"okt consumer render: {dest} is not a folder", file=sys.stderr)
        return 1
    try:
        written, snippets = render_kit(dest, force=getattr(args, "force", False))
    except RenderError as e:
        print(f"okt consumer render: {e}", file=sys.stderr)
        return 1
    for line in written:
        print(line)
    print("Merge these by hand (templates/consumer/README.md):\n" + snippets, end="")
    return 0
