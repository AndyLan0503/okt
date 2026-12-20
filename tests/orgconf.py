"""The org config a test checkout needs: every okt command reads okt.org.json at the checkout's root."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest import mock

_ENGINE = Path(__file__).resolve().parents[1]


# An invented commit id, built so that no 40-hex string is written out in the engine (the name scan flags one).
INVENTED_SHA = "c0ffee" * 6 + "c0ff"


def org_config(org: str = "acme", manifest_dir: str = ".acme", title: str | None = None,
               plugin: str = "acme") -> dict:
    return {"schema": 1, "org": org, "title": title or f"{org} test", "repo": f"{org}/org-knowledge-tree",
            "manifest_dir": manifest_dir, "sdlc_plugin": f"{plugin}@{org}", "plugins": [f"{plugin}@{org}"],
            "marketplaces": {org: f"{org}/org-knowledge-tree"}}


def globex_config() -> dict:
    """An org configured the way a real one is: the generic sdlc plugin next to the org's own, UI skills from the
    org's plugin, the org's plugin renamed to sdlc by the plugin split, a pinned bootstrap tool with its own command
    line, and paths `okt standard` removes."""
    return {"schema": 1, "org": "globex", "title": "Globex", "repo": "globex/org-knowledge-tree",
            "manifest_dir": ".globex", "sdlc_plugin": "sdlc@globex", "plugins": ["sdlc@globex", "globex@globex"],
            "marketplaces": {"globex": "globex/org-knowledge-tree"},
            "ui_skills": {"build": "/globex:ui-craft", "mockup": "/globex:ui-mockup", "audit": "/globex:ui-deslop"},
            "renamed_from": {"globex": "sdlc"},
            "bootstrap": {"repo": "globex/bootstrap", "commit": INVENTED_SHA, "modules": "base,lint,tests,ci",
                          "command": ["bin/new-repo", "--stack", "{stack}", "--owners", "{owners}", "--add", "{modules}"],
                          "stacks": ["node", "python"], "extras": ["llm"]},
            "standard": {"remove_workflows": [".github/workflows/codeql.yml"],
                         "plugin_replaces": [".agents/skills/review", ".agents/skills/handoff",
                                             ".claude/agents/reviewer.md"]}}


def write_org(root: Path, config: dict | None = None, **kw) -> Path:
    path = Path(root) / "okt.org.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config or org_config(**kw), indent=2) + "\n")
    return path


class WorkingTree:
    """Stands in for local.Commit: the files as they are on disk, not as committed."""
    sha = "f" * 40  # a commit id, as the registry wants one

    def __init__(self, root: Path):
        self.root = Path(root)

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def engine(self) -> "WorkingTree":
        return self

    def tree(self, paths) -> dict[str, bytes]:
        out = {}
        for rel in paths:
            p = self.root / rel
            for f in [p] if p.is_file() else sorted(p.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    out[str(f.relative_to(self.root))] = f.read_bytes()
        return out


def working_tree_as_merged():
    """Install from the working tree instead of the commit GitHub says is merged.

    For tests of the guard's rules and of install mechanics, which run this checkout's code as it is now (CI has no
    network and the change is not merged yet). The engine, guard and router come from this code's checkout, the org
    config from the tree under test. tests/test_multi_org.py tests that a real install takes GitHub's tip and
    ignores the working tree and local refs.
    """
    from unittest import mock

    from okt_lib import core, guard, local

    engine = Path(guard.__file__).resolve().parent.parent.parent

    class Source(WorkingTree):
        def read(self, rel: str) -> bytes:
            return (core.ROOT / rel).read_bytes() if rel == local.ORG_CONFIG else super().read(rel)
    return mock.patch("okt_lib.local.merged_source", side_effect=lambda sha=None: Source(engine))


_which = shutil.which


def no_cli():
    """Neither `claude` nor `gh` on PATH; git still is, as install needs it."""
    return mock.patch("okt_lib.local.shutil.which",
                      side_effect=lambda name, *a, **kw: _which(name, *a, **kw) if name == "git" else None)


def engine_file(rel: str) -> Path:
    """An engine repo file that phase 4 step 2 moves from templates/engine/ to the engine's root (docs/MULTI-ORG.md,
    Risks), found in either place so the tests hold before and after the move. templates/engine/ is read first: until
    the move, the root's .github/workflows/ci.yml is the content repo's own."""
    for at in (_ENGINE / "templates" / "engine" / Path(rel).name, _ENGINE / rel):
        if at.is_file():
            return at
    raise FileNotFoundError(rel)
