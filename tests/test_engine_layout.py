"""The engine as a submodule: a content repo pins it at `engine/` (docs/MULTI-ORG.md, Layout and phase 4).

The engine finds its content repo from where its code lives, and install reads the engine from the engine commit the
content repo's merged commit pins, from the submodule's git folder: never the submodule's working tree.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from orgconf import engine_file, org_config
from test_multi_org import EngineCopy, InstalledCase
from test_okt import HERE
from test_org import GIT

ORG = "globex"
TITLE = "Globex"
NODE = "---\nkind: node\ntitle: {t}\nsummary: {t} node\nowners: [\"@o\"]\n{x}---\n{t} body.\n"
SUBMODULE = [*GIT, "-c", "protocol.file.allow=always"]


def copy_engine(dest: Path) -> Path:
    """The engine's own files, as the engine repo holds them."""
    ignore = shutil.ignore_patterns("__pycache__")
    for d in ("tools", "templates"):
        shutil.copytree(HERE.parent / d, dest / d, ignore=ignore)
    return dest


def okt(entry: Path, *argv, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(entry), *argv], capture_output=True, text=True, cwd=str(cwd),
                          env=env, timeout=120)


class RootTest(unittest.TestCase):
    """core.ROOT: OKT_ROOT, else the nearest folder above the engine that holds okt.org.json."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("OKT_")}

    def test_both_layouts_find_the_content_repo(self):
        config = json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")) + "\n"
        flat = copy_engine(self.base / "flat")
        (flat / "okt.org.json").write_text(config)
        content = self.base / "content"
        copy_engine(content / "engine")
        (content / "okt.org.json").write_text(config)
        for name, entry in (("flat", flat / "tools" / "okt"), ("submodule", content / "engine" / "tools" / "okt")):
            with self.subTest(name):
                r = okt(entry, "ui-skills", cwd=self.base, env=self.env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("No org UI skills", r.stdout)
                r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                                    "from okt_lib import core; print(core.ROOT)", str(entry.parent)],
                                   capture_output=True, text=True, env=self.env)
                self.assertEqual(r.stdout.strip(), str(flat if name == "flat" else content))

    def root_of(self, entry: Path) -> str:
        r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "from okt_lib import core; print(core.ROOT)", str(entry.parent)],
                           capture_output=True, text=True, env=self.env)
        return r.stdout.strip()

    def test_the_search_stops_at_the_engines_own_repo(self):
        # An engine checkout of its own, in a folder that happens to hold someone's okt.org.json higher up: the
        # search never climbs out of the engine's repo.
        config = json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")) + "\n"
        (self.base / "okt.org.json").write_text(config)
        alone = copy_engine(self.base / "repos" / "okt")
        subprocess.run([*GIT, "init", "-q", str(alone)], check=True)
        self.assertEqual(self.root_of(alone / "tools" / "okt"), str(alone))
        r = okt(alone / "tools" / "okt", "ui-skills", cwd=self.base, env=self.env)
        self.assertIn(f"no okt.org.json in {alone} (the search stops at a git repository root)", r.stderr)
        # A content repo stops the search too: an okt.org.json above it is not its own.
        content = self.base / "repos" / "content"
        copy_engine(content / "engine" / "nested")
        subprocess.run([*GIT, "init", "-q", str(content)], check=True)
        self.assertEqual(self.root_of(content / "engine" / "nested" / "tools" / "okt"),
                         str(content / "engine" / "nested"))
        # The engine as a submodule (its .git a file into the superproject's modules/) finds the content repo.
        sub = self.base / "repos" / "withsub"
        copy_engine(sub / "engine")
        subprocess.run([*GIT, "init", "-q", str(sub)], check=True)
        (sub / "okt.org.json").write_text(config)
        (sub / "engine" / ".git").write_text("gitdir: ../.git/modules/engine\n")
        self.assertEqual(self.root_of(sub / "engine" / "tools" / "okt"), str(sub))
        # The engine cloned in place (its .git a folder) inside a content repo finds the content repo too.
        clone = self.base / "repos" / "withclone"
        copy_engine(clone / "engine")
        subprocess.run([*GIT, "init", "-q", str(clone)], check=True)
        subprocess.run([*GIT, "init", "-q", str(clone / "engine")], check=True)
        (clone / "okt.org.json").write_text(config)
        self.assertEqual(self.root_of(clone / "engine" / "tools" / "okt"), str(clone))
        r = okt(clone / "engine" / "tools" / "okt", "ui-skills", cwd=self.base, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # A worktree's .git is a file too, into worktrees/: still its own repo.
        (alone / ".git").rename(self.base / "alone.git")
        (alone / ".git").write_text(f"gitdir: {self.base}/main/.git/worktrees/okt\n")
        self.assertEqual(self.root_of(alone / "tools" / "okt"), str(alone))

    def test_a_linked_engine_serves_the_content_repo_that_links_it(self):
        # `engine` as a link to a local engine checkout: the engine's path as found, never the link's target.
        config = json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")) + "\n"
        target = copy_engine(self.base / "dev" / "okt")
        subprocess.run([*GIT, "init", "-q", str(target)], check=True)
        content = self.base / "content"
        content.mkdir()
        subprocess.run([*GIT, "init", "-q", str(content)], check=True)
        (content / "okt.org.json").write_text(config)
        (content / "engine").symlink_to(target)
        self.assertEqual(self.root_of(content / "engine" / "tools" / "okt"), str(content))
        r = okt(content / "engine" / "tools" / "okt", "ui-skills", cwd=self.base, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_engine_alone_names_the_file_it_looked_for(self):
        engine = copy_engine(self.base / "okt")
        r = okt(engine / "tools" / "okt", "ui-skills", cwd=self.base, env=self.env)
        self.assertNotEqual(r.returncode, 0)
        # No git repository: it looked up to the file system's root, and says so.
        self.assertIn(f"no okt.org.json in {engine} or the folders above it up to /", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        # OKT_ROOT still points it at a content repo.
        (self.base / "content").mkdir()
        (self.base / "content" / "okt.org.json").write_text(json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")))
        r = okt(engine / "tools" / "okt", "ui-skills", cwd=self.base,
                env={**self.env, "OKT_ROOT": str(self.base / "content")})
        self.assertEqual(r.returncode, 0, r.stderr)


class ExpectedUnitsTest(unittest.TestCase):
    """The units the engine names (core.EXPECTED_UNITS) are the contract an org's tree provides; the engine ships a
    starter for each in templates/content/tree/, which a new org copies (docs/MULTI-ORG.md)."""

    def build(self, tree: Path):
        from okt_lib import core, graph
        import datetime as dt
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        shutil.copytree(tree, root / "tree")
        (root / "okt.org.json").write_text(json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")) + "\n")
        prev = core.set_root(root)
        self.addCleanup(core.set_root, prev)
        _, errors, warnings, _ = graph.build(today=dt.date(2027, 1, 1))
        return root, errors, warnings

    def test_the_starters_provide_every_expected_unit_and_build_with_a_warning_for_each_placeholder(self):
        from okt_lib import core
        starters = HERE.parent / "templates" / "content" / "tree"
        self.assertEqual({p.stem for p in starters.glob("*.md")} - {"NODE"}, set(core.EXPECTED_UNITS))
        _, errors, warnings = self.build(starters)
        self.assertEqual(errors, [])
        expected = ["tree/NODE.md: `title` holds the placeholder <Org title>; write the org's own",
                    "tree/NODE.md: `summary` holds the placeholder <Org title>; write the org's own",
                    "tree/NODE.md: `owners` holds the placeholder <owner>; write the org's own",
                    "tree/house-style.md: `brief` holds the placeholder <The org's type, shapes, palette roles and "
                    "controls in a few lines.>; write the org's own"]
        for unit in sorted(core.EXPECTED_UNITS):
            expected += [f"tree/{unit}.md: `owners` holds the placeholder <owner>; write the org's own",
                         f"tree/{unit}.md: `review_by` holds the placeholder <YYYY-MM-DD>; write the org's own"]
        self.assertEqual(sorted(warnings), sorted(expected))
        # Each filled in, the starters build clean.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        filled = Path(tmp.name) / "tree"
        shutil.copytree(starters, filled)
        for f in filled.glob("*.md"):
            f.write_text(f.read_text().replace("<Org title>", "Globex").replace("@<owner>", "@someone")
                         .replace("<YYYY-MM-DD>", "2030-01-01")
                         .replace("<The org's type, shapes, palette roles and controls in a few lines.>", "Plain."))
        self.assertEqual(self.build(filled)[1:], ([], []))

    def test_a_placeholder_is_a_capital_after_the_angle_bracket_in_prose_and_anything_in_owners(self):
        from okt_lib import core
        self.assertEqual(core.placeholders({"summary": "Edit contracts/<name>.md on a <type>/<slug> branch",
                                            "owners": ["@someone"], "review_by": "2030-01-01"}, ("summary",), "f"), [])
        self.assertEqual(len(core.placeholders({"brief": "<Your org> rules", "owners": ["@<handle>"],
                                                "review_by": "<date>"}, ("brief",), "f")), 3)

    def test_an_expected_unit_at_another_node_is_named_for_a_move_to_the_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name) / "tree"
        shutil.copytree(HERE.parent / "templates" / "content" / "tree", tree)
        (tree / "platform").mkdir()
        (tree / "platform" / "NODE.md").write_text('---\nkind: node\ntitle: Platform\nsummary: x\nowners: ["@o"]\n'
                                                   "---\nx\n")
        (tree / "new-repo.md").rename(tree / "platform" / "new-repo.md")
        _, errors, warnings = self.build(tree)
        self.assertEqual(errors, [])
        self.assertIn("tree: no unit `new-repo` at the root node (the runbook that sets up a new repo; the session "
                      "start and `okt standard` point to it); the engine names it (docs/MULTI-ORG.md, \"What an org's "
                      "tree provides\"); move `platform/new-repo` to the root node", warnings)

    def test_a_tree_missing_a_unit_gets_a_warning_for_each(self):
        from okt_lib import core
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name) / "tree"
        shutil.copytree(HERE.parent / "templates" / "content" / "tree", tree)
        (tree / "house-style.md").unlink()
        (tree / "new-repo.md").unlink()
        _, errors, warnings = self.build(tree)
        self.assertEqual(errors, [])
        missing = [w for w in warnings if w.startswith("tree: no unit")]
        self.assertEqual(missing, [f"tree: no unit `{u}` at the root node ({core.EXPECTED_UNITS[u]}); the engine names it "
                                   "(docs/MULTI-ORG.md, \"What an org's tree provides\")"
                                   for u in ("new-repo", "house-style")])

    def test_every_unit_the_engine_names_is_expected(self):
        # Every `okt get <id>` the engine's code tells a session to run names an expected unit.
        from okt_lib import core
        named = set()
        for f in (HERE.parent / "tools" / "okt_lib").glob("*.py"):
            named |= set(re.findall(r"okt get ([a-z][a-z0-9-]+)", f.read_text()))
        self.assertTrue(named)
        self.assertLessEqual(named, set(core.EXPECTED_UNITS))
        self.assertNotRegex((HERE.parent / "tools" / "okt_lib" / "standard.py").read_text(), r"\btree/[\w-]+\.md")


class BootstrapConfigTest(unittest.TestCase):
    """The bootstrap tool `okt standard bootstrap` runs is the org's, in okt.org.json: the engine pins none."""

    def test_the_bootstrap_key(self):
        from okt_lib.org import OrgError, parse
        good = {"repo": "Owner/tool", "commit": "a" * 40, "modules": "core,ci",
                "command": ["setup", "--stack", "{stack}", "--to", "{owners}"], "stacks": ["go"]}
        o = parse({**org_config(ORG, ".globex"), "bootstrap": good})
        self.assertEqual(o.bootstrap, ("Owner/tool", "a" * 40, "core,ci", ("setup", "--stack", "{stack}", "--to",
                                                                           "{owners}"), ("go",), ()))
        self.assertIsNone(parse(org_config(ORG, ".globex")).bootstrap)
        no_stack = {**good, "command": ["bin/new", "--yes"]}
        del no_stack["stacks"]
        self.assertEqual(parse({**org_config(ORG, ".globex"), "bootstrap": no_stack}).bootstrap.stacks, ())
        for bad in ({}, {**good, "commit": "abc"}, {**good, "repo": "x"}, {**good, "modules": "a,,b"},
                    {**good, "url": "https://x"}, ["Owner/tool"], {**good, "command": []},
                    {**good, "command": ["../setup.sh"]}, {**good, "command": ["/bin/sh", "-c", "x"]},
                    {**good, "command": ["setup", "$(id)"]}, {**good, "command": ["setup", "{name}"]},
                    {**good, "stacks": []}, {**good, "stacks": ["Go!"]}, {**good, "extras": ["a", "a"]},
                    no_stack | {"stacks": ["go"]}, {k: v for k, v in good.items() if k != "stacks"},
                    {k: v for k, v in good.items() if k != "command"}):
            with self.subTest(bad=bad), self.assertRaises(OrgError):
                parse({**org_config(ORG, ".globex"), "bootstrap": bad})

    def test_without_one_bootstrap_says_so(self):
        from okt_lib import core, standard
        with unittest.mock.patch.object(core, "org", return_value=__import__("okt_lib.org").org.parse(
                org_config(ORG, ".globex"))):
            self.assertEqual(standard.find_bootstrap(), (None, "okt.org.json names no `bootstrap` tool: set up the "
                                                               "repo by hand, then `okt standard init`."))
            self.assertEqual(standard.bootstrap_places(), ())

    def test_bootstrap_looks_only_outside_the_caches_uninstall_deletes(self):
        from okt_lib import core, org, standard
        conf = {**org_config(ORG, ".globex"), "bootstrap": {"repo": "Owner/tool", "commit": "a" * 40, "modules": "x",
                                                             "command": ["setup"]}}
        with unittest.mock.patch.object(core, "org", return_value=org.parse(conf)):
            self.assertEqual(standard.bootstrap_places(), ("~/repos/tool", "~/tool"))


