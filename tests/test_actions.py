import contextlib
import datetime as dt
import io
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from test_okt import HERE, TreeCase, okt, write

ACTION = "platform/cp/new-thing"


def action_spec(**over):
    spec = {
        "title": "New thing", "summary": "Make a thing in the provider repo.", "status": "active",
        "when": ["new thing"], "owners": ["@o"], "review_by": "2099-01-01",
        "target_repo": "acme/cp", "allowed_paths": ["things/*.tf"],
        "inputs": {
            "type": "object", "additionalProperties": False, "required": ["name", "reason"],
            "properties": {
                "name": {"type": "string", "pattern": "^[a-z][a-z0-9-]{2,20}$"},
                "size": {"type": "string", "enum": ["s", "m"], "default": "s"},
                "tags": {"type": "array", "items": {"type": "string", "pattern": "^[a-z]+$"},
                         "uniqueItems": True, "default": []},
                "count": {"type": "integer", "default": 1},
                "public": {"type": "boolean", "default": False},
                "reason": {"type": "string", "minLength": 3},
            },
        },
        "output": {
            "branch": "feat/thing-{{name}}", "title": "feat: thing {{ name }}",
            "body_template": "body.md.tmpl",
            "files": [{"path": "things/{{name}}.tf", "template": "thing.tf.tmpl"}],
        },
        "example": {"name": "alpha", "reason": "because"},
    }
    spec.update(over)
    return spec


class ActionCase(TreeCase):
    def setUp(self):
        super().setUp()
        self.adir = self.root / "tree/platform/cp/actions/new-thing"
        self.write_action(action_spec())

    def write_action(self, spec, tf='resource "x" "{{name|snake}}" {\n  name = {{name|hcl}}\n  tags = {{tags|hcl}}\n}\n',
                     body="Why: {{reason}}\n{{tags|bullets}}\n"):
        self.adir.mkdir(parents=True, exist_ok=True)
        (self.adir / "action.json").write_text(json.dumps(spec))
        (self.adir / "thing.tf.tmpl").write_text(tf)
        (self.adir / "body.md.tmpl").write_text(body)

    def action(self):
        root, _ = okt.load_tree()
        return okt.find(root, ACTION)

    def errors(self):
        return okt.validate()[0]


class SchemaTest(ActionCase):
    def test_defaults_and_valid_plan(self):
        plan = okt.plan_action(self.action(), {"name": "my-thing", "reason": "why not", "tags": ["a", "b"]})
        self.assertEqual(plan["branch"], "feat/thing-my-thing")
        self.assertEqual(plan["title"], "feat: thing my-thing")
        self.assertEqual(plan["target_repo"], "acme/cp")
        self.assertEqual(plan["inputs"]["size"], "s")
        self.assertEqual(plan["files"], [{"path": "things/my-thing.tf",
                                          "content": 'resource "x" "my_thing" {\n  name = "my-thing"\n  tags = ["a", "b"]\n}\n'}])
        self.assertEqual(plan["body"], "Why: why not\n- `a`\n- `b`\n")

    def test_all_errors_reported_together(self):
        with self.assertRaises(okt.InputError) as cm:
            okt.plan_action(self.action(), {"name": "X${evil}", "size": "xl", "tags": ["a", "a", "B"],
                                            "count": True, "bogus": 1})
        msg = str(cm.exception)
        for part in ("bogus: unknown input", "reason: required", "name: 'X${evil}' does not match",
                     "size: 'xl' is not one of", "tags: items must be unique", "tags[2]", "count: expected integer"):
            self.assertIn(part, msg)

    def test_cli_coercion(self):
        a = self.action()
        self.assertEqual(okt.coerce_cli(a, ["tags=a, b,", "count=3", "public=TRUE", "reason=x=y"]),
                         {"tags": ["a", "b"], "count": 3, "public": True, "reason": "x=y"})
        for bad in (["count=three"], ["public=yes"], ["noequals"]):
            with self.assertRaises(okt.InputError):
                okt.coerce_cli(a, bad)

    def test_render_rejects_unknowns(self):
        with self.assertRaises(okt.InputError):
            okt.render("{{ missing }}", {})
        with self.assertRaises(okt.InputError):
            okt.render("{{ name | shout }}", {"name": "x"})

    def test_rendered_path_must_stay_in_allowed_paths(self):
        spec = action_spec()
        spec["inputs"]["properties"]["name"]["pattern"] = "^[a-z./]+$"
        spec["example"] = {"name": "ok", "reason": "because"}
        self.write_action(spec)
        with self.assertRaises(okt.InputError) as cm:
            okt.plan_action(self.action(), {"name": "../../etc/x", "reason": "because"})
        self.assertIn("outside allowed_paths", str(cm.exception))


