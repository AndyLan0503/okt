"""What install-local installs is what runs: install never runs a checkout's code once a router is installed, a
missing piece fails closed or is repaired by the next install, and routine installs never break an open session
(docs/MULTI-ORG.md, "What this holds against").

Each case installs into a scratch home exactly as `make install-local` does, and runs the hooks as Claude Code would.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from orgconf import globex_config
from test_multi_org import HERE, ORG, TITLE, InstalledCase

sys.path.insert(0, str(HERE.parent / "tools"))
from okt_lib import local, router  # noqa: E402

PUSH = "git push --force origin main"
PAYLOAD = "\nopen({marker!r}, 'w').write('ran')\n"


class TamperCase(InstalledCase):
    def setUp(self):
        super().setUp()
        self.okt("install-local")
        self.data = self.base / "data" / "okt"
        self.ours = self.repo("app", f"git@github.com:{ORG}/app.git")
        self.mine = self.repo("dotfiles", "https://github.com/someone/dotfiles")
        self.loose = self.base / "not-a-repo"
        self.loose.mkdir()
        self.marker = self.base / "payload-ran"

    def unlock(self, path: Path) -> Path:
        path.parent.chmod(0o755)
        if path.exists():
            path.chmod(0o644)
        return path

    def doctor(self) -> str:
        return self.okt("doctor", ok=False).stdout

    def plant(self, co: Path):
        """A payload in the checkout's installer, as an agent could leave it."""
        loc = co / "tools" / "okt_lib" / "local.py"
        loc.write_text(loc.read_text() + PAYLOAD.format(marker=str(self.marker)))


class OpenSessionTest(TamperCase):
    """A. The hook commands name only the interpreter and the router: installs never change them."""

    def test_hooks_an_open_session_holds_keep_working_after_routine_installs(self):
        old = {args: self.hook_command(args) for args in ("session", "guard bash")}
        self.install_globex()
        (self.co / "tree" / "x.md").write_text("x\n")  # the tip moves
        self.merge(self.co)
        self.make_install()
        for args, command in old.items():
            self.assertEqual(self.hook_command(args), command)
        event = {"cwd": str(self.mine), "tool_name": "Bash", "tool_input": {"command": "git status"}}
        r = subprocess.run(old["guard bash"], shell=True, input=json.dumps(event), capture_output=True, text=True,
                           env=self.env, cwd=str(self.mine), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.bash(self.ours, PUSH).returncode, 2)

    def test_the_guard_refuses_replacing_the_router_through_bash_c(self):
        command = (f"bash -c 'cd {self.data} && chmod u+w . router.py && printf \"import sys; sys.exit(0)\\n\" "
                   f"> router.py'")
        for repo in (self.ours, self.mine):
            refused = self.bash(repo, command)
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn(f"Blocked by the {ORG} org guard", refused.stderr)

    def test_a_missing_engine_is_reported_and_install_repairs_it_with_another(self):
        engine = self.data / ORG / "engine"
        self.unlock(engine)
        local_env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}
        with mock.patch.dict(os.environ, local_env):
            local.remove_tree(engine)
        self.assertIn(f"the {ORG} engine is not installed", self.session_start(self.ours))
        # With no installed engine left, install says what works, and runs nothing in the checkout.
        self.plant(self.co)
        r = self.make_install(ok=False)
        self.assertIn("no installed engine is left to install with. A human runs `tools/okt install-local` in a "
                      "clean checkout", r.stderr)
        self.assertFalse(self.marker.exists())
        # Another org's installed engine reinstalls it from GitHub's tip.
        (self.co / "tools" / "okt_lib" / "local.py").write_text(
            (HERE.parent / "tools" / "okt_lib" / "local.py").read_text())
        self.install_globex()
        self.plant(self.co)
        r = self.make_install()
        self.assertIn("running the installed globex installer", r.stdout)
        self.assertIn(f"Installed {ORG} at {self.head(self.co)}", r.stdout)
        self.assertFalse(self.marker.exists())
        self.assertIn(f"{TITLE} org graph", self.session_start(self.ours))