class StandardConfigTest(unittest.TestCase):
    """What `okt standard` removes from a repo is the org's choice (okt.org.json `standard`): with none, nothing."""

    def test_the_standard_key(self):
        from okt_lib.org import OrgError, parse
        good = {"remove_workflows": [".github/workflows/codeql.yml"], "plugin_replaces": [".agents/skills/review"]}
        o = parse({**org_config(ORG, ".globex"), "standard": good})
        self.assertEqual((o.remove_workflows, o.plugin_replaces),
                         ((".github/workflows/codeql.yml",), (".agents/skills/review",)))
        o = parse(org_config(ORG, ".globex"))
        self.assertEqual((o.remove_workflows, o.plugin_replaces), ((), ()))
        for bad in ({}, {"remove_workflows": []}, {"remove_workflows": ["codeql.yml"]},
                    {"remove_workflows": [".github/workflows/../x.yml"]}, {"plugin_replaces": ["../x"]},
                    {"plugin_replaces": ["/etc"]}, {"plugin_replaces": [".git"]}, {"plugin_replaces": ["a/.git/x"]},
                    {"plugin_replaces": ["a/./b"]}, {"plugin_replaces": ["."]}, {"other": ["x"]}, ["x"]):
            with self.subTest(bad=bad), self.assertRaises(OrgError):
                parse({**org_config(ORG, ".globex"), "standard": bad})

    def test_an_org_that_asks_for_nothing_keeps_its_security_workflows(self):
        from okt_lib import core
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        (base / "content").mkdir()
        (base / "content" / "okt.org.json").write_text(json.dumps(org_config(ORG, ".globex", TITLE, "sdlc")))
        repo = base / "repo"
        files = {".github/workflows/codeql.yml": "name: scan\n", ".github/workflows/dependency-review.yml": "x\n",
                 ".agents/skills/review/SKILL.md": "x\n", "AGENTS.md": "# demo\n", "Makefile": "check:\n\ttrue\n"}
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        r = okt(HERE.parent / "tools" / "okt", "standard", "init", "--dir", str(repo), "--summary", "A demo.",
                "--owner", "@o", cwd=base, env={**self.env(), "OKT_ROOT": str(base / "content")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("removed", r.stdout)
        for rel in files:
            self.assertTrue((repo / rel).exists(), rel)
        prev = core.set_root(base / "content")
        self.addCleanup(core.set_root, prev)
        from okt_lib import standard
        self.assertNotIn("no workflow the org standard removes", [w for ok, w, _f in standard.checks(repo) if not ok])

    def env(self) -> dict:
        return {k: v for k, v in os.environ.items() if not k.startswith("OKT_")}


class LicenseTest(unittest.TestCase):
    """The engine repo is public under the MIT license; step 2 of phase 4 places it at the engine's root."""

    def test_the_engine_carries_the_mit_license_and_check_engine_copies_it(self):
        import check_engine
        text = engine_file("LICENSE").read_text()
        self.assertTrue(text.startswith("MIT License\n\nCopyright (c) 2026 AndyLan0503\n"), text[:80])
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND', text)
        self.assertTrue(any(lic == p or lic.startswith(p + "/") for lic in check_engine.LICENSES
                            for p in check_engine.ENGINE_PATHS))


class ExportTest(unittest.TestCase):
    """`check_engine.py --export` writes the engine repo as phase 4 step 2 creates it: the engine's paths, with
    templates/engine/'s files placed at the root, and nothing else."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def export(self, engine: Path, dest: Path) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("OKT_")}
        return subprocess.run([sys.executable, str(engine / "tests" / "check_engine.py"), "--export", str(dest)],
                              capture_output=True, text=True, timeout=120, env=env)

    def files(self, folder: Path) -> dict[str, bytes]:
        return {f.relative_to(folder).as_posix(): f.read_bytes() for f in sorted(folder.rglob("*"))
                if f.is_file() and ".git" not in f.relative_to(folder).parts}

    def test_the_export_places_the_root_files_and_exports_itself_unchanged(self):
        import check_engine
        first = self.base / "first"
        r = self.export(HERE.parent, first)
        self.assertEqual(r.returncode, 0, r.stderr)
        files = self.files(first)
        self.assertIn(f"exported {len(files)} files", r.stdout)
        for rel in check_engine.PLACED.values():
            self.assertIn(rel, files)
        self.assertTrue(files["LICENSE"].startswith(b"MIT License\n"))
        self.assertIn("./plugins/sdlc", files[".claude-plugin/marketplace.json"].decode())
        self.assertFalse((first / "templates" / "engine").exists())
        self.assertFalse([rel for rel in files if "__pycache__" in rel or rel.endswith(".pyc")])
        self.assertIn("tools/okt_lib/guard.py", files)
        self.assertTrue(os.access(first / "tools" / "okt", os.X_OK))
        # The export is the engine repo: its own paths hold every file, and it exports itself byte for byte.
        self.assertEqual(check_engine.engine_paths(first), (*check_engine.SHARED_PATHS, *check_engine.PLACED.values()))
        second = self.base / "second"
        r = self.export(first, second)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.files(second), files)

    def test_root_files_in_templates_engine_are_placed_and_an_unknown_one_is_refused(self):
        import check_engine
        engine = self.base / "engine"
        self.assertEqual(self.export(HERE.parent, engine).returncode, 0)
        placed = self.files(engine)
        source = self.base / "source"
        shutil.copytree(engine, source)
        (source / "templates" / "engine").mkdir()
        for name, rel in check_engine.PLACED.items():
            (source / rel).rename(source / "templates" / "engine" / name)
        out = self.base / "out"
        r = self.export(source, out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.files(out), placed)
        (source / "templates" / "engine" / "CODEOWNERS").write_text("* @o\n")
        r = self.export(source, self.base / "refused")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CODEOWNERS, which has no place in the engine", r.stdout + r.stderr)

    def test_the_export_writes_only_into_a_new_folder_or_one_with_only_git(self):
        held = self.base / "held"
        (held / ".git").mkdir(parents=True)
        (held / "notes.md").write_text("mine\n")
        r = self.export(HERE.parent, held)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("holds files", r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in held.iterdir()), [".git", "notes.md"])
        (held / "notes.md").unlink()
        r = self.export(HERE.parent, held)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((held / "LICENSE").is_file())


class MarketplaceTest(unittest.TestCase):
    """After extraction the engine repo publishes `sdlc` in its marketplace `okt`; the content repo only its own."""

    def test_the_engines_marketplace_publishes_sdlc_as_okt(self):
        market = json.loads(engine_file(".claude-plugin/marketplace.json").read_text())
        self.assertEqual(market["name"], "okt")
        self.assertEqual([(p["name"], p["source"]) for p in market["plugins"]], [("sdlc", "./plugins/sdlc")])
        manifest = json.loads((HERE.parent / "plugins" / "sdlc" / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual((manifest["name"], manifest["description"]),
                         (market["plugins"][0]["name"], market["plugins"][0]["description"]))

    def test_ui_skills_are_checked_in_the_marketplace_that_publishes_them(self):
        from okt_lib import core, graph
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "engine" / ".claude-plugin").mkdir(parents=True)
        shutil.copy(engine_file(".claude-plugin/marketplace.json"),
                    root / "engine" / ".claude-plugin" / "marketplace.json")
        (root / "engine" / "plugins" / "sdlc" / "skills" / "ship").mkdir(parents=True)
        (root / "engine" / "plugins" / "sdlc" / "skills" / "ship" / "SKILL.md").write_text("x\n")
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
            {"name": ORG, "plugins": [{"name": "ui", "source": "./plugins/ui"}]}))
        (root / "plugins" / "ui" / "skills" / "craft").mkdir(parents=True)
        (root / "plugins" / "ui" / "skills" / "craft" / "SKILL.md").write_text("x\n")
        config = {**org_config(ORG, ".globex", TITLE, "sdlc"), "sdlc_plugin": "sdlc@okt",
                  "plugins": ["sdlc@okt", f"ui@{ORG}", f"far@{ORG}"],
                  "marketplaces": {"okt": "Owner/okt", ORG: f"{ORG}/org-knowledge-tree"}}
        prev = core.set_root(root)
        self.addCleanup(core.set_root, prev)
        for ui, errors in (({"build": "/ui:craft", "mockup": "/sdlc:ship", "audit": "/far:audit"}, []),
                           ({"build": "/ui:crafts", "mockup": "/sdlc:shipit"}, [
                               "okt.org.json: `ui_skills` build: /ui:crafts is no skill of the ui plugin "
                               "(plugins/ui/skills/crafts/SKILL.md is missing)",
                               "okt.org.json: `ui_skills` mockup: /sdlc:shipit is no skill of the sdlc plugin "
                               "(engine/plugins/sdlc/skills/shipit/SKILL.md is missing)"])):
            with self.subTest(ui=ui):
                (root / "okt.org.json").write_text(json.dumps({**config, "ui_skills": ui}))
                core._ORG.pop(root, None)
                self.assertEqual(graph.ui_skill_errors(), errors)


class ConsumerKitTest(EngineCopy):
    """`okt consumer render` writes the cloud-session kit with the org's values: nothing of another org, and the hook
    works with the engine committed in the tree or as its submodule."""

    def test_the_kit_names_only_the_org_and_its_hook_works(self):
        acme = self.checkout(self.base / "kit" / "acme", org_config("acme", ".acme", "Acme Corp"))
        app = self.repo("app", "git@github.com:acme/app.git")
        r = self.okt("consumer", "render", "--dir", str(app), co=acme)
        self.assertIn("+ .agents/hooks/org-context.sh", r.stdout)
        kit = [app / ".agents" / "hooks" / "org-context.sh", app / ".agents" / "skills" / "org-context" / "SKILL.md"]
        text = r.stdout + "".join(p.read_text() for p in kit)
        for name in ("{{", "}}", ORG):  # no placeholder left, and no other org's name
            self.assertNotIn(name, text.lower())
        self.assertIn("in the Acme Corp knowledge tree (`acme/org-knowledge-tree`)", text)
        self.assertIn("DEFAULT_ORG='acme'", text)
        self.assertIn("anything under `.acme/`", text)
        # The engine as the content repo's submodule: the hook finds engine/tools/okt.
        nested = self.base / "nested" / "org-knowledge-tree"
        copy_engine(nested / "engine")
        shutil.copytree(acme / "tree", nested / "tree")
        shutil.copy(acme / "okt.org.json", nested / "okt.org.json")
        for home in (acme, nested):
            with self.subTest(home=home.parent.name):
                r = subprocess.run([str(kit[0])], capture_output=True, text=True, timeout=120, cwd=str(app),
                                   env={**self.env, "OKT_HOME": str(home), "CLAUDE_PROJECT_DIR": str(app)})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("unavailable", r.stdout)
                self.assertIn("Acme Corp", r.stdout)
                engine = home / "engine" if home == nested else home
                self.assertIn(f"CLI: `{engine}/tools/okt`", r.stdout)
        # Outside the org, the hook says nothing.
        other = self.repo("other", "git@github.com:someone/else.git")
        r = subprocess.run([str(kit[0])], capture_output=True, text=True, timeout=60, cwd=str(other),
                           env={**self.env, "OKT_HOME": str(acme), "CLAUDE_PROJECT_DIR": str(other)})
        self.assertEqual(r.stdout, "")


    def kit_app(self, title="Acme Corp"):
        acme = self.checkout(self.base / "kit" / "acme", org_config("acme", ".acme", title))
        return acme, self.repo("app", "git@github.com:acme/app.git")

    def test_the_hooks_clone_is_under_the_org_the_router_passes(self):
        acme, app = self.kit_app()
        self.okt("consumer", "render", "--dir", str(app), co=acme)
        other = self.repo("gapp", "git@github.com:globex/app.git")
        cache = self.base / "xdg-cache"
        env = {k: v for k, v in self.env.items() if k != "OKT_HOME"}
        env.update(OKT_ORG="globex", OKT_MANIFEST_DIR=".globex", OKT_REPO="globex/org-knowledge-tree",
                   OKT_URL=f"file://{self.base}/missing", XDG_CACHE_HOME=str(cache), CLAUDE_PROJECT_DIR=str(other))
        r = subprocess.run([str(app / ".agents" / "hooks" / "org-context.sh")], capture_output=True, text=True,
                           timeout=120, cwd=str(other), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Org context unavailable", r.stdout)
        self.assertEqual([p.name for p in (cache / "okt").iterdir()], ["globex"])

    def test_render_never_writes_through_a_link(self):
        acme, app = self.kit_app()
        decoy = self.base / "decoy"
        decoy.mkdir()
        (decoy / "org-context.sh").write_text("decoy\n")
        (app / ".agents").mkdir()
        (app / ".agents" / "hooks").symlink_to(decoy)  # a folder on the way
        r = self.okt("consumer", "render", "--dir", str(app), co=acme, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{app}/.agents/hooks is a link", r.stderr)
        self.assertEqual((decoy / "org-context.sh").read_text(), "decoy\n")
        self.assertFalse((app / ".agents" / "skills").exists())  # nothing written at all
        (app / ".agents" / "hooks").unlink()
        (app / ".agents" / "hooks").mkdir()
        (app / ".agents" / "hooks" / "org-context.sh").symlink_to(decoy / "org-context.sh")  # the file itself
        r = self.okt("consumer", "render", "--dir", str(app), "--force", co=acme, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("org-context.sh is a link", r.stderr)
        self.assertEqual((decoy / "org-context.sh").read_text(), "decoy\n")
        linked = self.base / "linked-app"
        linked.symlink_to(app)  # --dir itself
        r = self.okt("consumer", "render", "--dir", str(linked), co=acme, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{linked} is a link", r.stderr)

    def test_render_keeps_a_changed_hook_unless_forced(self):
        acme, app = self.kit_app()
        hook = app / ".agents" / "hooks" / "org-context.sh"
        r = self.okt("consumer", "render", "--dir", str(app), co=acme)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(hook.stat().st_mode & 0o100)
        hook.chmod(0o644)  # unchanged text, execute bit lost (a copy, an archive): render restores it
        r = self.okt("consumer", "render", "--dir", str(app), co=acme)
        self.assertIn("~ .agents/hooks/org-context.sh (made executable)", r.stdout)
        self.assertTrue(hook.stat().st_mode & 0o100)
        hook.write_text(hook.read_text() + "# our own step\n")
        r = self.okt("consumer", "render", "--dir", str(app), co=acme, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing was written", r.stderr)
        self.assertIn("-# our own step", r.stderr)  # what would change
        self.assertIn("# our own step", hook.read_text())
        r = self.okt("consumer", "render", "--dir", str(app), "--force", co=acme)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("~ .agents/hooks/org-context.sh", r.stdout)
        self.assertIn("= .agents/skills/org-context/SKILL.md", r.stdout)
        self.assertNotIn("# our own step", hook.read_text())
        self.assertTrue(hook.stat().st_mode & 0o100)
        self.assertEqual(sorted(p.name for p in hook.parent.iterdir()), ["org-context.sh"])  # no temp file left

    def test_a_title_with_yaml_syntax_stays_one_string(self):
        from okt_lib import consumer
        for title in ("Acme: Corp #1", 'Acme "the" \\ Corp'):
            with self.subTest(title=title):
                acme, app = self.kit_app(title)
                r = self.okt("consumer", "render", "--dir", str(app), co=acme)
                self.assertEqual(r.returncode, 0, r.stderr)
                head = (app / ".agents" / "skills" / "org-context" / "SKILL.md").read_text().split("\n---\n")[0]
                line = next(x for x in head.splitlines() if x.startswith("description: "))
                # A YAML double-quoted scalar with only \\ and \" escapes reads the same as a JSON string.
                self.assertTrue(json.loads(line[len("description: "):]).startswith(
                    f"Pull org-level context from the {title} knowledge tree. "))
                shutil.rmtree(self.base / "kit")
                shutil.rmtree(self.base / "work")
        # The shell file takes only the values whose patterns keep quotes, `$` and newlines out.
        hook = (consumer.KIT / consumer.WRITTEN[0]).read_text()
        keys = set(re.findall(r"\{\{(\w+)\}\}", hook))
        self.assertEqual(keys, set(consumer.SHELL_KEYS))

    def test_a_sibling_tree_counts_only_with_the_orgs_own_origin(self):
        acme = self.checkout(self.base / "kit" / "acme", org_config("acme", ".acme", "Acme Corp"))
        rendered = self.repo("app", "git@github.com:acme/app.git")
        self.assertEqual(self.okt("consumer", "render", "--dir", str(rendered), co=acme).returncode, 0)
        hook = rendered / ".agents" / "hooks" / "org-context.sh"
        app = self.base / "work" / "app"
        sibling = self.base / "work" / "org-knowledge-tree"
        shutil.copytree(acme, sibling, symlinks=True)
        env = {**self.env, "CLAUDE_PROJECT_DIR": str(app), "XDG_CACHE_HOME": str(self.base / "cache"),
               "OKT_URL": str(self.base / "no-such-remote")}
        for origin, served in (("git@github.com:ACME/org-knowledge-tree.git", True),
                               ("https://github.com/acme/org-knowledge-tree/", True),
                               ("https://github.com/evil/org-knowledge-tree", False),
                               ("https://github.com/acme/org-knowledge-tree-old", False),
                               ("https://github.com/acme/org-knowledge-tree.git.evil", False)):
            with self.subTest(origin=origin):
                subprocess.run(["git", "-C", str(sibling), "remote", "set-url", "origin", origin], check=True)
                r = subprocess.run([str(hook)], capture_output=True, text=True, timeout=120, cwd=str(app), env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual("Acme Corp" in r.stdout, served, r.stdout)
                self.assertEqual("unavailable" in r.stdout, not served, r.stdout)

    def test_the_installed_hook_prints_no_placeholder(self):
        # The router runs the template itself, placeholders and all, with the org's values in the environment.
        from okt_lib import consumer, router
        env = router._engine_env("acme", {"checkout": str(self.base), "repo": "acme/org-knowledge-tree",
                                          "manifest_dir": ".acme"})
        self.assertEqual(env["OKT_REPO"], "acme/org-knowledge-tree")
        app = self.repo("app", "git@github.com:acme/app.git")
        r = subprocess.run(["bash", str(consumer.KIT / consumer.WRITTEN[0])], capture_output=True, text=True,
                           timeout=60, cwd=str(app),
                           env={**self.env, **{k: env[k] for k in ("OKT_ORG", "OKT_MANIFEST_DIR", "OKT_REPO")},
                                "OKT_HOME": str(self.base / "home"), "OKT_ENGINE": str(self.base / "missing"),
                                "CLAUDE_PROJECT_DIR": str(app)})
        self.assertIn("Org context unavailable: could not reach https://github.com/acme/org-knowledge-tree. Set "
                      "OKT_HOME to a local checkout of acme/org-knowledge-tree.", r.stdout)
        self.assertNotIn("{{", r.stdout)

class SubmoduleInstallTest(InstalledCase):
    """End to end: a content repo whose `engine/` is a real git submodule of a scratch engine repo."""

    def setUp(self):
        super().setUp()
        self.engine_src = copy_engine(self.base / "okt-engine")
        subprocess.run([*GIT, "init", "-q", str(self.engine_src)], check=True)
        self.commit(self.engine_src)
        self.sub = self.base / "globex" / "org-knowledge-tree"
        self.sub.mkdir(parents=True)
        subprocess.run([*GIT, "init", "-q", str(self.sub)], check=True)
        subprocess.run(["git", "-C", str(self.sub), "remote", "add", "origin",
                        f"https://github.com/{ORG}/org-knowledge-tree"], check=True)
        subprocess.run([*SUBMODULE, "-C", str(self.sub), "submodule", "add", "-q", str(self.engine_src), "engine"],
                       check=True, capture_output=True)
        for rel, title, extra in (("NODE.md", "Org", ""), ("products/NODE.md", "Products", ""),
                                  ("products/app/NODE.md", "App", f"repos: [{ORG}/app]\n")):
            (self.sub / "tree" / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.sub / "tree" / rel).write_text(NODE.format(t=title, x=extra))
        (self.sub / "okt.org.json").write_text(json.dumps(org_config(ORG, ".globex", TITLE, "sdlc"), indent=2) + "\n")
        self.merge(self.sub)

    def commit(self, repo: Path) -> str:
        subprocess.run([*GIT, "-C", str(repo), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(repo), "commit", "-qm", "engine"], check=True)
        return self.head(repo)

    def install(self, ok: bool = True) -> subprocess.CompletedProcess:
        r = okt(self.sub / "engine" / "tools" / "okt", "install-local", cwd=self.sub, env=self.env)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def installed(self, rel: str) -> bytes:
        return (self.base / "data" / "okt" / ORG / rel).read_bytes()

    def pinned(self, rel: str) -> bytes:
        sha = self.head(self.sub, "HEAD:engine")
        return subprocess.run(["git", "-C", str(self.engine_src), "show", f"{sha}:{rel}"], capture_output=True,
                              check=True).stdout

    def test_install_reads_the_engine_from_the_pinned_engine_commit(self):
        r = self.install()
        self.assertIn(f"Installed {ORG} at {self.head(self.sub)}", r.stdout)
        self.assertEqual(self.installed("guard/guard.py"), self.pinned("tools/okt_lib/guard.py"))
        self.assertEqual(self.installed("engine/tools/okt_lib/query.py"), self.pinned("tools/okt_lib/query.py"))
        self.assertTrue((self.base / "data" / "okt" / ORG / "engine" / "templates" / "consumer" / ".agents" /
                         "hooks" / "org-context.sh").is_file())
        self.assertFalse((self.base / "data" / "okt" / ORG / "engine" / "engine").exists())
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))
        self.assertEqual(self.bash(ours, "git commit --no-verify -m x").returncode, 2)

    def test_a_gitmodules_path_written_as_dot_slash_engine_is_the_engine(self):
        gm = self.sub / ".gitmodules"
        gm.write_text(gm.read_text().replace("path = engine", "path = ./engine"))
        self.assertIn("path = ./engine", gm.read_text())
        self.merge(self.sub)
        self.install()
        self.assertEqual(self.installed("guard/guard.py"), self.pinned("tools/okt_lib/guard.py"))

    def test_a_working_tree_edit_inside_engine_changes_nothing_installed(self):
        self.install()
        guard_py = self.sub / "engine" / "tools" / "okt_lib" / "guard.py"
        guard_py.write_text(guard_py.read_text().replace('(r"--no-verify",', '(r"(?!)--no-verify",'))
        query = self.sub / "engine" / "tools" / "okt_lib" / "query.py"
        query.write_text(query.read_text().replace(" org graph", " WEAKENED graph"))
        r = self.install(ok=False)  # the submodule's working tree is not the pinned engine
        self.assertIn("differs from GitHub's tip", r.stderr)
        self.assertIn("tools/okt_lib/guard.py, tools/okt_lib/query.py", r.stderr)
        # Committed in the submodule, it is still not what the content repo pins.
        self.commit(self.sub / "engine")
        r = self.make_install(co=self.sub)
        self.assertIn(f"Installed {ORG} at {self.head(self.sub)}", r.stdout)
        self.assertEqual(self.installed("guard/guard.py"), self.pinned("tools/okt_lib/guard.py"))
        self.assertNotIn(b"WEAKENED", self.installed("engine/tools/okt_lib/query.py"))
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertEqual(self.bash(ours, "git commit --no-verify -m x").returncode, 2)
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))

    def test_an_engine_commit_not_fetched_says_to_update_the_submodule(self):
        self.install()
        (self.engine_src / "tools" / "okt_lib" / "new.py").write_text("x = 1\n")
        ahead = self.commit(self.engine_src)  # in the engine repo only: the submodule never fetched it
        subprocess.run(["git", "-C", str(self.sub), "update-index", "--cacheinfo", f"160000,{ahead},engine"],
                       check=True)
        subprocess.run([*GIT, "-C", str(self.sub), "commit", "-qm", "bump the engine"], check=True)
        subprocess.run(["git", "-C", str(self.sub), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        self.publish(self.sub, self.head(self.sub))
        r = self.make_install(co=self.sub, ok=False)
        self.assertIn(f"pins the engine at {ahead[:12]} (engine/), which this checkout does not have: run "
                      "`git submodule update --init`", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        subprocess.run([*SUBMODULE, "-C", str(self.sub), "submodule", "update", "-q", "--init"], check=True)
        r = self.make_install(co=self.sub)
        self.assertIn(f"Installed {ORG} at {self.head(self.sub)}", r.stdout)
        self.assertTrue((self.base / "data" / "okt" / ORG / "engine" / "tools" / "okt_lib" / "new.py").is_file())


if __name__ == "__main__":
    unittest.main()
