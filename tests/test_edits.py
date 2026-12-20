"""Actions that add an entry to an existing HCL map (the registry pattern), and integer bounds."""
import contextlib
import io
import json
import subprocess
import unittest

from test_actions import ActionCase, action_spec
from test_okt import okt

REGISTRY_EMPTY = "# The registry.\n#   web = {\n#     a = 1\n#   }\nprojects = {}\n"
REGISTRY_ONE = 'projects = {\n  web = {\n    a = 1\n  }\n}\n\nother = 1\n'
ENTRY = '{{name}} = {\n  size  = {{size|hcl}}\n  count = {{count}}\n}\n'


class InsertMapEntryTest(unittest.TestCase):
    def test_into_empty_map(self):
        out = okt.insert_map_entry(REGISTRY_EMPTY, "projects", "api", 'api = {\n  a = 2\n}\n')
        self.assertEqual(out, "# The registry.\n#   web = {\n#     a = 1\n#   }\nprojects = {\n  api = {\n    a = 2\n  }\n}\n")

    def test_after_existing_entries_with_blank_line(self):
        out = okt.insert_map_entry(REGISTRY_ONE, "projects", "api", 'api = {\n  a = 2\n}\n')
        self.assertEqual(out, 'projects = {\n  web = {\n    a = 1\n  }\n\n  api = {\n    a = 2\n  }\n}\n\nother = 1\n')

    def test_refusals(self):
        cases = {
            "already": (REGISTRY_ONE, "web"),
            "exactly one": ("projects = {}\nprojects = {}\n", "x"),
            "literal map": ("projects = merge(local.a, local.b)\n", "x"),
            "closing": ("projects = {\n  web = {}\n", "x"),
        }
        for want, (text, key) in cases.items():
            with self.assertRaises(okt.InputError, msg=want) as cm:
                okt.insert_map_entry(text, "projects", key, f"{key} = {{}}\n")
            self.assertIn(want, str(cm.exception))

    def test_commented_example_is_not_the_map(self):
        # The registry's own comment shows `#   web = {`; that must not count as the map or as a key.
        out = okt.insert_map_entry(REGISTRY_EMPTY, "projects", "web", "web = {\n  a = 1\n}\n")
        self.assertIn("projects = {\n  web = {", out)


class EditActionCase(ActionCase):
    def setUp(self):
        super().setUp()
        spec = action_spec()
        spec["allowed_paths"] = ["things/*.tf", "registry.tfvars"]
        spec["inputs"]["properties"]["count"] = {"type": "integer", "minimum": 1, "maximum": 9, "default": 1}
        spec["output"] = {"branch": "feat/thing-{{name}}", "title": "feat: thing {{name}}",
                          "edits": [{"path": "registry.tfvars", "kind": "hcl_map_entry", "map": "projects",
                                     "key": "{{name}}", "template": "entry.tmpl"}]}
        self.write_action(spec)
        (self.adir / "entry.tmpl").write_text(ENTRY)
        self.spec = spec


class EditPlanTest(EditActionCase):
    def test_plan_lists_the_edit(self):
        plan = okt.plan_action(self.action(), {"name": "alpha", "reason": "because", "count": 3})
        self.assertEqual(plan["files"], [])
        self.assertEqual(plan["edits"], [{"path": "registry.tfvars", "kind": "hcl_map_entry", "map": "projects",
                                          "key": "alpha", "content": 'alpha = {\n  size  = "s"\n  count = 3\n}\n'}])
        self.assertIn("adds an entry to `projects` in `registry.tfvars`", okt.signature(self.action()))

    def test_integer_bounds(self):
        with self.assertRaises(okt.InputError) as cm:
            okt.plan_action(self.action(), {"name": "alpha", "reason": "because", "count": 10})
        self.assertIn("above the maximum 9", str(cm.exception))
        with self.assertRaises(okt.InputError):
            okt.plan_action(self.action(), {"name": "alpha", "reason": "because", "count": 0})

    def test_template_must_declare_the_key(self):
        (self.adir / "entry.tmpl").write_text("other = {}\n")
        with self.assertRaises(okt.InputError):
            okt.plan_action(self.action(), {"name": "alpha", "reason": "because"})

    def test_validation(self):
        self.assertEqual(self.errors(), [])
        bad = json.loads(json.dumps(self.spec))
        bad["output"]["edits"][0].update(kind="sed", map="pro jects")
        self.write_action(bad)
        errs = "\n".join(self.errors())
        self.assertIn("edit kind 'sed'", errs)
        self.assertIn("not an HCL identifier", errs)
        loose = json.loads(json.dumps(self.spec))
        loose["output"]["edits"][0]["key"] = "{{reason}}"
        self.write_action(loose)
        self.assertTrue(any("'reason' reaches a file or branch" in e for e in self.errors()))


class EditApplyTest(EditActionCase):
    def setUp(self):
        super().setUp()
        self.co = self.root / "checkout"
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.co)]
        self.co.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.co)], check=True)
        (self.co / "registry.tfvars").write_text(REGISTRY_ONE)
        subprocess.run([*g, "add", "-A"], check=True)
        subprocess.run([*g, "commit", "-qm", "init"], check=True)
        subprocess.run([*g, "remote", "add", "origin", "https://github.com/acme/cp"], check=True)
        self.g = g

    def apply(self, name="alpha"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = okt.main(["action", "apply", "platform/cp/new-thing", "--checkout", str(self.co),
                             "--set", f"name={name}", "--set", "reason=because"])
        return code, buf.getvalue()

    def test_entry_added_against_the_base_branch(self):
        # A different branch checked out, with its own registry change: the edit must use main's copy.
        subprocess.run([*self.g, "checkout", "-qb", "other"], check=True)
        (self.co / "registry.tfvars").write_text(REGISTRY_ONE.replace("a = 1", "a = 999"))
        subprocess.run([*self.g, "commit", "-qam", "other"], check=True)
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        text = (self.co / "registry.tfvars").read_text()
        self.assertIn("a = 1", text)
        self.assertNotIn("999", text)
        self.assertIn('  alpha = {\n    size  = "s"\n    count = 1\n  }\n}', text)

    def test_duplicate_key_refused_before_any_change(self):
        code, out = self.apply("web")
        self.assertEqual(code, 1)
        self.assertIn("`web` is already in `projects`", out)
        self.assertEqual(subprocess.run([*self.g, "branch", "--show-current"], capture_output=True,
                                        text=True).stdout.strip(), "main")
        self.assertEqual((self.co / "registry.tfvars").read_text(), REGISTRY_ONE)

    def test_missing_file_refused(self):
        subprocess.run([*self.g, "rm", "-q", "registry.tfvars"], check=True)
        subprocess.run([*self.g, "commit", "-qm", "rm"], check=True)
        code, out = self.apply()
        self.assertEqual(code, 1)
        self.assertIn("does not exist on main", out)


if __name__ == "__main__":
    unittest.main()
