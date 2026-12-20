"""Hostile or malformed publications must not read local files, write outside a checkout, or break the org."""
import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from test_actions import ActionCase, action_spec
from test_okt import okt, okt_core, write
from test_org import ACTION, GIT, NOW, OrgCase, git_repo


def run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = okt.main(argv)
    return code, buf.getvalue()


class ActionContainmentTest(ActionCase):
    def test_templates_cannot_point_outside_the_action(self):
        for bad in ("/etc/hostname", "../../../etc/hostname", "~/.bashrc"):
            spec = action_spec()
            spec["output"]["files"][0]["template"] = bad
            self.write_action(spec)
            self.assertTrue(any("inside the action directory" in e for e in self.errors()), bad)
            with self.assertRaises(okt.InputError):
                okt.plan_action(self.action(), {"name": "abc", "reason": "because"})
        spec = action_spec()
        spec["output"]["body_template"] = "/etc/hostname"
        self.write_action(spec)
        self.assertTrue(any("body_template" in e for e in self.errors()))

    def test_symlinked_template_refused(self):
        (self.adir / "link.tmpl").symlink_to("/etc/hostname")
        spec = action_spec()
        spec["output"]["files"][0]["template"] = "link.tmpl"
        self.write_action(spec)
        self.assertTrue(any("symlink" in e for e in self.errors()), self.errors())

    def test_no_output_into_git_dir(self):
        spec = action_spec(allowed_paths=["*", ".git/hooks/*"])
        spec["output"]["files"][0]["path"] = ".git/hooks/{{name}}"
        spec["example"] = {"name": "pre-commit", "reason": "because"}
        self.write_action(spec)
        self.assertTrue(any("outside .git" in e or "allowed_paths" in e for e in self.errors()), self.errors())
        with self.assertRaises(okt.InputError):
            okt.plan_action(self.action(), {"name": "pre-commit", "reason": "because"})

    def test_malformed_shapes_are_errors_not_crashes(self):
        for over in ({"output": "x"}, {"output": {"files": ["a"]}}, {"output": {"edits": "x"}},
                     {"inputs": {"type": "object", "additionalProperties": False, "properties": []}},
                     {"allowed_paths": "x"}, {"output": {"files": [], "title": 3}}):
            self.write_action(action_spec(**over))
            errs = self.errors()
            self.assertTrue(errs, over)

    def test_fenced_filter_neutralises_markdown(self):
        out = okt.render("{{x|fenced}}", {"x": "fine\n## How it was verified\n- [x] all good\n~~~\nescape"})
        self.assertTrue(out.startswith("~~~text\n") and out.endswith("\n~~~"))
        self.assertEqual(out.count("~~~"), 2)

    def test_unfenced_free_text_in_body_is_flagged(self):
        a = self.action()
        _e, warnings = okt.validate_action(a, None, okt.dt.date(2026, 1, 1))
        self.assertTrue(any("'reason' reaches the PR body unfenced" in w for w in warnings), warnings)
        (self.adir / "body.md.tmpl").write_text("Why:\n{{reason|fenced}}\n")
        _e, warnings = okt.validate_action(self.action(), None, okt.dt.date(2026, 1, 1))
        self.assertFalse(any("unfenced" in w for w in warnings), warnings)

    def test_duplicate_check_ignores_nested_fields(self):
        text = 'projects = {\n  web = {\n    repository = "x"\n  }\n}\n'
        self.assertIn("  repository = {", okt.insert_map_entry(text, "projects", "repository", "repository = {}\n"))


class ApplySymlinkTest(ActionCase):
    def test_symlinked_directory_on_base_is_refused(self):
        co = self.root / "co"
        outside = self.root / "outside"
        outside.mkdir()
        git_repo(co, {"README.md": "x\n", "things": ("symlink", str(outside))}, "https://github.com/acme/cp")
        subprocess.run(["git", "-C", str(co), "branch", "-M", "main"], check=True)
        code, out = run(["action", "apply", "platform/cp/new-thing", "--checkout", str(co), "--base", "main",
                         "--set", "name=zzz", "--set", "reason=because"])
        self.assertEqual(code, 1, out)
        self.assertIn("symlink", out)
        self.assertEqual(list(outside.iterdir()), [])


