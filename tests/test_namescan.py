"""`okt namescan`: an engine that serves any org names none of one org's names (docs/MULTI-ORG.md, "The name scan").

Run against a copy of the engine in a temporary folder, so no content repo's config or tree adds names: only the list.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from okt_lib import namescan  # noqa: E402
from orgconf import engine_file  # noqa: E402

LIST = "# private\nglobex\nglobex-corp\ngx11k\n~widgets\nallow Globex/okt\nre:\\bgx-[a-z0-9-]+-(prod|tfstate)\n"


def found(text: str) -> list[str]:
    path = Path(tempfile.mkdtemp()) / "names"
    try:
        path.write_text(LIST)
        return namescan.hits(text, namescan.load_list(path))
    finally:
        shutil.rmtree(path.parent)


class MatchTest(unittest.TestCase):
    """What counts as a name: the name alone, or joined to more of an identifier."""

    def test_a_name_joined_by_underscore_dash_digit_or_case_change_counts(self):
        for text in ("GLOBEX_HOME", "globex_ai", "GlobexClient", "myGlobex", "globex-infra", "acme-globex",
                     "gx11k_modules", "gx11k-v2", "globex2", "2globex", "load_globex()", "x = 'GLOBEX'"):
            with self.subTest(text=text):
                self.assertIn("globex" if "lobex" in text.lower() else "gx11k", found(text))

    def test_an_acronym_beside_a_capitalized_word_is_a_boundary(self):
        for text in ("XMLGlobexClient", "GCPGlobex", "GLOBEXWeb", "HTTPGlobexAPI"):
            with self.subTest(text=text):
                self.assertEqual(found(text), ["globex"])

    def test_a_longer_word_is_no_name(self):
        for text in ("globexian is a word", "the Globexes", "unglobex", "GLOBEXHOME", "xgx11kz"):
            with self.subTest(text=text):
                self.assertEqual(found(text), [])

    def test_a_plain_word_counts_only_where_it_reads_as_a_repo(self):
        self.assertEqual(found("we ship widgets, widgets_count, widgets-v2, myWidgets"), [])
        for text in ("@widgets", "acme/widgets", "the `widgets` repo"):
            with self.subTest(text=text):
                self.assertEqual(found(text), ["widgets"])

    def test_an_allowed_phrase_hides_only_itself(self):
        self.assertEqual(found("see Globex/okt, github.com/globex/okt.git, x_Globex/okt and 'a\\nGlobex/okt'."), [])
        for text in ("Globex/okt-private", "Globex/oktane", "Globex/okt_x", "Globex/okt.private", "acmeGlobex/okt",
                     "Globex/okt2"):
            with self.subTest(text=text):
                self.assertIn("globex", found(text))

    def test_a_name_allowed_whole_is_no_name(self):
        names = namescan.Names(plain={"globex", "kb-tree"}, allow=["kb-tree"])
        self.assertEqual(namescan.hits("acme/kb-tree-old, kb_tree, Globex/kb-tree", names), ["globex"])

    def test_a_pattern_entry(self):
        hit = ["re:\\bgx-[a-z0-9-]+-(prod|tfstate)"]
        self.assertEqual(found("project gx-web-prod"), hit)
        self.assertEqual(found("bucket GX-x-tfstate"), hit)
        self.assertEqual(found("acme-web-prod, gx-prod"), [])


class ScanTest(unittest.TestCase):
    """End to end through the CLI, on an engine with no content repo above it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("OKT_")}
        (self.base / "names").write_text(LIST)
        shutil.copytree(HERE.parent / "tools", self.base / "okt" / "tools",
                        ignore=shutil.ignore_patterns("__pycache__"))

    def scan(self, *argv) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(self.base / "okt" / "tools" / "okt"), "namescan", "--names",
                               str(self.base / "names"), *argv], capture_output=True, text=True, cwd=self.base,
                              env=self.env, timeout=120)

    def test_it_finds_each_class_and_skips_what_is_allowed(self):
        src = self.base / "src"
        (src / "deep").mkdir(parents=True)
        (src / "a.py").write_text("x = 'GLOBEX'\n# see https://github.com/Globex/okt\n")
        (src / "deep" / "b.md").write_text("we ship widgets\nthe `widgets` repo\nglobexian is a word\n")
        (src / "c.txt").write_text("nothing here, globexcorporate neither\n")
        r = self.scan(str(src))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.splitlines(), [f"{src}/a.py:1: globex", f"{src}/deep/b.md:2: widgets"])
        self.assertIn("okt namescan: 3 files examined, 4 paths, 5 names (no content repo (only the list)), 2 hits",
                      r.stderr)

    def test_paths_and_link_targets_are_scanned_and_links_never_followed(self):
        src = self.base / "src"
        (src / "globex_assets").mkdir(parents=True)
        (src / "globex_assets" / "x.txt").write_text("clean\n")
        (src / "gx11k-notes.md").write_text("clean\n")
        outside = self.base / "outside.txt"
        outside.write_text("globex inside the target\n")
        (src / "link").symlink_to("../GlobexDocs/outside.txt")
        (src / "link2").symlink_to(outside)
        r = self.scan(str(src))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(sorted(r.stdout.splitlines()), sorted([
            f"{src}/globex_assets: globex (path)", f"{src}/globex_assets/x.txt: globex (path)",
            f"{src}/gx11k-notes.md: gx11k (path)", f"{src}/link: globex (link target)"]))

    def test_utf16_with_a_bom_is_decoded(self):
        (self.base / "src").mkdir()
        for enc in ("utf-16", "utf-16-be", "utf-8-sig"):
            data = "clean\nGlobexClient here\n".encode(enc)
            if enc == "utf-16-be":
                data = b"\xfe\xff" + data
            (self.base / "src" / f"{enc}.txt").write_bytes(data)
        r = self.scan(str(self.base / "src"))
        self.assertEqual(sorted(r.stdout.splitlines()),
                         [f"{self.base}/src/{enc}.txt:2: globex" for enc in ("utf-16-be", "utf-16", "utf-8-sig")])

    def test_redact_reports_file_and_line_but_no_name(self):
        (self.base / "src").mkdir()
        (self.base / "src" / "a.md").write_text("ok\nglobex\n")
        (self.base / "src" / "globex.md").write_text("ok\n")
        r = self.scan("--redact", str(self.base / "src"))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(sorted(r.stdout.splitlines()), [f"{self.base}/src/[redacted].md: [redacted] (path)",
                                                         f"{self.base}/src/a.md:2: [redacted]"])
        self.assertNotIn("globex", r.stdout + r.stderr)

    def test_a_clean_tree_passes_and_nothing_examined_fails(self):
        (self.base / "clean").mkdir()
        (self.base / "clean" / "x.md").write_text("acme only\n")
        r = self.scan(str(self.base / "clean"))
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIn("1 files examined", r.stderr)
        (self.base / "empty").mkdir()
        r = self.scan(str(self.base / "empty"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no files examined", r.stderr)

    def test_export_list_prints_the_entries_without_comments(self):
        (self.base / "names").write_text("# private: these comments never reach the secret\nglobex  # the org\n\n"
                                         "re:\\bgx-[a-z]+#x\nallow Globex/okt\n")
        r = self.scan("--export-list")
        self.assertEqual((r.returncode, r.stdout), (0, "globex\nre:\\bgx-[a-z]+#x\nallow Globex/okt\n"))
        self.assertNotIn("comment", r.stdout)

    def test_nothing_is_skipped_by_its_folder_name_outside_git(self):
        for rel in ("node_modules/x.md", "__pycache__/x.txt", "build/x.md"):
            (self.base / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.base / "src" / rel).write_text("globex\n")
        r = self.scan(str(self.base / "src"))
        self.assertEqual(sorted(r.stdout.splitlines()), sorted(
            f"{self.base}/src/{rel}:1: globex" for rel in ("node_modules/x.md", "__pycache__/x.txt", "build/x.md")))

    def test_in_a_git_work_tree_a_committed_file_counts_wherever_it_is_and_an_ignored_one_never(self):
        repo = self.base / "repo"
        (repo / "node_modules").mkdir(parents=True)
        (repo / "node_modules" / "x.md").write_text("made by globex\n")
        (repo / ".gitignore").write_text("node_modules/\n__pycache__/\n")
        subprocess.run([*GIT, "init", "-q", str(repo)], check=True)
        subprocess.run([*GIT, "-C", str(repo), "add", "-f", "node_modules/x.md", ".gitignore"], check=True)
        subprocess.run([*GIT, "-C", str(repo), "commit", "-qm", "x"], check=True)
        (repo / "__pycache__").mkdir()
        (repo / "__pycache__" / "x.pyc").write_text("globex\n")  # ignored and never committed: never published
        (repo / "new.md").write_text("GlobexClient\n")  # untracked, not ignored: the next commit may add it
        r = self.scan(str(repo))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(sorted(r.stdout.splitlines()), [f"{repo}/new.md:1: globex",
                                                         f"{repo}/node_modules/x.md:1: globex"])
        self.assertIn("3 files examined, 4 paths", r.stderr)  # .gitignore, new.md, node_modules/x.md and its folder

    def test_a_missing_path_is_an_error(self):
        (self.base / "clean").mkdir()
        (self.base / "clean" / "x.md").write_text("acme only\n")
        r = self.scan(str(self.base / "clean"), str(self.base / "missing"))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"okt namescan: {self.base}/missing does not exist", r.stderr)


GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false"]


class DerivedNamesTest(unittest.TestCase):
    """The names a content repo's config adds, through the CLI with OKT_ROOT naming the content repo."""

    def test_the_marketplace_the_sdlc_plugin_comes_from_is_the_engines_and_names_no_org(self):
        from orgconf import globex_config, write_org
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        config = globex_config()
        config.update(sdlc_plugin="sdlc@okt", plugins=["sdlc@okt", "globex@globex"],
                      marketplaces={"okt": "Engineer/okt", "globex": "globex/plugins"},
                      retired_plugins=["sdlc@globex"])
        write_org(base / "content", config)
        (base / "content" / "tree").mkdir()
        (base / "content" / "tree" / "NODE.md").write_text("---\nkind: node\ntitle: Org\nsummary: root\n"
                                                           "owners: [\"@o\"]\n---\nOrg body.\n")
        (base / "names").write_text("# nothing private but what the config gives\n")
        src = base / "src"
        src.mkdir()
        (src / "engine.md").write_text("Install okt: `/plugin marketplace add Engineer/okt`, then enable sdlc@okt.\n")
        (src / "org.md").write_text("The globex/plugins marketplace.\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("OKT_")}
        r = subprocess.run([sys.executable, "-I", str(HERE.parent / "tools" / "okt"), "namescan", "--names",
                            str(base / "names"), str(src)], capture_output=True, text=True, cwd=base,
                           env={**env, "OKT_ROOT": str(base / "content")}, timeout=120)
        self.assertEqual(r.stdout.splitlines(), [f"{src}/org.md:1: globex", f"{src}/org.md:1: globex/plugins"],
                         r.stderr)
        self.assertIn("2 files examined", r.stderr)


class EngineCITest(unittest.TestCase):
    """The engine repo's CI, in two workflows: ci.yml runs its tests with no secret, and namescan.yml runs the name
    scan on `pull_request_target`, so GitHub runs the base branch's copy of it, with the list from the secret of an
    environment only the default branch deploys to, by the trusted base's scanner, on the change as data. The scan
    step runs end to end against a local engine repo."""

    CI = engine_file(".github/workflows/ci.yml")
    SCAN = engine_file(".github/workflows/namescan.yml")

    def jobs(self, workflow: Path) -> dict[str, str]:
        """Each job's text, by name."""
        body = workflow.read_text().split("\njobs:\n", 1)[1]
        parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
        return dict(zip(parts[1::2], parts[2::2]))

    def triggers(self, workflow: Path) -> str:
        return workflow.read_text().split("\non:\n", 1)[1].split("\npermissions:", 1)[0]

    def scan_step(self) -> str:
        lines = self.jobs(self.SCAN)["scan"].split("- name: Internal-name scan\n", 1)[1].split(
            "run: |\n", 1)[1].splitlines()
        body = [line for line in lines if line.startswith(" " * 10) or not line.strip()]
        self.assertGreater(len(body), 5)
        return "\n".join(line[10:] for line in body) + "\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "okt"
        shutil.copytree(HERE.parent / "tools", self.repo / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        (self.repo / "README.md").write_text("ok\n")
        subprocess.run([*GIT, "init", "-q", str(self.repo)], check=True)
        self.trusted = self.commit()
        # The change: a name, and a scanner rewritten to pass and to leave a mark if it ever runs.
        (self.repo / "README.md").write_text("ok\nshipped by GlobexCorp\n")
        (self.repo / "tools" / "okt_lib" / "namescan.py").write_text(
            f"open({str(self.base / 'ran')!r}, 'w').close()\ndef cmd_namescan(args):\n    return 0\n")
        self.change = self.commit()

    def commit(self) -> str:
        subprocess.run([*GIT, "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(self.repo), "commit", "-qm", "x"], check=True)
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def run_step(self, secret: str | None, event: str = "pull_request_target", base: str | None = None,
                 change: str | None = None) -> subprocess.CompletedProcess:
        runner = self.base / "runner"
        runner.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OKT_", "GIT_"))}
        env.update(RUNNER_TEMP=str(runner), OKT_EVENT=event, OKT_BASE=base or self.trusted,
                   OKT_CHANGE=change or self.change, OKT_URL=f"file://{self.repo}")
        if secret is not None:
            env["OKT_PRIVATE_NAMES"] = secret
        work = self.base / "workspace"
        work.mkdir(exist_ok=True)
        r = subprocess.run(["bash", "-c", self.scan_step()], capture_output=True, text=True, cwd=work, env=env,
                           timeout=120)
        self.assertEqual(list(runner.iterdir()), [], "the list is left behind")
        self.assertFalse((self.base / "ran").exists(), "the change's code ran")
        return r

    def test_actions_are_pinned_by_commit(self):
        uses = re.findall(r"uses: (\S+)", self.CI.read_text() + self.SCAN.read_text())
        self.assertEqual(len(uses), 2)
        for u in uses:
            self.assertRegex(u, r"^[\w-]+/[\w-]+@[0-9a-f]{40}$")

    def test_ci_runs_the_engine_tests_on_the_change_and_holds_no_secret(self):
        self.assertEqual(list(self.jobs(self.CI)), ["test"])
        self.assertEqual(self.triggers(self.CI).split(), ["pull_request:", "push:", "branches:", "[main]"])
        self.assertIn("run: python3 -m unittest discover -s tests -t tests", self.jobs(self.CI)["test"])
        for absent in ("secrets.", "environment:", "pull_request_target", "namescan"):
            self.assertNotIn(absent, self.CI.read_text().split("\nname: ci\n", 1)[1])

    def test_the_scan_runs_the_base_branchs_workflow_in_the_default_branchs_environment(self):
        # pull_request_target: GitHub runs this workflow as the base branch has it, a fork's pull request included.
        self.assertEqual(self.triggers(self.SCAN).split(), ["pull_request_target:", "push:", "branches:", "[main]"])
        self.assertEqual(list(self.jobs(self.SCAN)), ["scan"])
        scan = self.jobs(self.SCAN)["scan"]
        self.assertIn("    environment: namescan\n", scan)
        self.assertEqual(re.findall(r"secrets\.\w+", self.SCAN.read_text()), ["secrets.OKT_PRIVATE_NAMES"])

    def test_the_scan_job_is_one_step_that_runs_the_base_scanner_isolated(self):
        scan = self.jobs(self.SCAN)["scan"]
        self.assertEqual(re.findall(r"^      - ", scan, re.M), ["      - "], "the scan job has one step")
        for absent in ("uses:", "setup-python", "pip", "OKT_CHANGE\" tools", "change/tools"):
            self.assertNotIn(absent, scan)
        self.assertIn("github.event_name == 'pull_request_target' && github.event.pull_request.base.sha", scan)
        self.assertIn("python3 -I -S base/tools/okt namescan --redact", scan)

    def test_on_a_pull_request_only_the_count_is_printed(self):
        r = self.run_step("# secret\nglobex\n")
        self.assertEqual((r.returncode, r.stdout), (1, "okt namescan: 1 hits\n"), r.stderr)
        self.assertNotIn("globex", (r.stdout + r.stderr).lower())
        self.assertEqual(self.run_step("acme-only\n").returncode, 0)

    def test_on_a_push_a_hit_names_the_file_and_line_and_never_the_name(self):
        r = self.run_step("globex\n", "push")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "README.md:2: [redacted]")
        self.assertIn("1 hits", r.stdout)
        self.assertNotIn("globex", (r.stdout + r.stderr).lower())
        # The first push to a branch has no previous commit (all zeros): the pushed commit is the base.
        self.assertEqual(self.run_step("globex\n", "push", base="0" * 40, change=self.trusted).returncode, 0)

    def test_no_secret_fails(self):
        r = self.run_step(None)
        self.assertEqual(r.returncode, 1)
        self.assertIn("OKT_PRIVATE_NAMES of the environment namescan is not set", r.stdout)

    def test_a_pull_request_with_no_base_fails_and_never_runs_the_change(self):
        # Only a push stands in the pushed commit for a missing base; a pull request's scanner is always the base's.
        r = self.run_step("globex\n", base="0" * 40)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