class InjectionTest(ActionCase):
    def test_hcl_filter_escapes_interpolation_even_with_loose_pattern(self):
        spec = action_spec()
        spec["inputs"]["properties"]["name"]["pattern"] = "^.+$"
        spec["output"] = {"title": "t", "files": [{"path": "things/x.tf", "template": "thing.tf.tmpl"}]}
        self.write_action(spec, tf="name = {{name|hcl}}\ntags = {{tags|hcl}}\n")
        plan = okt.plan_action(self.action(), {"name": '${file("/etc/passwd")} %{if 1}',
                                               "tags": [], "reason": "because"})
        self.assertEqual(plan["files"][0]["content"].splitlines()[0],
                         'name = "$${file(\\"/etc/passwd\\")} %%{if 1}"')

    def test_nested_arrays_are_rejected(self):
        spec = action_spec()
        spec["inputs"]["properties"]["tags"] = {"type": "array", "items": {"type": "array", "items": {"type": "string"}},
                                                "default": []}
        self.write_action(spec)
        self.assertTrue(any("array of scalars" in e for e in self.errors()), self.errors())

    def test_unsupported_types_do_not_crash_validate(self):
        spec = action_spec()
        spec["inputs"]["properties"]["size"] = {"type": ["string", "null"], "default": "s"}
        self.write_action(spec)
        self.assertTrue(any("unsupported type" in e for e in self.errors()), self.errors())

    def test_duplicate_rendered_paths(self):
        spec = action_spec()
        spec["output"]["files"].append({"path": "things/{{name}}.tf", "template": "thing.tf.tmpl"})
        self.write_action(spec)
        with self.assertRaises(okt.InputError):
            okt.plan_action(self.action(), {"name": "abc", "reason": "because"})

    def test_input_file_must_be_an_object(self):
        f = self.root / "in.json"
        f.write_text("[1]")
        self.assertEqual(self.run_okt("action", "plan", ACTION, "--input", str(f))[0], 2)


class ActionValidateTest(ActionCase):
    def test_fixture_is_clean(self):
        self.assertEqual(self.errors(), [])

    def test_unconstrained_input_reaching_a_file(self):
        self.write_action(action_spec(), tf="x = {{reason|hcl}}\n")
        self.assertTrue(any("'reason' reaches a file or branch but has no pattern or enum" in e for e in self.errors()))

    def test_unconstrained_array_items_reaching_a_file(self):
        spec = action_spec()
        del spec["inputs"]["properties"]["tags"]["items"]["pattern"]
        self.write_action(spec)
        self.assertTrue(any("'tags' reaches a file" in e for e in self.errors()))

    def test_target_repo_must_belong_to_the_node(self):
        self.write_action(action_spec(target_repo="acme/app-web"))
        self.assertTrue(any("is not bound to `platform/cp`" in e for e in self.errors()))

    def test_broken_example_and_missing_template(self):
        self.write_action(action_spec(example={"name": "Bad!", "reason": "because"}))
        self.assertTrue(any("example does not plan" in e for e in self.errors()))
        spec = action_spec()
        spec["output"]["files"][0]["template"] = "nope.tmpl"
        self.write_action(spec)
        self.assertTrue(any("template 'nope.tmpl' not found" in e for e in self.errors()))

    def test_schema_shape_and_status(self):
        spec = action_spec(status="live")
        spec["inputs"]["additionalProperties"] = True
        self.write_action(spec)
        errs = self.errors()
        self.assertTrue(any("status must be draft or active" in e for e in errs))
        self.assertTrue(any("additionalProperties: false" in e for e in errs))

    def test_mcp_tool_name_collision(self):
        long = "x" * 70
        for suffix in ("a", "b"):
            d = self.root / f"tree/platform/cp/actions/{long}{suffix}"
            d.mkdir(parents=True)
            for f in ("action.json", "thing.tf.tmpl", "body.md.tmpl"):
                (d / f).write_text((self.adir / f).read_text())
        self.assertTrue(any("MCP tool name" in e for e in self.errors()), self.errors())

    def test_bad_json_and_id_collision(self):
        (self.adir / "action.json").write_text("{nope")
        self.assertTrue(any("invalid JSON" in e for e in self.errors()))
        self.write_action(action_spec())
        write(self.root / "tree", "platform/cp/new-thing.md", "---\nkind: guide\n---\n")
        self.assertTrue(any("collides" in e for e in self.errors()))


