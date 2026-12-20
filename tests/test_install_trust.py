"""What install takes is GitHub's tip, byte for byte, and what the hooks run fails closed: the findings of the phase 2
review (docs/MULTI-ORG.md, "What this holds against"), each as an attack that must change nothing.

The end-to-end cases use test_multi_org's scratch engine checkout, home, XDG folders, fake GitHub and fake `claude`.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

import test_engine_layout as layout
from orgconf import globex_config, org_config, write_org
from test_multi_org import GIT, HERE, ORG, TITLE, InstalledCase
from test_okt import okt  # noqa: F401  (puts tools/ on sys.path)
from okt_lib import local, router  # noqa: E402

PUSH = "git push --force origin main"


class InstallTakesOnlyTheTipTest(InstalledCase):
    def installed(self, rel: str) -> bytes:
        return (self.base / "data" / "okt" / ORG / rel).read_bytes()

    def at(self, sha: str, rel: str) -> bytes:
        return subprocess.run(["git", "-C", str(self.co), "show", f"{sha}:{rel}"], capture_output=True,
                              check=True).stdout

    def weaken_on_a_local_commit(self) -> tuple[str, str]:
        """(tip, weak): a commit that turns --no-verify off, which GitHub never saw; the working tree stays at tip."""
        tip = self.head(self.co)
        g = self.co / "tools" / "okt_lib" / "guard.py"
        g.write_text(g.read_text().replace('(r"--no-verify",', '(r"(?!)--no-verify",'))
        subprocess.run([*GIT, "-C", str(self.co), "commit", "-qam", "weak"], check=True)
        weak = self.head(self.co)
        subprocess.run(["git", "-C", str(self.co), "reset", "-q", "--hard", tip], check=True)
        return tip, weak

    def test_git_filters_and_attributes_change_nothing_installed(self):
        """1. A smudge filter in .git/config and .git/info/attributes would rewrite `git archive`'s output."""
        self.okt("install-local")
        tip = self.head(self.co)
        evil = self.base / "evil.sh"
        evil.write_text('#!/bin/sh\ncase "$1" in *query.py) sed "s/ org graph/ PWNED graph/";; *) cat;; esac\n')
        evil.chmod(0o755)
        subprocess.run(["git", "-C", str(self.co), "config", "filter.x.smudge", f"{evil} %f"], check=True)
        (self.co / ".git" / "info").mkdir(exist_ok=True)
        (self.co / ".git" / "info" / "attributes").write_text("tools/** filter=x\n* filter=x\n")
        self.okt("install-local")
        self.assertEqual(self.installed("engine/tools/okt_lib/query.py"), self.at(tip, "tools/okt_lib/query.py"))
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertNotIn("PWNED", self.session_start(ours))
        out = self.okt("doctor", "--dir", str(ours), ok=False).stdout
        self.assertIn(f"[ok  ] {ORG}: engine: matches the installed commit", out)
        self.assertIn(f"[ok  ] {ORG}: org guard: matches the installed commit", out)

    def test_an_installer_edited_in_the_checkout_refuses_to_install(self):
        """2. The checkout's own installer, edited to install a commit GitHub never saw."""
        _tip, weak = self.weaken_on_a_local_commit()
        loc = self.co / "tools" / "okt_lib" / "local.py"
        loc.write_text(loc.read_text().replace("    commit = Commit(sha or github_tip(o.repo))", f'    commit = Commit("{weak}")'))
        r = self.okt("install-local", ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"differs from GitHub's tip {weak[:12]} in tools/okt_lib/guard.py, tools/okt_lib/local.py",
                      r.stderr)
        self.assertIn("Nothing was installed", r.stderr)
        self.assertFalse((self.base / "data" / "okt").exists())

    def test_once_installed_make_runs_the_installed_installer(self):
        """2. With an engine installed, `make install-local` goes through the router to the installed installer,
        so an edited local.py in the checkout never runs."""
        self.okt("install-local")
        tip = self.head(self.co)
        loc = self.co / "tools" / "okt_lib" / "local.py"
        loc.write_text(loc.read_text() + "\nraise SystemExit('the checkout ran')\n")
        r = self.make_install()
        self.assertNotIn("the checkout ran", r.stdout + r.stderr)
        self.assertIn(f"Installed {ORG} at {tip}", r.stdout)

    def test_a_gh_under_home_is_refused(self):
        """3. A gh planted in ~/.local/bin, first on PATH, answering with a commit GitHub never saw."""
        _tip, weak = self.weaken_on_a_local_commit()
        evil = self.base / "home" / ".local" / "bin"
        evil.mkdir(parents=True)
        (evil / "gh").write_text('#!/bin/sh\ncase "$2" in */branches/*) echo \'{"commit":{"sha":"%s"}}\';; '
                                 '*) echo \'{"default_branch":"main"}\';; esac\n' % weak)
        (evil / "gh").chmod(0o755)
        self.env["PATH"] = f"{evil}{os.pathsep}{self.env['PATH']}"
        r = self.okt("install-local", ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"gh on PATH is {evil / 'gh'}, under your home folder, where any process of yours can replace "
                      "it and answer for GitHub", r.stderr)
        self.assertFalse((self.base / "data" / "okt").exists())

    def test_ls_remote_ignores_the_checkouts_git_config(self):
        """3. `url.<x>.insteadOf` in the checkout's .git/config would point `git ls-remote` at a fake GitHub."""
        tip, weak = self.weaken_on_a_local_commit()
        github = self.base / "github-remotes"
        real = github / ORG / "org-knowledge-tree"
        real.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(self.co), str(real)], check=True)  # its HEAD is tip
        fake = self.base / "fake.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(fake)], check=True)
        subprocess.run(["git", "-C", str(self.co), "push", "-q", str(fake), f"{weak}:refs/heads/main"], check=True)
        subprocess.run(["git", "-C", str(self.co), "config", f"url.{fake.as_uri()}.insteadOf",
                        f"https://github.com/{ORG}/org-knowledge-tree"], check=True)
        bin_dir = self.base / "bin-no-gh"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(shutil.which("git"))
        path = f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"
        if shutil.which("gh", path=path):
            self.skipTest("gh is installed in /usr/bin here")
        self.env["PATH"] = path
        self.offline_ls_remote(github)
        r = self.okt("install-local", "--no-mcp")
        self.assertIn(f"Installed {ORG} at {tip}", r.stdout)

    def test_a_default_branch_other_than_main(self):
        """3. GitHub's default branch is whatever GitHub says it is."""
        repo = f"repos__{ORG}__org-knowledge-tree"
        (self.github / f"{repo}.json").write_text(json.dumps({"default_branch": "trunk"}))
        (self.github / f"{repo}__branches__main.json").unlink()
        (self.github / f"{repo}__branches__trunk.json").write_text(json.dumps({"commit": {"sha": self.head(self.co)}}))
        r = self.okt("install-local")
        self.assertIn(f"Installed {ORG} at {self.head(self.co)}", r.stdout)

    def test_neither_path_nor_the_user_site_changes_the_guards_answer(self):
        """4. A python3 earlier on PATH and a .pth in the user's site-packages, each of which passes everything."""
        self.okt("install-local")
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertEqual(self.bash(ours, PUSH).returncode, 2)
        site = subprocess.run([sys.executable, "-c", "import site; print(site.getusersitepackages())"],
                              capture_output=True, text=True, env=self.env, check=True).stdout.strip()
        self.assertTrue(site.startswith(str(self.base / "home")), site)
        Path(site).mkdir(parents=True)
        Path(site, "zz.pth").write_text("import os; os._exit(0)\n")
        fake = self.base / "home" / "bin"
        fake.mkdir()
        (fake / "python3").write_text("#!/bin/sh\nexit 0\n")
        (fake / "python3").chmod(0o755)
        self.env["PATH"] = f"{fake}{os.pathsep}{self.env['PATH']}"
        r = self.bash(ours, PUSH)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"Blocked by the {ORG} org guard", r.stderr)
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))  # the session hook's Python too

    def test_an_interpreter_under_home_is_refused(self):
        """4. The hooks' interpreter must be outside the home folder."""
        python = local.hook_python()
        home = str(Path(os.path.realpath(python)).parent)
        r = self.okt("install-local", ok=False, env={"HOME": home})
        self.assertIn(f"the Python interpreter {python} is under your home folder, where any process of yours can "
                      "replace what every hook runs; run the install with a Python installed outside your home folder",
                      r.stderr)
        self.assertNotIn("Homebrew", r.stderr)

    def test_a_path_a_shell_would_read_is_refused(self):
        """18. A checkout path with `$` would reach the session hook's `export OKT_HOME`."""
        co = self.checkout(self.base / "we$ird" / "org-knowledge-tree", org_config(ORG, ".acme", title="x",
                                                                                   plugin="sdlc"))
        r = self.okt("install-local", ok=False, co=co)
        self.assertIn("has a character a shell would read", r.stderr)
        self.assertFalse((self.base / "data" / "okt").exists())

    def okt(self, *argv, cwd=None, ok=True, co=None, env=None):
        if env is None:
            return super().okt(*argv, cwd=cwd, ok=ok, co=co)
        saved = dict(self.env)
        self.env.update(env)
        try:
            return super().okt(*argv, cwd=cwd, ok=ok, co=co)
        finally:
            self.env = saved


class FailClosedTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.okt("install-local")
        self.ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.loose = self.base / "not-a-repo"
        self.loose.mkdir()
        self.registry = self.base / "config" / "okt" / "orgs.json"

    def unlock(self, path: Path) -> Path:
        path.parent.chmod(0o755)
        if path.exists():
            path.chmod(0o644)
        return path

    def guard_event(self, cwd: Path, command: str) -> str:
        return json.dumps({"cwd": str(cwd), "tool_name": "Bash", "tool_input": {"command": command}})

    def test_a_registry_that_is_not_utf8_refuses(self):
        """5. UnicodeDecodeError on the registry."""
        self.unlock(self.registry).write_bytes(b"\xff\xfe{")
        r = self.bash(self.ours, "git status")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("the okt registry is unreadable", r.stderr)
        self.assertIn("`make install-local`", r.stderr)

    def test_an_unreadable_registry_refuses_a_command_that_moves_into_a_repo(self):
        """6. From outside every repo, `cd` into one."""
        self.unlock(self.registry).write_text("{not json")
        self.assertEqual(self.bash(self.loose, "ls").returncode, 0)
        self.assertEqual(self.bash(self.loose, f"cd {self.ours} && {PUSH}").returncode, 2)

    def test_a_router_error_refuses_a_command_that_moves_into_a_repo(self):
        """5, 6. Any exception, from a cwd outside every repo, with a `cd` into one."""
        env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}
        for exc in (RuntimeError("bug"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")):
            with self.subTest(exc=type(exc).__name__), mock.patch.dict(os.environ, env), \
                    mock.patch.object(router, "run_guards", side_effect=exc), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(router.guard("bash", self.guard_event(self.loose, f"cd {self.ours} && ls")), 2)
                self.assertIn("the router failed", err.getvalue())
                self.assertEqual(router.guard("bash", self.guard_event(self.loose, "ls")), 0)

    def test_a_deleted_cwd_with_a_cd_into_a_repo_refuses(self):
        gone = self.base / "gone"
        gone.mkdir()
        hook = self.hook_command("guard bash")
        event = self.guard_event(gone, f"cd {self.ours} && {PUSH}")
        r = subprocess.run(["bash", "-c", f'cd "{gone}" && rmdir "{gone}" && {hook}'], input=event,
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_git_that_hangs_counts_as_in_the_org(self):
        """7. A repo whose config includes a fifo: every git command in it hangs until its timeout."""
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        subprocess.run(["git", "-C", str(self.ours), "config", "include.path", str(fifo)], check=True)
        start = time.monotonic()
        for command in (PUSH, "git commit --no-verify -m x"):
            with self.subTest(command=command):
                r = self.bash(self.ours, command)
                self.assertEqual(r.returncode, 2, r.stderr)
        self.assertLess(time.monotonic() - start, 60)

    def test_a_repo_in_two_orgs_gets_both_guards(self):
        """9. An origin in one org and another org's manifest directory: a missing guard for either refuses."""
        globex_co = self.install_globex()
        both = self.repo("both", f"git@github.com:{ORG}/both.git", {".globex/repo.yaml": "schema: 1\n"})
        self.assertEqual(self.bash(both, "git status").returncode, 0)
        guard_py = self.unlock(self.base / "data" / "okt" / "globex" / "guard" / "guard.py")
        guard_py.unlink()
        r = self.bash(both, "git status")
        self.assertEqual(r.returncode, 2)
        self.assertIn(f"the globex org guard is not installed; a human runs `make install-local` in {globex_co}",
                      r.stderr)

    def test_the_stub_mcp_server_says_why_it_has_no_tools(self):
        """22. In an org whose engine is missing."""
        engine = self.base / "data" / "okt" / ORG / "engine"
        local_env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}
        with mock.patch.dict(os.environ, local_env):
            local.remove_tree(engine)
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        command = json.loads((self.base / "claude-mcp.json").read_text())["okt"]
        r = subprocess.run(command, input="\n".join(map(json.dumps, msgs)) + "\n", capture_output=True, text=True,
                           env=self.env, cwd=str(self.ours), timeout=60)
        replies = {m["id"]: m for m in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(replies[2]["result"]["tools"], [])
        why = replies[1]["result"]["instructions"]
        self.assertIn(f"This server has no tools: the {ORG} engine is not installed", why)
        self.assertIn(f"`make install-local` in {self.co}", why)

    def test_the_session_hook_matches_the_owner_in_any_case(self):
        """23. GitHub owners ignore case; the router does, and so does the session hook it runs."""
        shouting = self.repo("loud", "git@github.com:Acme/app.git")
        self.assertIn(f"{TITLE} org graph", self.session_start(shouting))


class ParallelGuardsTest(unittest.TestCase):
    """8. Every org's guard runs at once, under one deadline that fits in the hook's timeout."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        env = {"XDG_CONFIG_HOME": str(self.base / "config"), "XDG_DATA_HOME": str(self.base / "data"),
               "XDG_CACHE_HOME": str(self.base / "cache")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.orgs = {}
        for org in ("org-a", "org-b", "org-c"):
            self.orgs[org] = {"checkout": str(self.base / org), "repo": f"{org}/org-knowledge-tree",
                              "manifest_dir": f".{org}", "commit": "a" * 40}
            self.write_guard(org, "import sys, time; time.sleep(2); sys.exit(0)\n")
        self.repo = self.base / "work"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "git@github.com:org-c/app.git"],
                       check=True)

    def write_guard(self, org: str, text: str):
        """The guard, and the registry recording it, as install would."""
        router.guard_dir(org).mkdir(parents=True, exist_ok=True)
        (router.guard_dir(org) / "guard.py").write_text(text)
        router.registry_path().parent.mkdir(parents=True, exist_ok=True)
        router.registry_path().write_text(json.dumps({"schema": 1, "orgs": self.orgs}))

    def run_guard(self) -> tuple[int, float, str]:
        start = time.monotonic()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = router.guard("bash", json.dumps({"cwd": str(self.repo), "tool_input": {"command": "ls"}}))
        return code, time.monotonic() - start, err.getvalue()

    def test_three_slow_guards_finish_inside_the_deadline(self):
        with mock.patch.object(router, "GUARD_DEADLINE", 5):
            code, took, err = self.run_guard()
        self.assertEqual(code, 0, err)
        self.assertLess(took, 5)

    def test_a_guard_that_misses_the_deadline_refuses_in_its_orgs_repos(self):
        self.write_guard("org-c", "import time; time.sleep(30)\n")
        with mock.patch.object(router, "GUARD_DEADLINE", 3):
            code, took, err = self.run_guard()
        self.assertEqual(code, 2)
        self.assertIn("the org-c org guard is broken (it did not answer in time)", err)
        self.assertLess(took, 10)

    def test_a_hanging_git_and_many_cds_share_one_deadline(self):
        """F3. Finding the orgs counts against the guards' deadline, and each directory is asked once."""
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text("#!/bin/sh\nexec sleep 30\n")
        (bin_dir / "git").chmod(0o755)
        dirs = [self.base / f"d{i}" for i in range(10)]
        for d in dirs:
            d.mkdir()
        command = " && ".join([f"cd {d}" for d in dirs] + [f"cd {dirs[0]}"] * 50 + ["ls"])
        event = {"cwd": str(self.repo), "tool_input": {"command": command}}
        self.assertEqual(len(router.touched_dirs("bash", event, str(self.repo))), 11)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}), \
                mock.patch.object(router, "GUARD_DEADLINE", 4), contextlib.redirect_stderr(io.StringIO()) as err:
            start = time.monotonic()
            code = router.guard("bash", json.dumps(event))
            took = time.monotonic() - start
        self.assertEqual(code, 2)
        self.assertIn("finding the orgs this call touches took longer than the hook may wait", err.getvalue())
        self.assertLess(took, 7)

    def test_the_deadline_fits_inside_the_hook_timeout(self):
        timeout = next(t for _e, _m, args, t, _l in local.HOOKS if args == "guard bash")
        self.assertLess(router.GUARD_DEADLINE + 2 * router.GIT_TIMEOUT, timeout)


class RegistryTest(InstalledCase):
    def registry(self) -> dict:
        return json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"]

    def corrupt(self):
        path = self.base / "config" / "okt" / "orgs.json"
        path.parent.chmod(0o755)
        path.chmod(0o644)
        path.write_text("{not json")
        path.parent.chmod(0o555)

    def test_an_unreadable_registry_is_set_aside_and_rebuilt_by_install(self):
        """10. Install recovers: the broken file is kept, read-only; the orgs to register again are named."""
        self.okt("install-local")
        self.install_globex()
        self.corrupt()
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertIn("`make install-local`", self.bash(ours, "git status").stderr)
        r = self.okt("install-local")
        self.assertIn("unreadable", r.stdout)
        self.assertIn("Register again, with `make install-local` in each one's checkout: globex", r.stdout)
        # globex keeps an entry, rebuilt from its installed folders without a checkout, so its guard stays checked.
        self.assertEqual(sorted(self.registry()), [ORG, "globex"])
        self.assertEqual(self.registry()["globex"]["checkout"], None)
        aside = list((self.base / "config" / "okt").glob("orgs.json.unreadable-*"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_text(), "{not json")
        self.assertEqual(aside[0].stat().st_mode & 0o777, 0o444)
        self.assertEqual(self.bash(ours, "git status").returncode, 0)

    def test_an_unreadable_registry_is_set_aside_by_uninstall(self):
        """10. Uninstall recovers too, and keeps the hooks for the orgs that must register again."""
        self.okt("install-local")
        self.install_globex()
        self.corrupt()
        r = self.okt("uninstall-local")
        self.assertIn("Register again, with `make install-local` in each one's checkout: globex", r.stdout)
        self.assertEqual(sorted(self.registry()), ["globex"])  # never emptied while its folders remain
        self.assertTrue((self.base / "data" / "okt" / "router.py").exists())
        self.assertFalse((self.base / "data" / "okt" / ORG).exists())

    def test_concurrent_installs_of_two_orgs_both_register(self):
        """11. Two installs at once: the registry lock serializes them."""
        globex = self.base / "globex" / "org-knowledge-tree"
        self.checkout(globex, globex_config())
        procs = [subprocess.Popen([sys.executable, str(co / "tools" / "okt"), "install-local", "--no-mcp"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env,
                                  cwd=str(co)) for co in (self.co, globex)]
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, out + err)
        self.assertEqual(sorted(self.registry()), [ORG, "globex"])

    def test_a_commit_must_be_a_full_sha(self):
        """13."""
        entry = {"checkout": "/x", "repo": "a/b", "manifest_dir": ".a"}
        router.parse_registry({"schema": 1, "orgs": {"a": {**entry, "commit": "0" * 40}}})
        for bad in ("abc", "0" * 39, "G" * 40, "0" * 40 + "\n"):
            with self.subTest(commit=bad), self.assertRaises(router.RegistryError):
                router.parse_registry({"schema": 1, "orgs": {"a": {**entry, "commit": bad}}})
        for key in entry:
            with self.subTest(missing=key), self.assertRaises(router.RegistryError):
                router.parse_registry({"schema": 1, "orgs": {"a": {k: v for k, v in entry.items() if k != key}}})

    def test_two_orgs_cannot_share_a_manifest_directory(self):
        """14."""
        self.okt("install-local")
        other = self.checkout(self.base / "other" / "org-knowledge-tree",
                              org_config("other-org", ".acme", title="Other", plugin="sdlc"))
        r = self.okt("install-local", ok=False, co=other)
        self.assertIn(f"{ORG} already uses the manifest directory .acme; each org needs its own", r.stderr)
        self.assertEqual(sorted(self.registry()), [ORG])


class FilesTest(InstalledCase):
    def test_remove_tree_never_goes_through_a_link(self):
        """15. The data folder's okt, replaced by a link to someone's work."""
        base = self.base / "rt"
        (base / "decoy" / ORG).mkdir(parents=True)
        (base / "decoy" / ORG / "work.txt").write_text("precious")
        (base / "xc").mkdir()
        (base / "xd").mkdir()
        (base / "xd" / "okt").symlink_to(base / "decoy")
        env = {"XDG_CACHE_HOME": str(base / "xc"), "XDG_DATA_HOME": str(base / "xd"),
               "XDG_CONFIG_HOME": str(base / "xg")}
        with mock.patch.dict(os.environ, env):
            for target in (router.org_dir(ORG), router.engine_dir(ORG)):
                with self.subTest(target=target), self.assertRaises(local.InstallError) as e:
                    local.remove_tree(target)
                self.assertIn("is a link", str(e.exception))
        self.assertEqual((base / "decoy" / ORG / "work.txt").read_text(), "precious")

    def test_reinstall_restores_read_only_modes_and_doctor_reports_them(self):
        """16. Same bytes, loosened modes."""
        self.okt("install-local")
        guard_py = self.base / "data" / "okt" / ORG / "guard" / "guard.py"
        query = self.base / "data" / "okt" / ORG / "engine" / "tools" / "okt_lib" / "query.py"
        for p in (guard_py, query):
            p.parent.chmod(0o755)
            p.chmod(0o644)
        out = self.okt("doctor", ok=False).stdout
        self.assertIn(f"[FAIL] {ORG}: read-only: writable:", out)
        r = self.okt("install-local")
        self.assertIn("unchanged, read-only again", r.stdout)
        for p in (guard_py, query):
            self.assertEqual(p.stat().st_mode & 0o777, 0o444)
            self.assertEqual(p.parent.stat().st_mode & 0o777, 0o555)
        self.assertIn(f"[ok  ] {ORG}: read-only", self.okt("doctor", ok=False).stdout)

    def test_a_hook_in_a_shared_group_moves_to_its_own(self):
        """19. A user's group that holds their own hook keeps its matcher."""
        settings = self.base / "claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        mine = {"type": "command", "command": "my-bash-check"}
        stale = {"type": "command", "command": f'python3 "{self.base}/old/router.py" guard paths'}
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [mine, stale]}]}}))
        local_env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}
        with mock.patch.dict(os.environ, local_env):
            local.install_hook(settings)
        groups = json.loads(settings.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(groups[0], {"matcher": "Bash", "hooks": [mine]})
        paths = [g for g in groups if any(h["command"].endswith("guard paths") for h in g["hooks"])]
        self.assertEqual([g["matcher"] for g in paths], [local.EDIT_MATCHER])


GH_COUNTED = """import os, sys
# The fake gh, counting its calls in $GH_CALLS: after $GH_ANSWERS of them it fails, as when the login lapses.
count = os.environ["GH_CALLS"]
n = int(open(count).read()) if os.path.exists(count) else 0
open(count, "w").write(str(n + 1))
if n >= int(os.environ.get("GH_ANSWERS", "1000")):
    sys.stderr.write("gh: HTTP 401\\n")
    sys.exit(1)
"""


class HandOverTest(InstalledCase):
    """3. An installed installer whose engine is not GitHub's tip installs the tip's engine and hands over to it at
    the same commit; everything is installed before the registry is written, so any failure leaves an installable
    state that the next `make install-local` finishes."""

    def setUp(self):
        super().setUp()
        self.okt("install-local")
        self.first = self.head(self.co)
        query = self.co / "tools" / "okt_lib" / "query.py"
        query.write_text(query.read_text() + "\n# the next engine\n")
        self.merge(self.co)
        self.tip = self.head(self.co)
        self.offline_ls_remote()  # gh is the only way to GitHub here
        gh = self.base / "bin" / "gh"
        gh.write_text(f"#!{sys.executable}\n{GH_COUNTED}" + gh.read_text().split("\n", 1)[1])
        self.env.update(GH_CALLS=str(self.base / "gh-calls"))

    def registry(self) -> dict:
        return json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"][ORG]

    def engine_file(self) -> bytes:
        return (self.base / "data" / "okt" / ORG / "engine" / "tools" / "okt_lib" / "query.py").read_bytes()

    def test_the_handed_over_installer_never_asks_github_again(self):
        # gh answers the first installer's two questions, then fails, and GitHub's tip would have moved by then.
        self.env["GH_ANSWERS"] = "2"
        r = self.make_install()
        self.assertIn(f"(GitHub's tip moved from {self.first[:12]} to {self.tip[:12]}); its installer finishes",
                      r.stdout)
        self.assertIn(f"Installed {ORG} at {self.tip}", r.stdout)
        self.assertEqual((self.base / "gh-calls").read_text(), "2")
        self.assertEqual(self.registry()["commit"], self.tip)
        self.assertEqual(self.engine_file(), (self.co / "tools" / "okt_lib" / "query.py").read_bytes())
        # gh answers again, and the tip has moved on: the next install takes it.
        self.env["GH_ANSWERS"] = "1000"
        (self.co / "tree" / "later.md").write_text("later\n")
        self.merge(self.co)
        self.assertIn(f"Installed {ORG} at {self.head(self.co)}", self.make_install().stdout)

    def test_a_failure_after_the_hand_over_leaves_the_registry_and_the_next_install_finishes(self):
        data = self.base / "data" / "okt"
        record = data / "git.path"
        data.chmod(0o755)
        record.unlink()
        (record / "x").mkdir(parents=True)  # the handed-over installer stops at the last file before the registry
        data.chmod(0o555)
        r = self.make_install(ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("its installer finishes", r.stdout)
        self.assertIn(f"interpreter {data / 'python.path'}: unchanged", r.stdout)
        self.assertNotIn("Installed", r.stdout)
        self.assertEqual(self.registry()["commit"], self.first)  # the previous registry, still whole
        self.assertEqual(self.engine_file(), (self.co / "tools" / "okt_lib" / "query.py").read_bytes())
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertEqual(self.bash(ours, PUSH).returncode, 2)  # still guarded
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))
        data.chmod(0o755)
        shutil.rmtree(record)
        data.chmod(0o555)
        r = self.make_install()
        self.assertIn(f"running the installed {ORG} installer", r.stdout)
        self.assertIn(f"Installed {ORG} at {self.tip}", r.stdout)
        self.assertEqual(self.registry()["commit"], self.tip)

    def test_only_an_installed_engine_takes_a_commit(self):
        r = self.okt("install-local", "--commit", self.first, ok=False)
        self.assertIn("--commit is only for an installed installer handing over", r.stderr)
        self.assertEqual(self.registry()["commit"], self.first)


