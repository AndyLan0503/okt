"""The org repo standard: `okt standard init` and `check` on repos the org's bootstrap tool set up, for a fixture
org configured like a real one, and the session-start pointer an agent in an unset repo sees."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_okt import okt  # noqa: F401  (puts tools/ on sys.path)
from okt_lib import standard  # noqa: E402
from orgconf import globex_config, org_config, write_org  # noqa: E402

HERE = Path(__file__).resolve().parent

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]

# What a bootstrap tool leaves, invented. The paths of the title check and the PR gate, and the
# `semantic-pull-request` the title check runs, are what `okt standard` looks for (standard.PR_TITLE, PR_GATE); the
# code scan and the copies of the plugin's skills are what the fixture org's config removes (`standard`); the rest
# stands in for any tool's text. The review and handoff sentences and "Conventional Commits"
# are the text `okt standard` replaces (standard.STALE).
BOOTSTRAP_LIKE = {
    "AGENTS.md": "# demo: guide for coding agents\n\n## Project context\n\n- **What this is:** TODO(team)\n\n"
                 "## Working agreement for agents\n\n1. **Say what you will do.**\n"
                 "2. **Commits.** Conventional Commits (`feat:`, `fix:`).\n\n"
                 "## Agents in this repo\n\n"
                 "- **Reviews.** Run the `review` skill, which uses the independent `reviewer` "
                 "subagent, before opening a PR.\n- **Handing over:** the `handoff` skill writes a summary.\n\n"
                 "## Where things live\n\n- `AGENTS.md`\n",
    "CONTRIBUTING.md": "# Contributing\n\n3. **Commit** using [Conventional Commits](https://x): `feat:`.\n",
    ".claude/CLAUDE.md": "# demo\n\n@../AGENTS.md\n",
    ".claude/settings.json": json.dumps({"permissions": {"allow": ["Bash(make check)"]}}),
    ".agents/skills/review/SKILL.md": "---\nname: review\n---\n",
    ".agents/skills/handoff/SKILL.md": "---\nname: handoff\n---\n",
    ".claude/agents/reviewer.md": "---\nname: reviewer\n---\n",
    ".github/workflows/pr-title.yml": "jobs:\n  c:\n    steps:\n      - uses: example/semantic-pull-request@v1\n",
    ".github/workflows/pr-gate.yml": "name: checks\n",
    ".github/workflows/codeql.yml": "name: scan\n",
    ".gitignore": "node_modules/\n",
    "Makefile": "check: lint test ## Everything a PR must pass\n\nlint:\n\t@true\n",
}

# A bootstrapped repo before `okt standard init` (content repos pin its output byte for byte).
FRESH_INPUT = {
    "AGENTS.md": "# demo\n\nRun the `review` skill, which uses the independent `reviewer` subagent, before a PR;\n"
                 "the `handoff` skill writes the state down.\n\n## Working agreement for agents\n\nold copy\n\n"
                 "## Commands\n\n- make check\n",
    "CONTRIBUTING.md": "1. Branch.\n2. Commit with Conventional Commits.\n",
    "Makefile": "check: test ## all checks\n\ttrue\n",
    ".claude/settings.json": '{"model": "x"}\n',
    ".agents/skills/review/SKILL.md": "x\n",
    ".github/workflows/codeql.yml": "x\n",
}


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "demo"
        self.repo.mkdir()
        subprocess.run([*GIT, "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "git@github.com:globex/demo.git"],
                       check=True)
        self.content = self.base / "content"
        write_org(self.content, globex_config())
        (self.content / "tree").mkdir()
        (self.content / "tree" / "NODE.md").write_text("---\nkind: node\ntitle: Org\nsummary: root\nowners: [\"@o\"]\n"
                                                       "---\nOrg body.\n")
        saved = standard.core.set_root(self.content)
        self.addCleanup(standard.core.set_root, saved)

    def write(self, files: dict):
        for rel, text in files.items():
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def okt(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = okt.main(list(argv))
        return code, out.getvalue()

    def check(self) -> tuple[int, str]:
        return self.okt("standard", "check", "--dir", str(self.repo))

    def standard_output(self) -> Path:
        """What `okt standard init` writes into a bootstrapped repo of the org: a second repo, standardized fresh."""
        fresh = self.base / "fresh"
        if not fresh.exists():
            fresh.mkdir()
            subprocess.run([*GIT, "init", "-q", str(fresh)], check=True)
            subprocess.run(["git", "-C", str(fresh), "remote", "add", "origin", "git@github.com:globex/demo.git"],
                           check=True)
            for rel, text in FRESH_INPUT.items():
                (fresh / rel).parent.mkdir(parents=True, exist_ok=True)
                (fresh / rel).write_text(text)
            code, out = self.okt("standard", "init", "--dir", str(fresh), "--summary", "A demo repo.",
                                 "--owner", "@someone")
            self.assertEqual(code, 0, out)
        return fresh


class StandardTest(RepoCase):
    def test_bootstrap_output_fails_until_init_then_passes_and_init_is_idempotent(self):
        self.write(BOOTSTRAP_LIKE)
        code, out = self.check()
        self.assertEqual(code, 1)
        for failing in ("AGENTS.md points to the org working agreement", "the org's plugins (sdlc@globex, globex@globex) are enabled",
                        "no repo copies of what the sdlc plugin provides", "PR titles are checked for a gitmoji",
                        "no workflow the org standard removes", "`make check` runs the org checks",
                        ".globex/repo.yaml exists", "CONTRIBUTING.md names nothing the org replaced"):
            self.assertIn(f"[FAIL] {failing}", out)
        code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertEqual(code, 0, out)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("[FAIL]", out)
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts}
        code, out = self.okt("standard", "init", "--dir", str(self.repo))
        self.assertIn("nothing to change", out)
        self.assertEqual(before, {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts})

    def test_init_keeps_what_the_repo_wrote_and_rewrites_only_the_org_parts(self):
        self.write(BOOTSTRAP_LIKE)
        self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        agents = (self.repo / "AGENTS.md").read_text()
        self.assertIn("## Project context", agents)
        self.assertIn("## Where things live", agents)
        self.assertIn("Run `/sdlc:review`", agents)
        self.assertNotIn("Conventional Commits", agents)
        self.assertEqual(agents.count("## Working agreement for agents"), 1)
        settings = json.loads((self.repo / ".claude" / "settings.json").read_text())
        self.assertEqual(settings["permissions"], {"allow": ["Bash(make check)"]})
        self.assertTrue(settings["enabledPlugins"]["sdlc@globex"])
        self.assertTrue(settings["enabledPlugins"]["globex@globex"])
        self.assertIn("check: lint test org-check ## Everything", (self.repo / "Makefile").read_text())
        self.assertIn("node_modules/", (self.repo / ".gitignore").read_text())
        manifest = (self.repo / ".globex" / "repo.yaml").read_text()
        self.assertIn('owners: ["@o"]', manifest)

    def test_drift_is_caught(self):
        self.write(BOOTSTRAP_LIKE)
        self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        cases = {
            ".claude/settings.json": json.dumps({"enabledPlugins": {}}),
            ".claude/settings.local.json": json.dumps({"disableAllHooks": True}),
            ".github/workflows/codeql.yml": "name: x\n",
            ".agents/skills/handoff/SKILL.md": "---\nname: handoff\n---\n",
        }
        for rel, text in cases.items():
            with self.subTest(rel=rel):
                p = self.repo / rel
                old = p.read_text() if p.exists() else None
                self.write({rel: text})
                self.assertEqual(self.check()[0], 1)
                if old is not None:
                    p.write_text(old)
                else:
                    p.unlink()
                    while p.parent != self.repo and not any(p.parent.iterdir()):
                        p.parent.rmdir()
                        p = p.parent
                self.assertEqual(self.check()[0], 0)

    def test_a_custom_pr_title_check_is_left_alone_and_reported(self):
        self.write({**BOOTSTRAP_LIKE, ".github/workflows/pr-title.yml": "name: our own title check\n"})
        code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertIn("TODO: .github/workflows/pr-title.yml is custom", out)
        self.assertEqual((self.repo / ".github/workflows/pr-title.yml").read_text(), "name: our own title check\n")
        self.assertIn("[FAIL] PR titles are checked for a gitmoji", self.check()[1])

    def test_a_repo_standardized_before_the_plugin_split_moves_to_the_sdlc_names(self):
        """A repo whose AGENTS.md and .gitignore name `/globex:<skill>` (the SDLC plugin before phase 3) fails the
        check, and init rewrites those lines to `/sdlc:<skill>` and enables both plugins, ending at the fresh output."""
        golden = self.standard_output()
        before = {}
        for p in golden.rglob("*"):
            if p.is_file():
                text = p.read_text().replace("/sdlc:", "/globex:").replace("the `sdlc` plugin", "the `globex` plugin")
                before[p.relative_to(golden).as_posix()] = text.replace('    "sdlc@globex": true,\n', "")
        self.assertIn("/globex:ship", before["AGENTS.md"])
        self.assertNotIn("sdlc@", before[".claude/settings.json"])
        self.write(before)
        code, out = self.check()
        self.assertIn("[FAIL] AGENTS.md names nothing the org replaced: run `okt standard init`, which renames "
                      "/globex:handoff, /globex:review, /globex:ship, /globex:steward, /globex:task-intake to the sdlc "
                      "plugin's names", out)
        self.assertIn("[FAIL] .gitignore names nothing the org replaced: run `okt standard init`, which renames "
                      "/globex:handoff", out)
        self.assertIn("[FAIL] the org's plugins (sdlc@globex, globex@globex) are enabled", out)
        code, out = self.okt("standard", "init", "--dir", str(self.repo))
        self.assertEqual(code, 0, out)
        for rel in ("AGENTS.md", ".gitignore"):
            self.assertEqual((self.repo / rel).read_text(), (golden / rel).read_text(), rel)
        settings = json.loads((self.repo / ".claude" / "settings.json").read_text())
        self.assertEqual(settings, json.loads((golden / ".claude" / "settings.json").read_text()))
        self.assertNotIn("names nothing the org replaced: remove", self.check()[1])
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts}
        self.assertIn("nothing to change", self.okt("standard", "init", "--dir", str(self.repo))[1])
        self.assertEqual(before, {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts})

    def standardized_before_the_split(self):
        """The golden output as a repo standardized before phase 3 has it: every SDLC name is globex's."""
        golden = self.standard_output()
        for p in golden.rglob("*"):
            if p.is_file():
                text = p.read_text().replace("/sdlc:", "/globex:").replace("the `sdlc` plugin", "the `globex` plugin")
                self.write({p.relative_to(golden).as_posix(): text})

    def test_only_the_lines_the_standard_manages_are_renamed_and_the_rest_is_warned_about(self):
        self.standardized_before_the_split()
        agents = (self.repo / "AGENTS.md").read_text()
        baseline = next(line for line in agents.splitlines() if line.startswith("The org SDLC baseline is the `"))
        history = "In 2026 we shipped with `/globex:ship`, before the plugin split."
        lookalike = "Our own `/globex:ship-it` skill tags a release."
        url = "Notes: https://example.com/wiki/globex:ship and <https://example.com/globex:review>."
        path = "Old notes are in wiki/globex:review."
        in_section = "Reviews run as `globex:interrogator`; see https://example.com/globex:steward."
        agents = agents.replace("## Commands\n", f"## Commands\n\n{history}\n{lookalike}\n{url}\n{path}\n")
        agents = agents.replace("\nlong session. Specs go in `docs/specs/`",
                                f"\n{in_section}\nlong session. Specs go in `docs/specs/`")
        # A copy of the managed text after a level-1 heading is the repo's own: the section ends at any # or ##.
        agents += f"\n# Appendix\n\n{baseline}\n"
        self.write({"AGENTS.md": agents})
        code, out = self.check()
        self.assertIn("[FAIL] AGENTS.md names nothing the org replaced: run `okt standard init`, which renames "
                      "/globex:handoff, /globex:review, /globex:ship, /globex:steward, /globex:task-intake to the sdlc "
                      "plugin's names\n", out)
        self.okt("standard", "init", "--dir", str(self.repo))
        after = (self.repo / "AGENTS.md").read_text()
        for line in (history, lookalike, url, path, in_section):
            self.assertIn(line, after)
        self.assertTrue(after.endswith(f"# Appendix\n\n{baseline}\n"))
        self.assertIn("`/sdlc:ship` for a feature", after)
        code, out = self.check()
        self.assertNotIn("[FAIL] AGENTS.md names nothing", out)
        warned = [line for line in out.splitlines() if line.startswith("[warn]")]
        lines = after.splitlines()
        self.assertEqual(warned, [
            f"[warn] AGENTS.md:{lines.index(line) + 1} names an old SDLC command, left as the repo wrote it "
            f"(now {now}): {line}" for line, now in sorted((
                (history, "/sdlc:ship"), (path, "sdlc:review"), (in_section, "sdlc:interrogator"),
                (baseline, "/sdlc:ship, /sdlc:task-intake")), key=lambda x: lines.index(x[0]))])
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts}
        self.assertIn("nothing to change", self.okt("standard", "init", "--dir", str(self.repo))[1])
        self.assertEqual(before, {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts})

    def test_the_own_files_scan_stays_in_its_folders_and_reads_only_regular_files(self):
        """A skills folder linked to the repo root would walk .git and dependencies, and a FIFO would block the
        read: neither is scanned."""
        self.standardized_before_the_split()
        (self.repo / ".claude").mkdir(exist_ok=True)
        (self.repo / ".claude" / "skills").symlink_to("..")
        (self.repo / "node_modules" / "x").mkdir(parents=True)
        (self.repo / "node_modules" / "x" / "a.md").write_text("Use `/globex:ship`.\n")
        (self.repo / ".claude" / "commands").mkdir()
        os.mkfifo(self.repo / ".claude" / "commands" / "p.md")
        files = [rel for rel, _ in standard.own_files(self.repo)]
        self.assertFalse([f for f in files if f.startswith((".git/", "node_modules/"))], files)
        r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "from okt_lib import standard; from pathlib import Path; "
                            "print(len(standard.warnings(Path(sys.argv[2]))))", str(Path(standard.__file__).parents[1]),
                            str(self.repo)], capture_output=True, text=True, timeout=20,
                           env={**os.environ, "OKT_ROOT": str(self.content)})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_edited_section_is_named_as_the_fix_when_init_cannot_rename_it(self):
        """init renames only the exact lines it wrote. A repo that reworded its "How changes ship" section is told
        to edit it, since rerunning init would change nothing there."""
        self.standardized_before_the_split()
        agents = (self.repo / "AGENTS.md").read_text()
        line = next(l for l in agents.splitlines() if "`/globex:ship` for a feature" in l)
        agents = agents.replace(line, line.replace("`/globex:ship` for a feature", "`/globex:ship` for any feature"))
        self.write({"AGENTS.md": agents})
        self.okt("standard", "init", "--dir", str(self.repo))
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('[FAIL] AGENTS.md says how changes ship (/sdlc:ship): edit the "How changes ship" section of '
                      "AGENTS.md to name /sdlc:ship; `okt standard init` rewrites only the lines it wrote there\n", out)

    def test_only_agents_md_has_a_managed_section(self):
        self.standardized_before_the_split()
        baseline = next(line for line in (self.repo / "AGENTS.md").read_text().splitlines()
                        if line.startswith("The org SDLC baseline is the `"))
        contributing = (self.repo / "CONTRIBUTING.md").read_text() + f"\n## How changes ship\n\n{baseline}\n"
        self.write({"CONTRIBUTING.md": contributing})
        code, out = self.check()
        self.assertNotIn("[FAIL] CONTRIBUTING.md names nothing", out)
        self.okt("standard", "init", "--dir", str(self.repo))
        self.assertTrue((self.repo / "CONTRIBUTING.md").read_text().endswith(f"\n{baseline}\n"))
        self.assertIn("[warn] CONTRIBUTING.md:", self.check()[1])

    def test_the_repos_own_skills_roles_and_commands_are_warned_about(self):
        """A repo's own skill that sends agents to `/globex:ship` is reported, through the `.claude/skills` link
        once, and a link out of the repo is never read."""
        golden = self.standard_output()
        self.write({p.relative_to(golden).as_posix(): p.read_text() for p in golden.rglob("*") if p.is_file()})
        outside = self.base / "outside.md"
        outside.write_text("Use `/globex:steward`.\n")
        self.write({".agents/skills/deploy/SKILL.md": "---\nname: deploy\n---\nBuild it, then run it through "
                                                      "`/globex:ship`.\n",
                    ".claude/commands/go.md": "Dispatch globex:implementer.\n",
                    ".claude/agents/fine.md": "Uses /sdlc:review only.\n"})
        (self.repo / ".claude" / "skills").symlink_to("../.agents/skills")
        (self.repo / ".claude" / "agents" / "linked.md").symlink_to(outside)
        (self.repo / ".claude" / "agents" / "elsewhere").symlink_to(self.base)
        code, out = self.check()
        self.assertEqual([line for line in out.splitlines() if line.startswith("[warn]")], [
            "[warn] .agents/skills/deploy/SKILL.md:4 names an old SDLC command, left as the repo wrote it "
            "(now /sdlc:ship): Build it, then run it through `/globex:ship`.",
            "[warn] .claude/commands/go.md:1 names an old SDLC command, left as the repo wrote it "
            "(now sdlc:implementer): Dispatch globex:implementer."])
        self.assertNotIn("names nothing the org replaced: run", out, "warnings only")
        self.assertEqual([rel for rel, _p in standard.own_files(self.repo)],
                         [".agents/skills/deploy/SKILL.md", ".claude/agents/fine.md", ".claude/commands/go.md"])

    def test_contributing_converges_too(self):
        self.write({**BOOTSTRAP_LIKE, "CONTRIBUTING.md": "# Contributing\n\n- Run the `review` skill, which uses the "
                    "independent `reviewer` subagent, before a PR.\n- `/globex:handoff` writes the state down.\n"
                    "- Commit with Conventional Commits.\n- We used to run `/globex:ship` by hand.\n"})
        code, out = self.check()
        self.assertIn("[FAIL] CONTRIBUTING.md names nothing the org replaced: remove or reword: `review` skill, "
                      "`reviewer` subagent, Conventional Commits; run `okt standard init`, which renames "
                      "/globex:handoff", out)
        self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        contributing = (self.repo / "CONTRIBUTING.md").read_text()
        self.assertIn("- Run `/sdlc:review`, which dispatches independent reviewers in fresh contexts, before a PR.",
                      contributing)
        self.assertIn("- `/sdlc:handoff` writes the state down.", contributing)
        self.assertIn("- We used to run `/globex:ship` by hand.", contributing)
        self.assertIn("[warn] CONTRIBUTING.md:6 names an old SDLC command", out)
        self.assertIn("nothing to change", self.okt("standard", "init", "--dir", str(self.repo))[1])

    def test_a_retired_plugin_is_turned_off(self):
        """Phase 4 of docs/MULTI-ORG.md: sdlc comes from the engine's marketplace, and the old id goes."""
        from okt_lib import org as org_mod
        config = globex_config()
        config["marketplaces"]["okt"] = "AndyLan0503/okt"
        config.update(sdlc_plugin="sdlc@okt", plugins=["sdlc@okt", "globex@globex"], retired_plugins=["sdlc@globex"])
        phase4 = org_mod.parse(config)
        self.standardized_before_the_split()
        self.okt("standard", "init", "--dir", str(self.repo))
        self.assertTrue(json.loads((self.repo / ".claude/settings.json").read_text())["enabledPlugins"]["sdlc@globex"])
        with mock.patch.object(standard.core, "org", return_value=phase4):
            out = self.check()[1]
            self.assertIn("[FAIL] the org's plugins (sdlc@okt, globex@globex) are enabled in .claude/settings.json, "
                          "and none it retired (sdlc@globex): run `okt standard init`", out)
            out = self.okt("standard", "init", "--dir", str(self.repo))[1]
            self.assertIn("and removed sdlc@globex", out)
            settings = json.loads((self.repo / ".claude/settings.json").read_text())
            self.assertEqual(settings["enabledPlugins"], {"globex@globex": True, "sdlc@okt": True})
            self.assertIn("okt", settings["extraKnownMarketplaces"])
            self.assertNotIn("[FAIL] the org's plugins", self.check()[1])
            self.assertIn("nothing to change", self.okt("standard", "init", "--dir", str(self.repo))[1])

    def test_a_gitmoji_check_inside_the_pr_gate_counts_and_no_second_workflow_is_written(self):
        # A repo may run the title check as a step of its PR gate, to bill one job instead of two.
        gate = f"# {standard.pr_title_mark()} (https://gitmoji.dev)\nname: PR gate\n"
        files = {k: v for k, v in BOOTSTRAP_LIKE.items() if k != ".github/workflows/pr-title.yml"}
        self.write({**files, ".github/workflows/pr-gate.yml": gate})
        self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertFalse((self.repo / ".github/workflows/pr-title.yml").exists())
        self.assertIn("[ok  ] PR titles are checked for a gitmoji", self.check()[1])

    def test_an_empty_repo_is_told_to_bootstrap_first(self):
        code, out = self.okt("standard", "init", "--dir", str(self.repo))
        self.assertIn("TODO: AGENTS.md is missing: run `okt standard bootstrap` first", out)
        self.assertIn("[FAIL] AGENTS.md exists: run `okt standard bootstrap` (`okt get new-repo`)",
                      self.check()[1])