class VisibilityTest(ActionCase):
    def test_consumer_sees_provider_action_via_related(self):
        _, out = self.run_okt("action", "list", "--repo", "acme/app-web")
        self.assertIn(ACTION, out)

    def test_unrelated_repo_does_not(self):
        write(self.root / "tree", "other/NODE.md", "---\nkind: node\ntitle: O\nsummary: o\nowners: [x]\nrepos: [acme/o]\n---\n")
        _, out = self.run_okt("action", "list", "--repo", "acme/o")
        self.assertNotIn(ACTION, out)
        _, out = self.run_okt("action", "list", "--all")
        self.assertIn(ACTION, out)

    def test_context_inlines_matched_action_and_lists_others(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "I need a new thing")
        self.assertIn(f"## Action: New thing (`{ACTION}`; matched new thing)", out)
        # Compact: one line per input, required marked, enums and defaults kept, regex patterns left out.
        self.assertIn("- `name`* (string):", out)
        self.assertIn('- `size` (s|m, default "s"):', out)
        self.assertNotIn("pattern", out)
        self.assertIn(f"Exact rules per input: `okt action show {ACTION}`", out)
        self.assertIn("pattern `^[a-z][a-z0-9-]{2,20}$`", self.run_okt("action", "show", ACTION)[1])
        _, out = self.run_okt("catalog", "--repo", "acme/app-web")
        self.assertIn(f"`{ACTION}` [action, active]", out)

    def test_cli_plan_and_show(self):
        code, out = self.run_okt("action", "plan", ACTION, "--set", "name=beta", "--set", "reason=because")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["files"][0]["path"], "things/beta.tf")
        self.assertEqual(self.run_okt("action", "plan", ACTION, "--set", "name=B")[0], 2)
        code, out = self.run_okt("action", "show", ACTION)
        self.assertIn("--set name=alpha", out)
        self.assertEqual(self.run_okt("action", "show", "platform/cp/nope")[0], 1)

    def test_index_includes_actions(self):
        g = okt.build()[0]
        self.assertEqual([a["id"] for a in g.in_node("platform/cp") if a["kind"] == "action"], [ACTION])


class ApplyTest(ActionCase):
    def setUp(self):
        super().setUp()
        self.co = self.root / "checkout"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.co)]
        self.co.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.co)], check=True)
        (self.co / "README.md").write_text("x\n")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        subprocess.run([*git, "remote", "add", "origin", "git@github.com:acme/cp.git"], check=True)

    def apply(self, *extra, name="gamma"):
        return self.run_okt("action", "apply", ACTION, "--checkout", str(self.co),
                            "--set", f"name={name}", "--set", "reason=because", *extra)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.co), *args], capture_output=True, text=True).stdout.strip()

    def test_writes_files_on_a_branch_without_committing(self):
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.git("branch", "--show-current"), "feat/thing-gamma")
        self.assertIn('name = "gamma"', (self.co / "things/gamma.tf").read_text())
        self.assertEqual(self.git("status", "--porcelain"), "?? things/")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertIn("Why: because", (self.co / ".git/OKT_PR_BODY.md").read_text())
        self.assertIn("(from main)", out)

    def test_branches_from_default_branch_not_current_head(self):
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.co)]
        subprocess.run([*g, "checkout", "-qb", "fix/other"], check=True)
        (self.co / "other.txt").write_text("unrelated")
        subprocess.run([*g, "add", "-A"], check=True)
        subprocess.run([*g, "commit", "-qm", "unrelated"], check=True)
        self.assertEqual(self.apply()[0], 0)
        self.assertFalse((self.co / "other.txt").exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "main"))
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "feat/thing-gamma@{upstream}"), "")

    def test_refuses_subdirectory_and_existing_branch(self):
        (self.co / "sub").mkdir()
        self.assertEqual(self.run_okt("action", "apply", ACTION, "--checkout", str(self.co / "sub"),
                                      "--set", "name=gamma", "--set", "reason=because")[0], 1)
        self.assertFalse((self.co / "sub/things").exists())
        self.git("branch", "feat/thing-gamma")
        self.assertEqual(self.apply()[0], 1)
        self.assertEqual(self.git("branch", "--show-current"), "main")

    def test_works_in_a_worktree(self):
        wt = self.root / "wt"
        self.git("worktree", "add", "-q", "--detach", str(wt))
        code, out = self.run_okt("action", "apply", ACTION, "--checkout", str(wt), "--base", "main",
                                 "--set", "name=gamma", "--set", "reason=because")
        self.assertEqual(code, 0, out)
        self.assertTrue((wt / "things/gamma.tf").exists())
        gitdir = subprocess.run(["git", "-C", str(wt), "rev-parse", "--absolute-git-dir"],
                                capture_output=True, text=True).stdout.strip()
        self.assertIn("Why: because", (Path(gitdir) / "OKT_PR_BODY.md").read_text())

    def test_missing_base_is_refused_before_changes(self):
        self.assertEqual(self.apply("--base", "nope")[0], 1)
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertFalse((self.co / "things").exists())

    def test_refuses_draft_unless_allowed(self):
        spec = action_spec(status="draft", requires=["the things/ module"])
        self.write_action(spec)
        self.assertEqual(self.apply()[0], 1)
        self.assertFalse((self.co / "things").exists())
        self.assertEqual(self.apply("--allow-draft")[0], 0)

    def test_refuses_wrong_repo_dirty_tree_and_overwrite(self):
        self.git("remote", "set-url", "origin", "https://github.com/acme/other")
        self.assertEqual(self.apply()[0], 1)
        self.git("remote", "set-url", "origin", "https://github.com/acme/cp")
        (self.co / "dirty.txt").write_text("x")
        self.assertEqual(self.apply()[0], 1)
        (self.co / "dirty.txt").unlink()
        (self.co / "things").mkdir()
        (self.co / "things/gamma.tf").write_text("mine")
        self.assertEqual(self.apply()[0], 1)
        self.assertEqual((self.co / "things/gamma.tf").read_text(), "mine")
        self.assertEqual(self.git("branch", "--show-current"), "main")