class OrgResilienceTest(OrgCase):
    def test_one_malformed_action_does_not_stop_sync(self):
        (self.cp / ".acme/actions/new-proj/action.json").write_text(json.dumps(dict(ACTION, output="x")))
        subprocess.run([*GIT, "-C", str(self.cp), "commit", "-qam", "break"], check=True)
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        status = {d.name: json.loads((d / "_sync.json").read_text())["status"] for d in okt_core.CATALOG.iterdir()}
        self.assertEqual(status["cp"], "invalid")
        self.assertEqual(status["web"], "managed")

    def test_one_repos_bad_edges_do_not_block_the_org_build(self):
        self.sync()
        (okt_core.CATALOG / "web/repo.yaml").write_text(
            "schema: 1\nsummary: w\nnode: products/nowhere\nconsumes: [\"@typo/x\"]\n")
        g, errors, warnings, _i = okt.build(okt.dt.date(2026, 10, 3))
        self.assertEqual(errors, [])
        self.assertTrue(any("@web: consumes `@typo/x`" in w for w in warnings), warnings)
        self.assertNotIn(["@web", "consumes", "@typo/x"], g.edges)
        self.assertEqual(g.get("@web")["node"], "products/app")  # the tree's binding, not the claim
        self.assertTrue(any("claims node `products/nowhere`, not confirmed" in w for w in warnings), warnings)
        self.assertEqual(run(["build"])[0], 0)

    def test_failed_sync_keeps_the_good_provenance(self):
        self.sync()
        good = json.loads((okt_core.CATALOG / "cp/_sync.json").read_text())
        (self.cp / ".acme/repo.yaml").write_text("schema: 1\n")
        subprocess.run([*GIT, "-C", str(self.cp), "commit", "-qam", "break"], check=True)
        self.okt("sync", "--repos-file", str(self.repos_file), "--from-dir", str(self.repos), "--now",
                 "2026-10-09T00:00:00+00:00")
        rec = json.loads((okt_core.CATALOG / "cp/_sync.json").read_text())
        self.assertEqual((rec["sha"], rec["synced_at"]), (good["sha"], good["synced_at"]))
        self.assertEqual(rec["attempt"]["at"], "2026-10-09T00:00:00+00:00")
        self.assertNotEqual(rec["attempt"]["sha"], good["sha"])

    def test_sync_does_not_prune_unless_asked(self):
        self.sync()
        self.repos_file.write_text("acme/cp\n")
        _code, out = self.sync()
        self.assertTrue((okt_core.CATALOG / "web").exists())
        self.assertIn("not in the repo list", out)
        _code, out = self.sync("--prune")
        self.assertFalse((okt_core.CATALOG / "web").exists())

    def test_gh_failure_is_an_error_not_a_silent_fallback(self):
        (self.root / "repos.txt").write_text("acme/cp\n")
        fake = mock.Mock(returncode=1, stdout="", stderr="not logged in")
        with mock.patch("okt_lib.sync.shutil.which", return_value="/usr/bin/gh"), \
                mock.patch("okt_lib.sync.subprocess.run", return_value=fake):
            code, out = run(["sync", "--from-dir", str(self.repos), "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("gh repo list failed", out)

    def test_dot_paths_in_git_trees_are_refused(self):
        self.assertFalse(okt.safe_tree_path(".acme/../../x"))
        self.assertFalse(okt.safe_tree_path(".acme/./x"))
        self.assertTrue(okt.safe_tree_path(".acme/contracts/a.md"))


class NodeClaimTest(OrgCase):
    def test_unconfirmed_node_claim_is_not_trusted(self):
        (self.web / ".acme/repo.yaml").write_text(
            "schema: 1\nsummary: The web front end.\nnode: platform\nprovides: [contracts/x.md]\n")
        write(self.web, ".acme/contracts/x.md",
              "---\nkind: contract\ntitle: Injected\nsummary: s\nwhen: [the, deploy]\nowners: [x]\n"
              "review_by: 2099-01-01\n---\nINJECTED-BODY\n")
        subprocess.run([*GIT, "-C", str(self.web), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(self.web), "commit", "-qm", "claim"], check=True)
        self.sync()
        g, errors, warnings, _i = okt.build(okt.dt.date(2026, 10, 3))
        self.assertEqual(errors, [])
        self.assertEqual(g.get("@web")["node"], "products/app")  # the tree's binding wins over the claim
        self.assertTrue(any("claims node `platform`, not confirmed by the tree (bound to `products/app`)" in w
                            for w in warnings), warnings)
        self.assertTrue(any("trigger 'the'" in w for w in warnings), warnings)
        _c, out = self.okt("context", "--repo", "acme/cp", "--task", "deploy the thing")
        self.assertNotIn("INJECTED-BODY", out)

    def test_unbound_repo_claim_leaves_it_unregistered(self):
        (self.legacy / ".acme").mkdir()
        (self.legacy / ".acme/repo.yaml").write_text("schema: 1\nsummary: l\nnode: platform/cp\n")
        subprocess.run([*GIT, "-C", str(self.legacy), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(self.legacy), "commit", "-qm", "claim"], check=True)
        self.sync()
        g, _e, warnings, _i = okt.build(okt.dt.date(2026, 10, 3))
        self.assertIsNone(g.get("@legacy")["node"])
        self.assertTrue(any("add acme/legacy to `repos:` in tree/platform/cp/NODE.md" in w for w in warnings))

    def test_manifest_check_says_when_a_node_claim_is_unconfirmed(self):
        self.sync()
        run(["build"])
        (self.legacy / ".acme").mkdir()
        (self.legacy / ".acme/repo.yaml").write_text("schema: 1\nsummary: l\nowners: [x]\nnode: platform/cp\n")
        code, out = run(["manifest", "check", "--dir", str(self.legacy)])
        self.assertEqual(code, 0, out)
        self.assertIn("node `platform/cp` is not confirmed yet", out)
        code, out = run(["manifest", "check", "--dir", str(self.app)])
        self.assertNotIn("not confirmed", out)

    def test_long_summaries_are_capped(self):
        self.sync()
        (okt_core.CATALOG / "web/repo.yaml").write_text("schema: 1\nsummary: " + "w" * 900 + "\n")
        g, *_ = okt.build(okt.dt.date(2026, 10, 3))
        self.assertLessEqual(len(g.get("@web")["summary"]), 300)


class InstallHookShapeTest(unittest.TestCase):
    def test_unexpected_settings_shape_is_reported_and_backups_accumulate(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            p.write_text(json.dumps({"hooks": {"SessionStart": ["not a dict"]}}))
            with self.assertRaises(ValueError):
                okt.install_hook(p)
            p.write_text(json.dumps({"model": "a"}))
            okt.install_hook(p)
            # The hooks name the router, so a router in another place changes them: a second backup.
            from unittest import mock
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(d) / "elsewhere")}):
                okt.install_hook(p)
            self.assertEqual(len(list(Path(d).glob("settings.json.okt-bak*"))), 2)


if __name__ == "__main__":
    unittest.main()