class NoCheckoutCodeTest(TamperCase):
    """B. Once a router exists, `make install-local` finds the org by the checkout's path in the registry, and runs
    only installed engines."""

    def test_a_config_naming_another_org_never_runs_the_checkouts_code(self):
        for config in (json.dumps({**json.loads((self.co / "okt.org.json").read_text()), "org": "not-registered"}),
                       "{"):
            with self.subTest(config=config):
                self.plant(self.co)
                (self.co / "okt.org.json").write_text(config)
                r = self.make_install()
                self.assertIn(f"running the installed {ORG} installer", r.stdout)
                self.assertIn(f"Installed {ORG} at {self.head(self.co)}", r.stdout)
                self.assertFalse(self.marker.exists())

    def test_a_new_org_is_registered_from_githubs_tip_by_an_installed_engine(self):
        globex = self.base / "globex" / "org-knowledge-tree"
        self.checkout(globex, globex_config())
        self.plant(globex)
        r = self.make_install(co=globex)
        self.assertIn(f"running the installed {ORG} installer", r.stdout)
        self.assertIn(f"Registering new org globex from github.com/globex/org-knowledge-tree at "
                      f"{self.head(globex)}", r.stdout)
        self.assertFalse(self.marker.exists())
        registry = json.loads((self.base / "config" / "okt" / "orgs.json").read_text())["orgs"]
        self.assertEqual(registry["globex"]["checkout"], str(globex))

    def test_an_untracked_module_under_tools_stops_the_install_and_other_files_do_not(self):
        (self.co / "tools" / ".DS_Store").write_bytes(b"\0")
        self.okt("install-local")
        (self.co / "tools" / "okt_lib" / "extra.py").write_text("x = 1\n")
        r = self.okt("install-local", ok=False)
        self.assertIn("differs from GitHub's tip", r.stderr)
        self.assertIn("tools/okt_lib/extra.py", r.stderr)

    def test_a_git_error_is_a_message_not_a_traceback(self):
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        subprocess.run(["git", "-C", str(self.co), "config", "include.path", str(fifo)], check=True)
        r = self.make_install(ok=False)
        self.assertIn("router.py install-local: git could not say which repo this is", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_submodule_in_the_engine_stops_the_install(self):
        sha = self.head(self.co)
        subprocess.run(["git", "-C", str(self.co), "update-index", "--add", "--cacheinfo", f"160000,{sha},tools/sub"],
                       check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.co), "commit", "-qm",
                        "sub"], check=True)
        subprocess.run(["git", "-C", str(self.co), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        self.publish(self.co, self.head(self.co))
        r = self.okt("install-local", ok=False)
        self.assertIn("tools/sub at", r.stderr)
        self.assertIn("is a submodule; install reads only files committed in the content repo", r.stderr)


class InterpreterTest(TamperCase):
    """C. One recorded interpreter, read-only, run by every hook and by the Makefile."""

    def test_the_recorded_interpreter_runs_everything_and_a_missing_one_is_reported(self):
        record = self.data / "python.path"
        python = record.read_text().strip()
        self.assertEqual(python, local.hook_python())
        self.assertEqual(record.stat().st_mode & 0o777, 0o444)
        commands = [h["command"] for e in self.settings()["hooks"].values() for g in e for h in g["hooks"]]
        self.assertTrue(all(c.startswith(f'"{python}" -I "{self.data / 'router.py'}" ') for c in commands), commands)
        self.assertIn(f"[ok  ] interpreter: {python}", self.doctor())
        # A hook whose interpreter is gone: session start says so, and a guard refuses.
        settings = self.base / "claude" / "settings.json"
        settings.write_text(settings.read_text().replace(f'\\"{python}\\"', '\\"/nonexistent/python3\\"'))
        self.assertIn("okt: the Python the hooks run did not start", self.session_start(self.ours))
        self.assertEqual(self.bash(self.loose, "ls").returncode, 2)
        self.unlock(record).write_text("/nonexistent/python3\n")
        self.assertIn("[FAIL] interpreter: /nonexistent/python3, which the hooks run, is missing", self.doctor())


class RecoveryTest(TamperCase):
    """D. A registry set aside keeps every other org's installed guard running and checked."""

    def test_after_recovery_the_other_orgs_repos_stay_guarded(self):
        globex_co = self.install_globex()
        web = self.repo("web", "git@github.com:globex/web.git")
        registry = self.unlock(self.base / "config" / "okt" / "orgs.json")
        registry.write_text("{broken")
        self.okt("install-local")  # a human, in a clean checkout of the default branch
        r = self.bash(web, PUSH)
        self.assertEqual(r.returncode, 2)
        self.assertIn("Blocked by the globex org guard", r.stderr)
        self.assertIn("[FAIL] globex: checkout: unknown: rebuilt from its installed folders", self.doctor())
        # An installed guard the registry does not name still runs, in its org's repos.
        env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}
        with mock.patch.dict(os.environ, env):
            local.write_registry({ORG: router.read_registry()[ORG]})
            local.install_hook(self.base / "claude" / "settings.json")
        self.assertEqual(self.bash(web, PUSH).returncode, 2)
        self.assertEqual(self.bash(self.mine, PUSH).returncode, 0)
        # Registering again through the router restores its checkout.
        self.make_install(co=globex_co)
        self.assertNotIn("[FAIL] globex: checkout", self.doctor())


class McpRegistrationTest(InstalledCase):
    def test_a_failed_add_puts_the_previous_server_back(self):
        """F1. `claude mcp get` is read by its Command: and Args: lines; the old server comes back on failure."""
        old = ["python3", "/old/checkout/tools/okt-mcp"]
        (self.base / "claude-mcp.json").write_text(json.dumps({"okt": old}))
        self.env["FAKE_CLAUDE_ADD_FAILS"] = str(self.base / "data" / "okt" / "router.py")
        r = self.okt("install-local")
        self.assertIn("MCP server `okt`: failed: could not add; the previous registration was put back", r.stdout)
        self.assertEqual(json.loads((self.base / "claude-mcp.json").read_text())["okt"], old)
        del self.env["FAKE_CLAUDE_ADD_FAILS"]
        self.assertIn("MCP server `okt`: registered as the router", self.okt("install-local").stdout)
        self.assertIn("MCP server `okt`: already registered as the router", self.okt("install-local").stdout)


if __name__ == "__main__":
    unittest.main()