# The org-check block the first engine wrote, as a repo standardized then holds it (for the fixture org).
FIRST_ORG_CHECK = """
# The globex org standard and this repo's .globex/ manifest (okt comes from a globex/org-knowledge-tree
# checkout; `make install-local` there sets OKT_HOME). Skipped, with a notice, where okt isn't installed.
OKT ?= $(OKT_HOME)/tools/okt
org-check: ## The globex org standard and the .globex/ manifest
\t@if [ -n "$(OKT_HOME)" ] && [ -x "$(OKT)" ]; then "$(OKT)" standard check && "$(OKT)" manifest check; \\
\telse echo "org-check: skipped (okt not installed; run make install-local in org-knowledge-tree)"; fi
"""


class OrgCheckTest(RepoCase):
    """`make org-check` in a standardized repo, against a content checkout that holds the engine at engine/ (a
    submodule) and one that is the engine's own folder, run by make with OKT_HOME as the session hook exports it."""

    def setUp(self):
        super().setUp()
        self.write(BOOTSTRAP_LIKE)
        code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertEqual(code, 0, out)
        (self.content / "engine").symlink_to(HERE.parent)  # the content root of a submodule layout

    def make(self, okt_home: str | None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OKT_", "MAKE"))}
        if okt_home is not None:
            env["OKT_HOME"] = okt_home
        return subprocess.run(["make", "org-check"], cwd=self.repo, capture_output=True, text=True, env=env,
                              timeout=120)

    def test_with_the_engine_at_engine_it_runs_the_checks(self):
        r = self.make(str(self.content))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("okt standard check: ", r.stdout)
        self.assertNotIn("skipped", r.stdout)
        # And they are the checks: a repo that drifts fails them.
        (self.repo / ".claude" / "settings.json").write_text("{}\n")
        r = self.make(str(self.content))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[FAIL] the org's plugins", r.stdout)

    def test_a_checkout_that_holds_the_engine_at_its_root_still_works(self):
        flat = self.base / "flat"
        shutil.copytree(self.content, flat, symlinks=True)
        (flat / "engine").unlink()
        (flat / "tools").symlink_to(HERE.parent / "tools")
        r = self.make(str(flat))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("okt standard check: ", r.stdout)

    def test_an_okt_home_with_no_okt_fails_and_an_unset_one_skips(self):
        empty = self.base / "no-engine"
        empty.mkdir()
        r = self.make(str(empty))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"org-check: no okt in OKT_HOME ({empty})", r.stderr)
        r = self.make(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("org-check: skipped (okt not installed", r.stdout)

    def test_init_replaces_the_first_engines_block_and_check_fails_until_it_does(self):
        mk = self.repo / "Makefile"
        mk.write_text(mk.read_text().replace(standard.make_target(), FIRST_ORG_CHECK))
        self.assertIn("OKT ?= $(OKT_HOME)/tools/okt", mk.read_text())
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("[FAIL] the org-check block is the current one", out)
        code, out = self.okt("standard", "init", "--dir", str(self.repo))
        self.assertIn("+ updated the org-check block in the Makefile", out)
        text = mk.read_text()
        self.assertTrue(text.startswith("check: lint test org-check ## Everything"), text)
        self.assertTrue(text.endswith(standard.make_target()), text)
        self.assertNotIn("OKT ?=", text)
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.make(str(self.content)).returncode, 0)

    def test_a_block_the_repo_edited_is_left_as_it_is(self):
        mk = self.repo / "Makefile"
        edited = FIRST_ORG_CHECK.replace("Skipped, with a notice", "Skipped here")
        mk.write_text(mk.read_text().replace(standard.make_target(), edited))
        self.okt("standard", "init", "--dir", str(self.repo))
        self.assertIn(edited, mk.read_text())
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn(EDITED_BLOCK_FAIL, out)


