"""The engine's tests, run in a copy of the engine alone (docs/MULTI-ORG.md, "The test split").

Engine tests use fixture orgs only: no reliance on this repo's tree/, catalog/ or okt.org.json. This script exports
the engine into a temporary folder outside the repo, where no okt.org.json is above the engine, laid out as the engine
repo holds it, and runs its tests there with OKT_ROOT unset, as the engine's CI does. `--paths` prints the engine's
paths; `--scan-paths` those `make namescan` scans, from the content repo's root: the engine's paths while the engine is
the content repo's own files, and the whole engine folder (`engine`) once it is a folder of a content repo, a submodule
or a copy, with this script inside it. `--export <folder>` writes the engine repo's files to a new folder (phase 4
step 2).
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# The engine's folder, as found: an `engine` that is a link stays in the content repo that links it (like core.ROOT).
ROOT = Path(os.path.abspath(__file__)).parent.parent
# Every other module in tests/ is the content repo's: this tree's own limits and its real config.
ENGINE_TESTS = ("test_actions", "test_edits", "test_engine_layout", "test_guard", "test_hardening",
                "test_install_trust", "test_integrity", "test_multi_org", "test_namescan", "test_okt", "test_org",
                "test_standard", "test_plugin_sdlc")
SHARED_PATHS = ("tools", "plugins/sdlc", "templates", "docs/DESIGN.md", "docs/MANIFEST.md", "docs/ACTIONS.md",
                "docs/MULTI-ORG.md", "tests/orgconf.py", "tests/check_engine.py",
                "tests/fixtures/register-status-page", "tests/fixtures/status-pages.auto.tfvars",
                "tests/fixtures/router-version.json", *(f"tests/{m}.py" for m in ENGINE_TESTS))
# The engine repo's own root files, by their name in templates/engine/ and their place in the engine repo. While the
# engine is a content repo's files, the root's README.md, .gitignore, .github/ and .claude-plugin/ are the content
# repo's, so these wait in templates/engine/; the export places them, and step 2 of phase 4 leaves them placed.
TEMPLATES = "templates/engine"
PLACED = {"LICENSE": "LICENSE", "README.md": "README.md", "gitignore": ".gitignore",
          "marketplace.json": ".claude-plugin/marketplace.json", "ci.yml": ".github/workflows/ci.yml",
          "namescan.yml": ".github/workflows/namescan.yml"}
# The engine repo's license (MIT): in templates/engine/ until step 2 of phase 4 places it at the engine's root.
LICENSES = (f"{TEMPLATES}/LICENSE", "LICENSE")


def engine_paths(engine: Path) -> tuple[str, ...]:
    """The engine's paths, relative to the engine at `engine`: with its root files still in templates/engine/ (a
    content repo that holds the engine's files), the shared paths alone; else those and the placed root files."""
    if (engine / TEMPLATES).is_dir():
        return SHARED_PATHS
    return (*SHARED_PATHS, *PLACED.values())


ENGINE_PATHS = engine_paths(ROOT)


def scan_paths(engine: Path) -> tuple[str, ...]:
    """What `make namescan` scans, relative to the content repo's root: when the engine at `engine` is a folder of a
    content repo (the content root `find_root` gives is another folder), the whole engine folder, so every PR that
    moves the submodule is scanned with that repo's list and the names its config and tree give; else, the engine
    being the content repo's own files, the engine's paths."""
    if str(engine / "tools") not in sys.path:
        sys.path.insert(0, str(engine / "tools"))
    from okt_lib.core import find_root
    root = find_root(engine)
    if root is not None and root != engine:
        return (engine.relative_to(root).as_posix(),)
    return ENGINE_PATHS


def engine_files(engine: Path) -> list[str]:
    """Every file of the engine's paths, relative to `engine`: below a folder in a git work tree, what git tracks or
    would add (what a commit holds, no local `__pycache__`), else every file but `.git` and `__pycache__`."""
    if str(ROOT / "tools") not in sys.path:  # this script's own engine reads the one it exports
        sys.path.insert(0, str(ROOT / "tools"))
    from okt_lib.namescan import git_files
    out = []
    for rel in engine_paths(engine):
        p = engine / rel
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise SystemExit(f"check-engine: {p} is missing or a link; the engine's paths hold files and folders only")
        if p.is_file():
            out.append(rel)
            continue
        files = git_files(p)
        if files is None:
            files = [f for f in p.rglob("*") if not {".git", "__pycache__"} & set(f.relative_to(p).parts)]
        for f in files:
            if f.is_symlink():
                raise SystemExit(f"check-engine: {f} is a link; the engine holds files only")
            if f.is_file():
                out.append(f.relative_to(engine).as_posix())
    return sorted(set(out))


def export(engine: Path, dest: Path) -> int:
    """Write the engine repo's files to `dest`, a folder that is new or holds nothing but `.git`: the engine's paths
    as found under `engine`, with templates/engine/'s files placed at the root. Returns how many files it wrote."""
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise SystemExit(f"check-engine: {dest} is not a folder")
    if dest.is_dir() and any(p.name != ".git" for p in dest.iterdir()):
        raise SystemExit(f"check-engine: {dest} holds files; export into a new folder, or one with only .git")
    files = engine_files(engine)
    templates = [rel for rel in files if rel.startswith(TEMPLATES + "/")]
    unknown = sorted(set(rel[len(TEMPLATES) + 1:] for rel in templates) - set(PLACED))
    if unknown:
        raise SystemExit(f"check-engine: {TEMPLATES}/ holds {', '.join(unknown)}, which has no place in the engine")
    for rel in files:
        out = PLACED[rel[len(TEMPLATES) + 1:]] if rel in templates else rel
        (dest / out).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(engine / rel, dest / out)
    missing = [rel for rel in PLACED.values() if not (dest / rel).is_file()]
    if missing:
        raise SystemExit(f"check-engine: the export has no {', '.join(missing)}")
    return len(files)


def main(argv: list[str]) -> int:
    if argv == ["--paths"]:
        print("\n".join(ENGINE_PATHS))
        return 0
    if argv == ["--scan-paths"]:
        print("\n".join(scan_paths(ROOT)))
        return 0
    if len(argv) == 2 and argv[0] == "--export":
        dest = Path(os.path.abspath(argv[1]))
        n = export(ROOT, dest)
        print(f"check-engine: exported {n} files of {ROOT} to {dest}")
        return 0
    with tempfile.TemporaryDirectory(prefix="okt-engine-") as tmp:
        dest = Path(tmp).resolve()
        export(ROOT, dest)
        if not any((dest / p).is_file() for p in LICENSES):
            print(f"check-engine: the license ({' or '.join(LICENSES)}) is missing from the engine's paths",
                  file=sys.stderr)
            return 1
        above = [p for p in dest.parents if (p / "okt.org.json").exists()]
        if above:
            print(f"check-engine: {above[0]}/okt.org.json is above the copy; run it elsewhere (TMPDIR)", file=sys.stderr)
            return 1
        print(f"check-engine: {len(ENGINE_TESTS)} test modules in {dest}", flush=True)
        env = {k: v for k, v in os.environ.items() if k not in ("OKT_ROOT", "OKT_HOME")}
        return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "tests", *argv],
                              cwd=dest, env=env).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