FIXTURES = HERE / "fixtures"


class ActionFixtureTest(unittest.TestCase):
    """An example action, invented whole (a status page list), run through the mechanics every action uses: inputs
    with `pattern` and `enum`, defaults, one entry added to an HCL map, a PR body with the free text fenced, and
    validation. The tests read the fixture's own schema, so they hold for any domain it is written in."""

    NAME = "register-status-page"
    TARGET = "status-pages.auto.tfvars"

    def action(self):
        d = FIXTURES / self.NAME
        return okt.Action(f"@platform/{self.NAME}", d, json.loads((d / "action.json").read_text()), None,
                          "globex/platform")

    def edit(self) -> dict:
        (edit,) = self.action().spec["output"]["edits"]
        return edit

    def test_the_example_validates_and_plans_with_nothing_left_unrendered(self):
        a = self.action()
        self.assertEqual(okt.validate_action(a, None, dt.date(2026, 10, 1)), ([], []))
        plan = okt.plan_action(a, a.spec["example"])
        self.assertEqual(plan["target_repo"], "globex/platform")
        self.assertNotIn("{{", plan["branch"] + plan["title"] + plan["body"] + plan["edits"][0]["content"])
        # The free text reaches the PR body fenced, never as markdown of its own.
        self.assertIn("~~~text\n" + a.spec["example"]["reason"] + "\n~~~", plan["body"])
        # Every input a file receives has a pattern or an enum (docs/ACTIONS.md).
        props = a.spec["inputs"]["properties"]
        for name, p in props.items():
            if p["type"] == "string" and name != "reason":
                self.assertIn("pattern", p, name)
            if p["type"] == "array":
                self.assertIn("enum", p["items"], name)

    def test_the_entry_lands_in_the_map_with_defaults_and_values_rendered_as_hcl(self):
        a = self.action()
        props = a.spec["inputs"]["properties"]
        enum = props["regions"]["items"]["enum"]
        values = dict(a.spec["example"], regions=enum[1:], display_name="Shop's page")
        plan = okt.plan_action(a, values)
        (ed,) = plan["edits"]
        self.assertEqual((ed["path"], ed["map"], ed["key"]), (self.edit()["path"], self.edit()["map"], values["slug"]))
        before = (FIXTURES / self.TARGET).read_text()
        out = okt.insert_map_entry(before, ed["map"], ed["key"], ed["content"])
        self.assertTrue(out.startswith(before.rsplit(f"{ed['map']} = {{}}", 1)[0]), "the file's head is kept")
        tail = out.split(f"\n{ed['map']} = {{\n", 1)[1]
        self.assertTrue(tail.startswith(f"  {values['slug']} = {{\n"), tail)
        self.assertTrue(tail.endswith("  }\n}\n"), tail)
        self.assertIn(json.dumps(enum[1:]), tail)  # an enum list, as HCL
        self.assertIn(f"every = {props['interval_minutes']['default']}", tail)  # a default filled in
        self.assertIn('= "Shop\'s page"\n', tail)  # a string, quoted as HCL
        with self.assertRaises(okt.InputError):  # the same key twice
            okt.insert_map_entry(out, ed["map"], ed["key"], ed["content"])

    def test_every_pattern_and_enum_and_bound_rejects_what_it_should(self):
        a = self.action()
        ex = a.spec["example"]
        for bad in ({"slug": "Shop"}, {"slug": "x"}, {"service": "evil/shop"}, {"health_url": "http://x.test/"},
                    {"health_url": "https://x.test/$(id)"}, {"interval_minutes": 61}, {"interval_minutes": 0},
                    {"regions": ["west"]}, {"regions": ["north", "north"]}, {"display_name": 'x" ${evil}'},
                    {"reason": "short"}, {"unknown": "x"}):
            with self.subTest(bad=bad), self.assertRaises(okt.InputError):
                okt.plan_action(a, dict(ex, **bad))


if __name__ == "__main__":
    unittest.main()