# What `check` says about an org-check block the repo edited, which `init` leaves alone.
EDITED_BLOCK_FAIL = ("[FAIL] the org-check block is the current one (it finds okt at engine/tools/okt): it was edited "
                     "by hand, so `okt standard init` leaves it: update it by hand, or delete it and run "
                     "`okt standard init`, which writes the current one")


class MovedOrgTest(RepoCase):
    """A repo that moves from one org to another (acme to globex) keeps what acme's `okt standard` wrote: the
    org-check block of an earlier engine, the gitmoji title check's mark, and the lines of AGENTS.md, CONTRIBUTING.md
    and .gitignore that name acme and its SDLC plugin. `check` under globex fails on them and `init` under globex
    rewrites them."""

    def setUp(self):
        super().setUp()
        self.acme = self.base / "acme"
        write_org(self.acme, org_config())  # org acme, whose SDLC plugin is `acme`
        self.write(BOOTSTRAP_LIKE)
        with self.serving(self.acme):
            code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.",
                                 "--owner", "@o")
            self.assertEqual(code, 0, out)
            self.assertEqual(self.check()[0], 0)
            self.acme_block, = standard.previous_make_targets()
            mk = self.repo / "Makefile"
            # As a repo acme standardized with the first engine holds it.
            mk.write_text(mk.read_text().replace(standard.make_target(), self.acme_block))

    @contextlib.contextmanager
    def serving(self, content: Path):
        saved = standard.core.set_root(content)
        try:
            yield
        finally:
            standard.core.set_root(saved)

    def files(self) -> dict:
        return {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git" not in p.parts}

    def test_check_fails_until_init_under_the_new_org_rewrites_what_the_old_one_wrote(self):
        mk, pr_title = self.repo / "Makefile", self.repo / ".github/workflows/pr-title.yml"
        self.assertIn("OKT ?= $(OKT_HOME)/tools/okt", mk.read_text())
        self.assertIn("acme org standard", pr_title.read_text())
        self.assertIn("The acme org working agreement applies", (self.repo / "AGENTS.md").read_text())
        code, out = self.check()
        self.assertEqual(code, 1, out)
        for failing in ("the org-check block is the current one (it finds okt at engine/tools/okt): run "
                        "`okt standard init`, which replaces it with the current one",
                        "PR titles are checked for a gitmoji: run `okt standard init`",
                        "AGENTS.md points to the org working agreement: run `okt standard init`",
                        "AGENTS.md says how changes ship (/sdlc:ship): run `okt standard init`",
                        "AGENTS.md names nothing the org replaced: run `okt standard init`, which renames "
                        "/acme:handoff, /acme:review, /acme:ship, /acme:steward, /acme:task-intake to the sdlc "
                        "plugin's names",
                        ".gitignore names nothing the org replaced: run `okt standard init`, which renames "
                        "/acme:handoff to the sdlc plugin's names"):
            self.assertIn(f"[FAIL] {failing}", out)
        code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertEqual(code, 0, out)
        self.assertIn("+ updated the org-check block in the Makefile", out)
        text = mk.read_text()
        self.assertTrue(text.startswith("check: lint test org-check ## Everything"), text)
        self.assertTrue(text.endswith(standard.make_target()), text)
        self.assertEqual(text.count("\norg-check:"), 1, text)
        self.assertEqual(pr_title.read_text(), standard.pr_title_workflow())
        for doc in ("Makefile", "AGENTS.md", "CONTRIBUTING.md", ".gitignore", ".github/workflows/pr-title.yml"):
            self.assertNotIn("acme", (self.repo / doc).read_text(), doc)
        agents = (self.repo / "AGENTS.md").read_text()
        self.assertIn("The globex org working agreement applies (`okt get working-agreement`", agents)
        self.assertIn(standard.agreement(), agents)
        self.assertIn("Run `/sdlc:review`, which dispatches independent reviewers", agents)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("[FAIL]", out)
        before = self.files()
        self.assertIn("nothing to change", self.okt("standard", "init", "--dir", str(self.repo))[1])
        self.assertEqual(before, self.files())

    def test_an_old_orgs_block_the_repo_edited_is_left_alone_and_check_asks_for_a_manual_update(self):
        mk = self.repo / "Makefile"
        edited = self.acme_block.replace("Skipped, with a notice", "Skipped here")
        mk.write_text(mk.read_text().replace(self.acme_block, edited))
        code, out = self.okt("standard", "init", "--dir", str(self.repo), "--summary", "A demo app.", "--owner", "@o")
        self.assertEqual(code, 0, out)
        self.assertNotIn("org-check block", out)
        self.assertIn(edited, mk.read_text())
        self.assertNotIn(standard.make_target(), mk.read_text())
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn(EDITED_BLOCK_FAIL, out)
        self.assertEqual(out.count("[FAIL]"), 1, out)


class SessionStartTest(RepoCase):
    def start(self) -> str:
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            return self.okt("context", "--repo", "auto")[1]
        finally:
            os.chdir(cwd)

    def test_an_unset_repo_is_pointed_at_the_runbook_and_a_set_up_one_is_not(self):
        self.assertIn("This repo has no agent setup yet", self.start())
        self.assertIn("`okt get new-repo`", self.start())
        self.write({"AGENTS.md": "# demo\n"})
        self.assertNotIn("no agent setup", self.start())


class BootstrapTest(RepoCase):
    def bootstrap(self, **env) -> tuple[int, str]:
        with mock.patch.dict(os.environ, env), mock.patch.object(standard, "bootstrap_places", lambda: (str(self.base / "none"),)):
            return self.okt("standard", "bootstrap", "--dir", str(self.repo), "--stack", "node", "--summary",
                            "A demo app.", "--owner", "@o")

    def test_without_a_local_checkout_it_asks_the_human_and_writes_nothing(self):
        code, out = self.bootstrap(OKT_BOOTSTRAP_HOME=str(self.base / "missing"))
        self.assertEqual(code, 1)
        self.assertIn("Ask the human to clone it once", out)
        self.assertEqual([p.name for p in self.repo.iterdir()], [".git"])

    def test_a_checkout_without_the_pin_asks_the_human_to_fetch(self):
        stale = self.base / "tool-stale"
        stale.mkdir()
        subprocess.run([*GIT, "init", "-q", str(stale)], check=True)
        (stale / "bin").mkdir()
        (stale / "bin" / "new-repo").write_text("#!/bin/sh\nexit 9\n")
        code, out = self.bootstrap(OKT_BOOTSTRAP_HOME=str(stale))
        self.assertEqual(code, 1)
        self.assertIn(f"git -C {stale} fetch origin", out)
        self.assertEqual([p.name for p in self.repo.iterdir()], [".git"])

    def tool(self, script: str) -> Path:
        """A local checkout of the org's bootstrap tool, committed, with the config pinned to it."""
        tool = self.base / "tool"
        (tool / "bin").mkdir(parents=True)
        (tool / "bin" / "new-repo").write_text(script)
        (tool / "bin" / "new-repo").chmod(0o755)
        subprocess.run([*GIT, "init", "-q", str(tool)], check=True)
        subprocess.run([*GIT, "-C", str(tool), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(tool), "commit", "-qm", "x"], check=True)
        pin = subprocess.run(["git", "-C", str(tool), "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=True).stdout.strip()
        content = self.base / "content-pinned"
        config = globex_config()
        config["bootstrap"]["commit"] = pin
        write_org(content, config)
        (content / "tree").mkdir()
        standard.core.set_root(content)
        return tool

    def test_the_tools_command_line_is_the_configs(self):
        tool = self.tool('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > args.txt\n')
        with mock.patch.dict(os.environ, {"OKT_BOOTSTRAP_HOME": str(tool)}):
            code, out = self.okt("standard", "bootstrap", "--dir", str(self.repo), "--stack", "python", "--summary",
                                 "A demo app.", "--owner", "@o", "--owner", "@p", "--with", "llm")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.repo / "args.txt").read_text().splitlines(),
                         ["--stack", "python", "--owners", "@o @p", "--add", "base,lint,tests,ci,llm"])
        self.assertIn("+ bootstrap ", out)

    def test_a_stack_or_extra_the_config_doesnt_list_is_refused_before_anything_runs(self):
        tool = self.tool("#!/bin/sh\ntouch ran\n")
        with mock.patch.dict(os.environ, {"OKT_BOOTSTRAP_HOME": str(tool)}):
            for argv, problem in ((["--stack", "cobol"], "--stack must be one of node, python"),
                                  ([], "--stack must be one of node, python"),
                                  (["--stack", "node", "--with", "ml"], "--with ml: the extras are llm")):
                with self.subTest(argv=argv):
                    code, out = self.okt("standard", "bootstrap", "--dir", str(self.repo), "--summary", "A demo.",
                                         "--owner", "@o", *argv)
                    self.assertEqual(code, 1)
                    self.assertIn(problem, out)
                    self.assertFalse((self.repo / "ran").exists())

    def test_a_bootstrapped_repo_is_left_alone(self):
        self.write({"AGENTS.md": "# demo\n"})
        code, out = self.bootstrap()
        self.assertEqual(code, 1)
        self.assertIn("already exists", out)


STARTERS = Path(__file__).resolve().parent.parent / "templates" / "content" / "tree"


class StarterTreeTest(unittest.TestCase):
    """The starter tree a new org copies (templates/content/tree/) backs what `okt standard` writes and reaches the
    standard with no bootstrap tool."""

    def test_the_starter_working_agreement_states_every_rule_agents_md_names_in_short(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        content = Path(tmp.name)
        write_org(content, globex_config())
        saved = standard.core.set_root(content)
        self.addCleanup(standard.core.set_root, saved)
        short = " ".join(standard.agreement().split("In short:", 1)[1].split("This section adds", 1)[0].split())
        rules = [r.strip().removeprefix("and ").rstrip(".") for r in short.split(";")]
        self.assertEqual(len(rules), 9, rules)
        starter = " ".join((STARTERS / "working-agreement.md").read_text().split()).lower()
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule.lower(), starter)
        # /sdlc:ship commits "in the org's commit convention (working agreement)".
        self.assertIn("the org's commit convention", starter)
        self.assertIn("commit convention", (HERE.parent / "plugins" / "sdlc" / "skills" / "ship" / "SKILL.md").read_text())

    def test_with_no_bootstrap_tool_the_runbooks_steps_reach_the_standard(self):
        """The starter runbook's hand setup, then `okt standard init`, in a fresh repo of an org whose config names no
        bootstrap tool: `okt standard check` passes, and so does `make check`, which runs it as org-check."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        content = base / "content"
        config = globex_config()
        del config["bootstrap"]
        write_org(content, config)
        shutil.copytree(STARTERS, content / "tree")
        runbook = (STARTERS / "new-repo.md").read_text()
        repo = base / "demo"
        repo.mkdir()
        subprocess.run([*GIT, "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:globex/demo.git"],
                       check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OKT_", "MAKE"))}
        env["OKT_ROOT"] = str(content)
        cli = [sys.executable, "-I", str(HERE.parent / "tools" / "okt")]

        def okt(*argv) -> subprocess.CompletedProcess:
            return subprocess.run([*cli, *argv], cwd=repo, capture_output=True, text=True, env=env, timeout=120)

        # What `okt standard check` says is missing, with no tool to bootstrap with, names the files to add.
        out = okt("standard", "check").stdout
        self.assertIn("[FAIL] a PR gate workflow: add .github/workflows/pr-gate.yml, a workflow that runs `make check` "
                      "on every pull request (`okt get new-repo`)", out)
        self.assertIn("[FAIL] `make check` exists: add a Makefile with a `check` target", out)
        self.assertNotIn("bootstrap with", out)
        self.assertIn("names no `bootstrap` tool", okt("standard", "bootstrap", "--summary", "x", "--owner", "@o").stderr)
        # Step 3, by hand: the files the runbook names.
        hand = {"AGENTS.md": "# demo\n\nA demo service. `make check` runs its tests.\n",
                "CLAUDE.md": "@AGENTS.md\n",
                "Makefile": "check: test ## all checks\n\ntest:\n\t@true\n",
                ".github/workflows/pr-gate.yml": "name: PR gate\non: pull_request\njobs:\n  check:\n"
                                                 "    runs-on: ubuntu-latest\n    steps:\n      - run: make check\n"}
        for rel, text in hand.items():
            self.assertIn(f"`{rel}`", runbook)
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        self.assertIn("`@AGENTS.md`", runbook)
        self.assertIn("with a `check` target", runbook)
        # Step 4.
        self.assertIn('okt standard init --summary "<one line>" --owner <@handle>', runbook)
        r = okt("standard", "init", "--summary", "A demo service.", "--owner", "@someone")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("TODO:", r.stdout)
        # Step 6.
        r = okt("standard", "check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = subprocess.run(["make", "check"], cwd=repo, capture_output=True, text=True, timeout=120,
                           env={**env, "OKT_HOME": str(HERE.parent)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("okt standard check: ", r.stdout)


if __name__ == "__main__":
    unittest.main()
