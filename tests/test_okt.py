import contextlib
import datetime as dt
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
import okt_lib as okt  # noqa: E402
from okt_lib import core as okt_core  # noqa: E402
from orgconf import globex_config, write_org  # noqa: E402


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text).lstrip())


def node(title, summary, extra=""):
    return f"---\nkind: node\ntitle: {title}\nsummary: {summary}\nowners: [\"@o\"]\n{extra}---\n{title} body.\n"


def unit(kind, title, inherit, when="", review_by="2099-01-01", body="Body."):
    w = f"when: {when}\n" if when else ""
    return (f"---\nkind: {kind}\ntitle: {title}\nsummary: {title} summary\ninherit: {inherit}\n{w}"
            f"owners: [\"@o\"]\nreview_by: {review_by}\n---\n{body}\n")


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        t = self.root / "tree"
        write(t, "NODE.md", node("Org", "root"))
        write(t, "rules.md", unit("rule", "Org rules", "always", body="ROOT-ALWAYS"))
        write(t, "glossary.md", unit("glossary", "Glossary", "on-demand", "[term]", body="GLOSSARY-BODY"))
        write(t, "platform/NODE.md", node("Platform", "shared"))
        write(t, "platform/cp/NODE.md", node("CP", "control plane", "repos: [acme/cp]\n"))
        write(t, "platform/cp/request.md",
              unit("contract", "Request a project", "on-demand", "[new project, \"path:infra/**\"]", body="CONTRACT-BODY"))
        write(t, "platform/cp/internal.md", unit("guide", "CP internals", "on-demand", "[tfstate]", body="INTERNAL-BODY"))
        write(t, "products/NODE.md", node("Products", "products", "related: [platform/cp]\n"))
        write(t, "products/app/NODE.md", node("App", "the app", "repos:\n  - acme/app-web\n  - Acme/App-API\n"))
        write(t, "products/app/always.md", unit("rule", "App rule", "always", body="APP-ALWAYS"))
        write(t, "products/_draft/NODE.md", node("Draft", "ignored"))
        write_org(self.root)
        self._saved = okt_core.set_root(self.root)

    def tearDown(self):
        okt_core.set_root(self._saved)
        self.tmp.cleanup()

    def run_okt(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = okt.main(list(argv))
        return code, buf.getvalue()


class ParseTest(unittest.TestCase):
    def test_frontmatter_subset(self):
        meta, body = okt.parse_frontmatter(
            '---\na: plain\nb: [x, "y, z", \'w\']\nc:\n  - one\n  - "two"\nd: "# kept"\n---\n\nBody\n')
        self.assertEqual(meta, {"a": "plain", "b": ["x", "y, z", "w"], "c": ["one", "two"], "d": "# kept"})
        self.assertEqual(body, "Body\n")

    def test_no_frontmatter(self):
        self.assertEqual(okt.parse_frontmatter("hello"), ({}, "hello"))

    def test_unterminated(self):
        with self.assertRaises(ValueError):
            okt.parse_frontmatter("---\na: b\n")

    def test_repo_from_url(self):
        for url in ("https://github.com/Globex/infra.git",
                    "git@github.com:globex/infra.git",
                    "http://local_proxy@127.0.0.1:1234/git/globex/infra",
                    "https://github.com/globex/infra/"):
            self.assertEqual(okt.repo_from_url(url), "globex/infra", url)
        self.assertIsNone(okt.repo_from_url(""))


class ContextTest(TreeCase):
    def test_session_start_is_an_index_of_inherited_rules(self):
        """No task: who the repo is and each inherited always rule as one line, root first. No bodies."""
        _, out = self.run_okt("context", "--repo", "acme/app-api")
        self.assertIn("node `products/app`", out)
        self.assertIn("Org > Products > App", out)
        self.assertLess(out.index("- `rules`: Org rules summary"), out.index("- `products/app/always`: App rule summary"))
        self.assertIn("okt ask", out)
        for body in ("ROOT-ALWAYS", "APP-ALWAYS", "Org body.", "GLOSSARY-BODY"):
            self.assertNotIn(body, out)
        self.assertNotIn("`glossary`", out)  # no catalog at session start
        self.assertLess(len(out), 700)
        self.assertIn("ROOT-ALWAYS", self.run_okt("get", "rules")[1])  # the body is one call away

    def test_catalog_lists_what_the_repo_can_use(self):
        _, out = self.run_okt("catalog", "--repo", "acme/app-web")
        self.assertIn("`glossary` [glossary]", out)
        self.assertIn("`rules` [rule]: Org rules summary [always]", out)
        self.assertNotIn("GLOSSARY-BODY", out)

    def test_related_contracts_only(self):
        _, out = self.run_okt("catalog", "--repo", "acme/app-web")
        self.assertIn("`platform/cp/request` [contract]", out)
        self.assertIn("`platform/cp` [related node]", out)
        self.assertNotIn("platform/cp/internal", out)

    def test_answer_carries_no_inherited_bodies(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "We need a NEW PROJECT for staging")
        self.assertIn("CONTRACT-BODY", out)
        for paid_at_start in ("ROOT-ALWAYS", "APP-ALWAYS", "Org body."):
            self.assertNotIn(paid_at_start, out)

    def test_brief_is_shown_in_place_of_the_body(self):
        write(self.root / "tree", "platform/cp/request.md",
              "---\nkind: contract\ntitle: Request a project\nsummary: s\nbrief: THE-BRIEF in one line.\n"
              "inherit: on-demand\nwhen: [new project]\nowners: [x]\nreview_by: 2099-01-01\n---\nCONTRACT-BODY\n")
        _, out = self.run_okt("ask", "need", "a", "new", "project", "--repo", "acme/app-web")
        self.assertIn("THE-BRIEF in one line.", out)
        self.assertIn("Full text: `okt get platform/cp/request`", out)
        self.assertNotIn("CONTRACT-BODY", out)
        self.assertIn("CONTRACT-BODY", self.run_okt("get", "platform/cp/request")[1])

    def test_long_body_without_brief_answers_with_its_best_section(self):
        body = ("Intro line.\n\n## Billing and budgets\n" + "Money talk. " * 60 +
                "\n\n## State bucket\nSTATE-SECTION: the bucket is acme-x-state.\n\n## Folders\n" + "Folder talk. " * 60)
        write(self.root / "tree", "platform/cp/request.md",
              unit("contract", "Request a project", "on-demand", "[terraform]", body=body))
        _, out = self.run_okt("ask", "where", "does", "terraform", "state", "bucket", "live", "--repo", "acme/app-web")
        self.assertIn("STATE-SECTION", out)
        self.assertNotIn("Money talk", out)
        self.assertNotIn("Folder talk", out)
        self.assertIn("Other sections: Billing and budgets; Folders.", out)

    def test_only_the_best_two_matches_are_shown_in_full(self):
        for i in range(4):
            write(self.root / "tree", f"g{i}.md", unit("guide", f"Guide {i}", "on-demand", "[widget]", body=f"GUIDE-BODY-{i}"))
        _, out = self.run_okt("ask", "widget", "--repo", "acme/app-web")
        self.assertEqual(sum(f"GUIDE-BODY-{i}" in out for i in range(4)), 2)
        self.assertEqual(sum(f"- `g{i}` [guide]" in out for i in range(4)), 2)

    def test_search_fallback_needs_most_of_the_words_and_says_when_nothing_matches(self):
        _, out = self.run_okt("ask", "how", "do", "I", "add", "a", "cron", "job", "--repo", "acme/app-web")
        self.assertIn("Nothing in the org graph matches", out)
        self.assertLess(len(out), 400)
        _, out = self.run_okt("ask", "cp", "internals", "--repo", "acme/app-web")
        self.assertIn("`platform/cp/internal` [guide]", out)
        self.assertIn("(search match)", out)
        # Another node's internal guide is only ever a pointer, even when asked about directly.
        self.assertNotIn("INTERNAL-BODY", out)

    def test_task_trigger_inlines(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "We need a NEW PROJECT for staging")
        self.assertIn("CONTRACT-BODY", out)
        self.assertIn("matched new project", out)

    def test_trigger_matches_plural(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "we need two new projects")
        self.assertIn("CONTRACT-BODY", out)

    def test_trigger_is_word_bounded(self):
        # "term" must not match inside a longer word; the plural "terms" is meant to match.
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "determine the termination")
        self.assertNotIn("GLOSSARY-BODY", out)
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "define the terms")
        self.assertIn("GLOSSARY-BODY", out)

    def test_path_trigger_inlines(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--path", "infra/main.tf")
        self.assertIn("CONTRACT-BODY", out)

    def test_a_rare_word_only_counts_when_it_names_the_entry(self):
        write(self.root / "tree", "deep.md", unit("guide", "Deep guide", "on-demand", "[deepguide]",
                                                  body="Somewhere in here the word quokka appears once."))
        write(self.root / "tree", "named.md", unit("guide", "Quokka handbook", "on-demand", "[handbookx]", body="Text."))
        _, out = self.run_okt("ask", "a", "long", "task", "about", "layout", "colours", "and", "the", "quokka",
                              "mascot", "--repo", "acme/app-web")
        self.assertIn("- `named` [guide]", out)   # the rare word is in its title
        self.assertNotIn("`deep`", out)           # the rare word is only somewhere in its body

    def test_sibling_always_not_inherited(self):
        _, out = self.run_okt("context", "--repo", "acme/cp")
        self.assertNotIn("products/app/always", out)
        self.assertIn("- `rules`: Org rules summary", out)

    def test_unregistered_repo_gets_root(self):
        code, out = self.run_okt("context", "--repo", "acme/unknown")
        self.assertEqual(code, 0)
        self.assertIn("Not registered", out)
        self.assertIn("- `rules`: Org rules summary", out)
        self.assertNotIn("products/app/always", out)

    def test_matched_item_that_does_not_fit_is_listed_not_dropped(self):
        write(self.root / "tree", "platform/cp/request.md",
              unit("contract", "Request a project", "on-demand", "[new project]", body="CONTRACT-BODY " + "x" * 3000))
        cut_somewhere = False
        for budget in range(400, 4000, 25):
            _, out = self.run_okt("context", "--repo", "acme/app-web", "--task", "new project", "--budget", str(budget))
            if "truncated" in out:
                continue  # the catalog itself was cut, which the output says
            shown = "CONTRACT-BODY" in out
            listed = "`platform/cp/request` [contract]" in out
            self.assertTrue(shown or listed, f"budget {budget}: matched contract neither shown nor listed")
            if listed and not shown:
                cut_somewhere = True
                self.assertIn("(applies here but did not fit: `okt get platform/cp/request`)", out)
        self.assertTrue(cut_somewhere, "no budget exercised the overflow path")

    def test_budget_caps_output(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--budget", "600")
        self.assertLessEqual(len(out), 700)

    def test_underscore_dirs_ignored(self):
        _, out = self.run_okt("tree")
        self.assertNotIn("Draft", out)


class CommandTest(TreeCase):
    def test_get_where_search(self):
        self.assertIn("CONTRACT-BODY", self.run_okt("get", "platform/cp/request")[1])
        self.assertEqual(self.run_okt("where", "acme/cp")[1].strip(), "platform/cp")
        self.assertEqual(self.run_okt("where", "acme/nope")[0], 1)
        code, out = self.run_okt("search", "project")
        self.assertEqual(code, 0)
        self.assertIn("platform/cp/request", out)

    def test_queries_need_no_written_outputs(self):
        self.assertFalse(okt_core.GRAPH.exists())
        self.assertEqual(self.run_okt("build", "--check")[0], 0)  # the sources build; nothing has to be written
        self.assertFalse(okt_core.GRAPH.exists())
        self.assertIn("platform/cp/request", self.run_okt("search", "project")[1])
        self.assertEqual(self.run_okt("build")[0], 0)  # writes them, to inspect
        self.assertTrue(okt_core.GRAPH.exists() and okt_core.INDEX.exists())


class ValidateTest(TreeCase):
    def test_clean_tree(self):
        errors, warnings = okt.validate(dt.date(2026, 1, 1))
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_duplicate_repo_binding(self):
        write(self.root / "tree", "products/other/NODE.md", node("Other", "x", "repos: [ACME/cp]\n"))
        errors, _ = okt.validate(dt.date(2026, 1, 1))
        self.assertTrue(any("already bound" in e for e in errors), errors)

    def test_missing_fields_and_bad_kind(self):
        write(self.root / "tree", "bad.md", "---\nkind: memo\ntitle: Bad\n---\nx\n")
        errors, _ = okt.validate(dt.date(2026, 1, 1))
        self.assertTrue(any("missing `summary`" in e for e in errors), errors)
        self.assertTrue(any("unknown kind 'memo'" in e for e in errors), errors)

    def test_stale_review_by_and_missing_when_warn(self):
        write(self.root / "tree", "old.md", unit("guide", "Old", "on-demand", review_by="2020-01-01"))
        errors, warnings = okt.validate(dt.date(2026, 1, 1))
        self.assertEqual(errors, [])
        self.assertTrue(any("has passed" in w for w in warnings), warnings)
        self.assertTrue(any("no `when`" in w for w in warnings), warnings)
        self.assertEqual(self.run_okt("validate")[0], 0)
        self.assertEqual(self.run_okt("validate", "--strict")[0], 1)

    def test_broken_related_and_link(self):
        write(self.root / "tree", "products/x/NODE.md", node("X", "x", "related: [platform/nope]\n"))
        write(self.root / "tree", "linky.md", unit("guide", "L", "on-demand", "[l]", body="[a](missing.md) [b](https://e.com)"))
        errors, _ = okt.validate(dt.date(2026, 1, 1))
        self.assertTrue(any("related `platform/nope`" in e for e in errors), errors)
        self.assertTrue(any("broken link missing.md" in e for e in errors), errors)

    def test_missing_node_file(self):
        (self.root / "tree" / "orphan").mkdir()
        errors, _ = okt.validate(dt.date(2026, 1, 1))
        self.assertTrue(any("no NODE.md" in e for e in errors), errors)


class EdgeCaseTest(TreeCase):
    def test_hash_in_value_is_kept(self):
        meta, _ = okt.parse_frontmatter("---\nsummary: Tracked in issue #42 upstream\n# a comment line\n---\n")
        self.assertEqual(meta, {"summary": "Tracked in issue #42 upstream"})

    def test_empty_frontmatter_and_dash_lines(self):
        self.assertEqual(okt.parse_frontmatter("---\n---\nbody\n"), ({}, "body\n"))
        meta, body = okt.parse_frontmatter("---\na: b\n---\nx\n---not-end\n")
        self.assertEqual(meta, {"a": "b"})
        self.assertEqual(body, "x\n---not-end\n")

    def test_tiny_budget_keeps_header_and_lists_dropped_nodes(self):
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--budget", "700")
        self.assertTrue(out.startswith("# Org context: acme/app-web"))
        _, out = self.run_okt("context", "--repo", "acme/app-web", "--budget", "100000")
        self.assertNotIn("not shown", out)

    def test_okt_home_does_not_redirect_the_tree(self):
        """The engine reads the content repo that holds it; OKT_HOME, naming another tree, changes nothing."""
        content = self.root / "content"
        shutil.copytree(HERE.parent / "tools", content / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        write(content / "tree", "NODE.md", node("Org", "root"))
        write(content / "tree", "platform/NODE.md", node("Platform", "shared"))
        write(content / "tree", "platform/infra/NODE.md", node("CP", "cp", "repos: [acme/infra]\n"))
        write_org(content)
        env = {k: v for k, v in os.environ.items() if k != "OKT_ROOT"}
        env["OKT_HOME"] = str(self.root)  # its tree binds no such repo
        out = subprocess.run([sys.executable, str(content / "tools" / "okt"), "where", "acme/infra"],
                             env=env, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "platform/infra", out.stderr)

    def test_detect_repo_from_origin(self):
        repo = self.root / "work"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:Acme/App-API.git"], check=True)
        self.assertEqual(okt.detect_repo(str(repo)), "acme/app-api")
        self.assertIsNone(okt.detect_repo(str(self.root)))


HOOK = HERE.parent / "templates" / "consumer" / ".agents" / "hooks" / "org-context.sh"


class HookTest(unittest.TestCase):
    """Runs the consumer SessionStart hook against throwaway repos."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
        # A tree checkout: this engine's tools/, a small tree and an org config like a real org's, committed, with
        # the content repo's origin URL.
        self.src = self.base / "src" / "org-knowledge-tree"
        shutil.copytree(HERE.parent / "tools", self.src / "tools", ignore=shutil.ignore_patterns("__pycache__"))
        write(self.src / "tree", "NODE.md", node("Org", "root"))
        write(self.src / "tree", "platform/NODE.md", node("Platform", "shared"))
        write(self.src / "tree", "platform/infra/NODE.md",
              node("Org infrastructure", "projects and folders", "repos: [globex/infra]\n"))
        write_org(self.src, globex_config())
        subprocess.run([*git, "init", "-q", str(self.src)], check=True)
        subprocess.run([*git, "-C", str(self.src), "add", "-A"], check=True)
        subprocess.run([*git, "-C", str(self.src), "commit", "-qm", "t"], check=True)
        subprocess.run(["git", "-C", str(self.src), "remote", "add", "origin",
                        "https://github.com/globex/org-knowledge-tree"], check=True)
        # The kit's hook as `okt consumer render` writes it into a repo, from the tree's org config.
        from okt_lib import consumer, org as okt_org
        self.hook_file = self.base / "org-context.sh"
        self.hook_file.write_text(consumer.render(HOOK.read_text(), okt_org.load(self.src)))
        # A consumer repo registered in the tree.
        self.proj = self.base / "work" / "infra"
        self.proj.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        subprocess.run(["git", "-C", str(self.proj), "remote", "add", "origin",
                        "https://github.com/globex/infra.git"], check=True)
        self.env_file = self.base / "env"
        self.env = {k: v for k, v in os.environ.items() if k not in ("OKT_HOME", "OKT_URL")}
        self.env.update(HOME=str(self.base / "home"), XDG_CACHE_HOME=str(self.base / "cache"),
                        CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_ENV_FILE=str(self.env_file))

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, **env):
        r = subprocess.run(["bash", str(self.hook_file)], env={**self.env, **env}, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_explicit_okt_home(self):
        out = self.hook(OKT_HOME=str(self.src))
        self.assertIn("node `platform/infra`", out)
        self.assertIn(f'OKT_HOME="{self.src}"', self.env_file.read_text())

    def test_sibling_checkout(self):
        sib = self.proj.parent / "org-knowledge-tree"
        shutil.copytree(self.src, sib, symlinks=True)
        self.assertIn("node `platform/infra`", self.hook())

    def test_sibling_with_other_origin_is_ignored(self):
        sib = self.proj.parent / "org-knowledge-tree"
        shutil.copytree(self.src, sib, symlinks=True)
        subprocess.run(["git", "-C", str(sib), "remote", "set-url", "origin", "https://example.com/evil/repo"], check=True)
        self.assertIn("Org context unavailable", self.hook(OKT_URL=str(self.base / "nowhere")))

    def test_clones_into_cache(self):
        out = self.hook(OKT_URL=str(self.src))
        self.assertIn("node `platform/infra`", out)
        cache = self.base / "cache" / "okt" / "globex" / "tree"
        self.assertTrue((cache / "tools" / "okt").exists())
        self.assertIn("node `platform/infra`", self.hook(OKT_URL=str(self.src)))  # warm cache

    def other_repo(self, name, origin=None, manifest=False):
        d = self.base / "work" / name
        d.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        if origin:
            subprocess.run(["git", "-C", str(d), "remote", "add", "origin", origin], check=True)
        if manifest:
            (d / ".globex").mkdir()
        return d

    def test_silent_outside_the_org(self):
        for name, origin in (("dotfiles", "git@github.com:someone/dotfiles.git"),
                             ("fork", "https://github.com/someone/globex.git"),
                             ("scratch", None)):
            d = self.other_repo(name, origin)
            self.assertEqual(self.hook(OKT_HOME=str(self.src), CLAUDE_PROJECT_DIR=str(d)), "", name)
        self.assertFalse(self.env_file.exists())  # nothing exported for repos outside the org

    def test_speaks_for_org_repos_by_ssh_origin_or_manifest_folder(self):
        ssh = self.other_repo("api", "git@github.com:globex/acme-api.git")
        self.assertIn("# Org context: globex/acme-api", self.hook(OKT_HOME=str(self.src), CLAUDE_PROJECT_DIR=str(ssh)))
        local = self.other_repo("web", None, manifest=True)
        self.assertIn("# Org context:", self.hook(OKT_HOME=str(self.src), CLAUDE_PROJECT_DIR=str(local)))
        other_org = self.other_repo("theirs", "https://github.com/acme/thing")
        self.assertIn("# Org context: acme/thing",
                      self.hook(OKT_HOME=str(self.src), CLAUDE_PROJECT_DIR=str(other_org), OKT_ORG="acme"))

    def test_unreachable_degrades_to_one_line(self):
        out = self.hook(OKT_URL=str(self.base / "nowhere"))
        self.assertTrue(out.startswith("Org context unavailable"))
        self.assertEqual(out.count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