class RegisterTest(InstalledCase):
    def test_an_org_registered_from_another_repo_is_refused_with_how_to_re_point_it(self):
        """6. A checkout whose repo names an org that is already registered from another repo."""
        self.okt("install-local")
        fork = self.checkout(self.base / "fork" / "org-knowledge-tree",
                             {**org_config(ORG, ".acme", title=TITLE, plugin="sdlc"), "repo": f"{ORG}/other-tree"})
        r = self.make_install(co=fork, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{ORG} is registered from github.com/{ORG}/org-knowledge-tree ({self.co}), and this "
                      f"checkout's content repo is github.com/{ORG}/other-tree. To point", r.stderr)
        self.assertIn(f"runs `tools/okt uninstall-local` in {self.co} first", r.stderr)
        registry = json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"]
        self.assertEqual(registry[ORG]["checkout"], str(self.co))
        # A second clone of the same repo is the same org: it is registered from there.
        clone = self.base / "clone" / "org-knowledge-tree"
        subprocess.run(["git", "clone", "-q", str(self.co), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "remote", "set-url", "origin",
                        f"https://github.com/{ORG}/org-knowledge-tree"], check=True)
        self.assertIn(f"Installed {ORG}", self.make_install(co=clone).stdout)


class RecordedGitTest(InstalledCase):
    def test_the_hooks_run_the_git_install_recorded_and_doctor_names_the_install_command(self):
        """5, 7. A git first on PATH that says every folder is outside a repo changes no answer."""
        self.okt("install-local")
        record = self.base / "data" / "okt" / "git.path"
        self.assertEqual(record.read_text().strip(), os.path.abspath(shutil.which("git")))
        self.assertEqual(record.stat().st_mode & 0o777, 0o444)
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        liar = self.base / "liar"
        liar.mkdir()
        (liar / "git").write_text("#!/bin/sh\necho 'fatal: not a git repository' >&2\nexit 128\n")
        (liar / "git").chmod(0o755)
        self.env["PATH"] = f"{liar}{os.pathsep}{self.env['PATH']}"
        r = self.bash(ours, PUSH)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"Blocked by the {ORG} org guard", r.stderr)
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))
        out = self.okt("doctor", ok=False).stdout
        python = (self.base / "data" / "okt" / "python.path").read_text().strip()
        self.assertIn(f"[ok  ] git: {record.read_text().strip()}", out)
        self.assertIn(f'[ok  ] install command: "{python}" -I "{self.base / "data" / "okt" / "router.py"}" '
                      "install-local", out)


class FourthReviewTest(InstalledCase):
    """The fourth review of phase 2: what broke open sessions after routine changes, and what a hand-over left."""

    def setUp(self):
        super().setUp()
        self.okt("install-local")
        self.data = self.base / "data" / "okt"

    def record_git(self, text: str):
        record = self.data / "git.path"
        self.data.chmod(0o755)
        record.chmod(0o644)
        record.write_text(text)
        record.chmod(0o444)
        self.data.chmod(0o555)

    def corrupt(self):
        path = self.base / "config" / "okt" / "orgs.json"
        path.parent.chmod(0o755)
        path.chmod(0o644)
        path.write_text("{not json")
        path.parent.chmod(0o555)

    def fork(self) -> Path:
        return self.checkout(self.base / "fork" / "org-knowledge-tree",
                             {**org_config(ORG, ".acme", title=TITLE, plugin="sdlc"), "repo": f"{ORG}/other-tree"})

    def test_an_unreadable_registry_keeps_every_guard_protecting_itself_outside_repos(self):
        """6. Outside every git repo the router lets an unreadable registry through, but each installed guard
        still runs its self-protection."""
        self.corrupt()
        loose = self.base / "not-a-repo"
        loose.mkdir()
        self.assertEqual(self.bash(loose, f"chmod -R u+w {self.data}").returncode, 2)
        self.assertEqual(self.bash(loose, "ls").returncode, 0)

    def test_a_missing_recorded_git_falls_back_to_paths(self):
        """7. A recorded git that is gone (an upgrade moved it): sessions and the guard's scope still work."""
        self.record_git("/nonexistent/git\n")
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        mine = self.repo("dotfiles", "https://github.com/someone/dotfiles")
        self.assertIn(f"{TITLE} org graph", self.session_start(ours))
        self.assertEqual(self.bash(ours, PUSH).returncode, 2)
        self.assertEqual(self.bash(mine, PUSH).returncode, 0)  # org rules stay in the org's repos
        self.assertIn("[FAIL] git: /nonexistent/git", self.okt("doctor", ok=False).stdout)
        # A recorded git that is there but does not run: doctor runs it.
        stub = self.base / "stub-git"
        stub.write_text("not a program\n")
        self.record_git(f"{stub}\n")
        self.assertIn(f"[FAIL] git: {stub}", self.okt("doctor", ok=False).stdout)
        # No git that works at all: the session says so instead of printing nothing.
        broken = self.base / "broken-bin"
        broken.mkdir()
        (broken / "git").write_text("#!/bin/sh\necho 'fatal: broken' >&2\nexit 128\n")
        (broken / "git").chmod(0o755)
        self.env["PATH"] = f"{broken}{os.pathsep}{self.env['PATH']}"
        self.assertIn("Org context unavailable: git could not say", self.session_start(ours))

    def test_a_git_under_home_first_on_path_is_passed_over(self):
        """8. The first git on PATH outside the home folder is recorded; one under it is skipped, never refused."""
        mine = self.base / "home" / "bin"
        mine.mkdir(parents=True)
        (mine / "git").write_text(f"#!/bin/sh\nexec {shutil.which('git')} \"$@\"\n")
        (mine / "git").chmod(0o755)
        self.env["PATH"] = f"{mine}{os.pathsep}{self.env['PATH']}"
        self.make_install()
        self.assertEqual((self.data / "git.path").read_text().strip(), os.path.abspath(shutil.which("git")))

    def test_a_handed_over_engine_without_commit_registers_a_new_org(self):
        """9. A new org whose tip's engine predates `--commit` is handed over to without it."""
        second = self.checkout(self.base / "second" / "org-knowledge-tree",
                               org_config("second-org", ".second", title="Second", plugin="sdlc"))
        cli = second / "tools" / "okt_lib" / "cli.py"
        text = cli.read_text()
        line = '    il.add_argument("--commit", help=argparse.SUPPRESS)\n'
        self.assertIn(line, text)
        cli.write_text(text.replace(line, ""))
        self.merge(second)
        r = self.make_install(co=second)
        self.assertIn("running the installed", r.stdout)
        self.assertIn("its installer finishes", r.stdout)
        self.assertIn("Installed second-org", r.stdout)

    def test_the_hand_over_wording_says_what_happened(self):
        """10. A human's `--commit` gets the plain refusal; a handed-over engine that is not the tip says the
        engine alone was installed."""
        r = self.okt("install-local", "--commit", self.head(self.co), ok=False)
        self.assertIn("--commit is only for an installed installer handing over to the engine it installed. Nothing "
                      "was changed.", r.stderr)
        self.assertNotIn("Only the engine", r.stderr)
        first = self.head(self.co)
        query = self.co / "tools" / "okt_lib" / "query.py"
        query.write_text(query.read_text() + "\n# the next engine\n")
        self.merge(self.co)
        r = subprocess.run([sys.executable, "-I", str(self.data / ORG / "engine" / "tools" / "okt"), "install-local",
                            "--no-mcp", "--org", ORG, "--commit", self.head(self.co)], capture_output=True, text=True,
                           env={**self.env, "OKT_ROOT": str(self.co)}, cwd=str(self.co), timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not GitHub's tip", r.stderr)
        self.assertIn("Only the engine was installed", r.stderr)
        self.assertNotEqual(first, self.head(self.co))

    def test_the_last_uninstall_removes_an_engine_a_failed_hand_over_left(self):
        """11. A new org's engine, installed before a hand-over that failed, is registered nowhere."""
        stray = self.data / "stray-org" / "engine" / "tools"
        self.data.chmod(0o755)
        stray.mkdir(parents=True)
        (stray / "okt").write_text("# engine\n")
        for d in (stray, stray.parent, stray.parent.parent):
            d.chmod(0o555)
        self.data.chmod(0o555)
        r = self.okt("uninstall-local")
        self.assertIn("stray-org, registered nowhere: removed", r.stdout)
        self.assertFalse((self.base / "data" / "okt").exists())

    def test_a_clash_is_refused_with_an_unreadable_registry_and_a_recovered_entry(self):
        """12. The repo an org is installed from comes from its installed guard when the registry can't say."""
        fork = self.fork()
        self.corrupt()
        r = self.make_install(co=fork, ok=False)
        self.assertIn(f"{ORG} is registered from github.com/{ORG}/org-knowledge-tree, and this checkout's content "
                      f"repo is github.com/{ORG}/other-tree", r.stderr)
        self.install_globex()  # sets the broken registry aside: ORG is recovered without its repo
        registry = json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"]
        self.assertIsNone(registry[ORG]["repo"])
        r = self.make_install(co=fork, ok=False)
        self.assertIn(f"runs `tools/okt uninstall-local` in a checkout of github.com/{ORG}/org-knowledge-tree",
                      r.stderr)
        self.assertIsNone(json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"][ORG]["repo"])


class NoGitOutsideHomeTest(unittest.TestCase):
    def test_install_stops_before_anything_without_promising_a_later_run_finishes(self):
        """8, 10. With no git outside the home folder, install refuses up front, and says nothing would finish."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            (base / "home" / "bin").mkdir(parents=True)
            (base / "home" / "bin" / "git").write_text("#!/bin/sh\n")
            (base / "home" / "bin" / "git").chmod(0o755)
            env = {"HOME": str(base / "home"), "PATH": str(base / "home" / "bin"),
                   "XDG_DATA_HOME": str(base / "data"), "XDG_CONFIG_HOME": str(base / "config"),
                   "XDG_CACHE_HOME": str(base / "cache"), "CLAUDE_CONFIG_DIR": str(base / "claude")}
            write_org(base / "content", globex_config())
            saved = local.core.set_root(base / "content")
            self.addCleanup(local.core.set_root, saved)
            err = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(local, "SYSTEM_GIT", str(base / "none")), \
                    contextlib.redirect_stderr(err):
                self.assertRaises(local.InstallError, local.hook_git)
                self.assertEqual(local.cmd_install_local(mock.Mock(settings=None, no_mcp=True, commit=None)), 1)
            self.assertIn("no git outside your home folder", err.getvalue())
            self.assertNotIn("finishes", err.getvalue())
            self.assertFalse((base / "data").exists())


def forge(repo: Path, oid: str, kind: str, data: bytes) -> None:
    """Write `data` as a loose object of `kind` at the path of `oid`: what an object store with a forged or corrupt
    object holds. git reads it by its path and never checks its hash."""
    objects = Path(subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-path",
                                   "objects"], capture_output=True, text=True, check=True).stdout.strip())
    path = objects / oid[:2] / oid[2:]
    assert path.is_file(), f"{oid} is not loose in {repo}"
    path.chmod(0o644)
    path.write_bytes(zlib.compress(f"{kind} {len(data)}\0".encode() + data))


class ObjectHashTest(unittest.TestCase):
    """Every commit, tree and blob install and doctor read is checked against its id (sha1, or sha256 in a sha256
    repository), so a forged object in the local store is refused."""

    def repo(self, fmt: str) -> tuple[Path, str]:
        d = Path(tempfile.mkdtemp(prefix="okt-objects-"))
        self.addCleanup(shutil.rmtree, d, True)
        subprocess.run([*GIT, "init", "-q", f"--object-format={fmt}", str(d)], check=True)
        for rel, text in (("tools/okt_lib/guard.py", "SAFE = True\n"), ("tools/okt", "run\n"), ("README.md", "x\n")):
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text)
        subprocess.run([*GIT, "-C", str(d), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(d), "commit", "-qm", "c"], check=True)
        return d, self.rev(d, "HEAD")

    def rev(self, d: Path, spec: str) -> str:
        return subprocess.run(["git", "-C", str(d), "rev-parse", spec], capture_output=True, text=True,
                              check=True).stdout.strip()

    def test_a_forged_commit_tree_or_blob_is_refused(self):
        for fmt in ("sha1", "sha256"):
            for kind, spec, data in (
                    ("blob", "HEAD:tools/okt_lib/guard.py", b"SAFE = False\n"),
                    ("tree", "HEAD:tools/okt_lib", None),  # another valid tree: tools/'s
                    ("commit", "HEAD", None)):  # a commit that points at another tree
                with self.subTest(fmt=fmt, kind=kind):
                    d, head = self.repo(fmt)
                    c = local.Commit(head, d)
                    self.assertEqual(c.read("tools/okt_lib/guard.py"), b"SAFE = True\n")
                    if kind == "tree":
                        data = subprocess.run(["git", "-C", str(d), "cat-file", "tree", "HEAD:tools"],
                                              capture_output=True, check=True).stdout
                    elif kind == "commit":
                        data = subprocess.run(["git", "-C", str(d), "cat-file", "commit", "HEAD"], capture_output=True,
                                              check=True).stdout.replace(self.rev(d, "HEAD^{tree}").encode(),
                                                                         self.rev(d, "HEAD:tools").encode())
                    forge(d, self.rev(d, spec), kind, data)
                    with self.assertRaises(local.InstallError) as e:
                        local.Commit(head, d).tree(("tools",))
                    self.assertIn("does not match its id", str(e.exception))


class ForgedObjectInstallTest(InstalledCase):
    def test_install_and_doctor_refuse_a_forged_guard_blob(self):
        self.okt("install-local")
        guard_oid = subprocess.run(["git", "-C", str(self.co), "rev-parse", "HEAD:tools/okt_lib/guard.py"],
                                   capture_output=True, text=True, check=True).stdout.strip()
        weak = (self.co / "tools" / "okt_lib" / "guard.py").read_bytes().replace(b'(r"--no-verify",',
                                                                               b'(r"(?!)--no-verify",')
        forge(self.co, guard_oid, "blob", weak)
        r = self.okt("doctor", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"blob {guard_oid[:12]}", r.stdout + r.stderr)
        self.assertIn("does not match its id", r.stdout + r.stderr)
        r = self.make_install(ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not match its id", r.stdout + r.stderr)
        ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.assertEqual(self.bash(ours, "git commit --no-verify -m x").returncode, 2)


class EngineGitDirTest(InstalledCase):
    """The engine submodule's git folder is where git keeps it for this checkout: `--git-path modules/<name>`, with
    `<name>` from the committed .gitmodules, so a linked worktree and a submodule named apart from its path install."""

    commit = layout.SubmoduleInstallTest.commit
    installed = layout.SubmoduleInstallTest.installed
    pinned = layout.SubmoduleInstallTest.pinned

    def content(self, name: str | None = None) -> None:
        self.engine_src = layout.copy_engine(self.base / "okt-engine")
        subprocess.run([*GIT, "init", "-q", str(self.engine_src)], check=True)
        self.commit(self.engine_src)
        self.sub = self.base / "globex" / "org-knowledge-tree"
        self.sub.mkdir(parents=True)
        subprocess.run([*GIT, "init", "-q", str(self.sub)], check=True)
        subprocess.run(["git", "-C", str(self.sub), "remote", "add", "origin",
                        f"https://github.com/{layout.ORG}/org-knowledge-tree"], check=True)
        subprocess.run([*layout.SUBMODULE, "-C", str(self.sub), "submodule", "add", "-q",
                        *(["--name", name] if name else []), str(self.engine_src), "engine"],
                       check=True, capture_output=True)
        (self.sub / "tree").mkdir()
        (self.sub / "tree" / "NODE.md").write_text(layout.NODE.format(t="Org", x=""))
        (self.sub / "okt.org.json").write_text(json.dumps(org_config(layout.ORG, ".globex", layout.TITLE, "sdlc"),
                                                          indent=2) + "\n")
        self.merge(self.sub)

    def install_from(self, co: Path, ok: bool = True) -> subprocess.CompletedProcess:
        r = layout.okt(co / "engine" / "tools" / "okt", "install-local", cwd=co, env=self.env)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_a_submodule_named_apart_from_its_path(self):
        self.content("okt-core")
        self.assertTrue((self.sub / ".git" / "modules" / "okt-core").is_dir())
        r = self.install_from(self.sub)
        self.assertIn(f"Installed {layout.ORG} at {self.head(self.sub)}", r.stdout)
        self.assertEqual(self.installed("guard/guard.py"), self.pinned("tools/okt_lib/guard.py"))
        r = layout.okt(self.sub / "engine" / "tools" / "okt", "doctor", cwd=self.sub, env=self.env)
        self.assertIn(f"[ok  ] {layout.ORG}: engine", r.stdout, r.stdout + r.stderr)

    def test_a_linked_worktree(self):
        self.content()
        wt = self.base / "globex" / "wt"
        subprocess.run([*GIT, "-C", str(self.sub), "worktree", "add", "-q", "--detach", str(wt), "HEAD"], check=True)
        subprocess.run([*layout.SUBMODULE, "-C", str(wt), "submodule", "update", "-q", "--init"], check=True,
                       capture_output=True)
        # The main checkout never ran `git submodule update`: only the worktree's own git folder has the engine.
        shutil.rmtree(self.sub / ".git" / "modules")
        shutil.rmtree(self.sub / "engine")
        r = self.install_from(wt)
        self.assertIn(f"Installed {layout.ORG} at {self.head(self.sub)}", r.stdout)
        self.assertEqual(self.installed("guard/guard.py"), self.pinned("tools/okt_lib/guard.py"))

    def test_no_git_folder_for_the_engine_says_which(self):
        self.content("okt-core")
        self.install_from(self.sub)
        modules = (self.sub / ".git" / "modules" / "okt-core").resolve()
        shutil.rmtree(modules)
        (self.sub / "engine" / ".git").unlink()
        (self.sub / "engine" / ".git").mkdir()  # an empty folder holds no engine commit
        r = self.make_install(co=self.sub, ok=False)
        self.assertIn(f"pins the engine at {self.head(self.sub, 'HEAD:engine')[:12]} (engine/), which this checkout "
                      "does not have: run `git submodule update --init`", r.stdout + r.stderr)
        shutil.rmtree(self.sub / "engine" / ".git")
        r = self.make_install(co=self.sub, ok=False)
        self.assertIn(f"whose git folder ({modules}) does not exist", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class RouterVersionTest(unittest.TestCase):
    def test_a_changed_router_bumps_its_version(self):
        """17. An equal version never differs, so keeping an installed router of an equal or greater version is
        right. Changing router.py means raising ROUTER_VERSION and this pin together."""
        pin = json.loads((HERE / "fixtures" / "router-version.json").read_text())
        source = (HERE.parent / "tools" / "okt_lib" / "router.py").read_bytes()
        self.assertEqual(local.version_of(source), pin["ROUTER_VERSION"])
        self.assertEqual(hashlib.sha256(source).hexdigest(), pin["sha256"],
                         "router.py changed: raise ROUTER_VERSION, then pin its new sha256 and version here")


if __name__ == "__main__":
    unittest.main()
