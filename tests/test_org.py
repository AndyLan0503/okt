"""v2: manifests, sync, the compiled graph, graph queries, MCP, and local mode, against a fixture org of git repos."""
import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orgconf import no_cli, working_tree_as_merged, write_org
from test_okt import HERE, okt, okt_core, write

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
NOW = "2026-10-01T12:00:00+00:00"
TODAY = dt.date(2026, 10, 3)

ACTION = {
    "title": "New project", "summary": "Create a project in the provider repo.", "status": "active",
    "when": ["new project"], "owners": ["@o"], "review_by": "2099-01-01", "allowed_paths": ["projects/*.tf"],
    "inputs": {"type": "object", "additionalProperties": False, "required": ["name"],
               "properties": {"name": {"type": "string", "pattern": "^[a-z][a-z0-9-]{2,20}$"}}},
    "output": {"branch": "feat/{{name}}", "title": "feat: {{name}}",
               "files": [{"path": "projects/{{name}}.tf", "template": "p.tf.tmpl"}]},
    "example": {"name": "alpha"},
}


def contract(title, when="[]", body="Body."):
    return (f"---\nkind: contract\ntitle: {title}\nsummary: {title} summary\nwhen: {when}\n"
            f"owners: [\"@o\"]\nreview_by: 2099-01-01\n---\n{body}\n")


def git_repo(path: Path, files: dict, origin: str | None = None, commit: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run([*GIT, "init", "-q", str(path)], check=True)
    for rel_path, content in files.items():
        p = path / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, tuple) and content[0] == "symlink":
            p.symlink_to(content[1])
        else:
            p.write_text(content)
    if commit and files:
        subprocess.run([*GIT, "-C", str(path), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(path), "commit", "-qm", "c"], check=True)
    if origin:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def sha(path: Path) -> str:
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


class OrgCase(unittest.TestCase):
    """A knowledge tree plus checkouts of an org's repos, synced with --from-dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        # Session state, the registry and what install-local installs: keep them out of the real home.
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.base / "cache"),
                                             "XDG_CONFIG_HOME": str(self.base / "config"),
                                             "XDG_DATA_HOME": str(self.base / "data")})
        cache.start()
        self.addCleanup(cache.stop)
        self.root = self.base / "tree-repo"
        t = self.root / "tree"
        node = lambda title, extra="": f"---\nkind: node\ntitle: {title}\nsummary: {title} node\nowners: [\"@o\"]\n{extra}---\n{title} body.\n"
        write(t, "NODE.md", node("Org", "related: [platform/cp]\n"))
        write(t, "platform/NODE.md", node("Platform"))
        write(t, "platform/cp/NODE.md", node("CP", "repos: [acme/cp]\n"))
        write(t, "products/NODE.md", node("Products"))
        write(t, "products/app/NODE.md", node("App", "repos: [acme/app, acme/web]\n"))
        write_org(self.root)
        self._saved = okt_core.set_root(self.root)
        self.repos = self.base / "repos"
        self.cp = git_repo(self.repos / "cp", {
            ".acme/repo.yaml": "schema: 1\nsummary: The control plane for projects and folders.\nowners: [\"@o\"]\n"
                                 "node: platform/cp\naliases: [project factory]\n"
                                 "provides:\n  - contracts/req.md\n  - actions/new-proj\n",
            ".acme/contracts/req.md": contract("Requesting projects", "[gcp project]", "REQ-BODY: open a PR to cp."),
            ".acme/actions/new-proj/action.json": json.dumps(ACTION),
            ".acme/actions/new-proj/p.tf.tmpl": 'resource "x" "{{name|snake}}" {}\n',
            ".acme/notes.md": "private notes, not published\n",
            "main.tf": "# code\n",
        }, "https://github.com/acme/cp")
        self.app = git_repo(self.repos / "app", {
            ".acme/repo.yaml": "schema: 1\nsummary: The app API service.\nowners: [\"@o\"]\nnode: products/app\n"
                                 "provides: [contracts/api.md]\nconsumes: [\"@cp/new-proj\", \"@cp/req\"]\n",
            ".acme/contracts/api.md": contract("App API", "[app api, orders endpoint]", "API-BODY: GET /orders."),
        }, "https://github.com/acme/app")
        self.web = git_repo(self.repos / "web", {
            ".acme/repo.yaml": "schema: 1\nsummary: The web front end.\nowners: [\"@o\"]\nnode: products/app\n"
                                 "consumes: [\"@app/api\"]\n",
        }, "https://github.com/acme/web")
        self.legacy = git_repo(self.repos / "legacy", {
            "README.md": "# Legacy\n\n[![ci](x)](y)\n\nOld billing scripts that email [invoices](http://x) monthly.\n",
        }, "https://github.com/acme/legacy")
        self.repos_file = self.base / "repos.txt"
        self.repos_file.write_text("acme/cp\nacme/app\nacme/web\nacme/legacy  # unmanaged\n")

    def tearDown(self):
        okt_core.set_root(self._saved)
        self.tmp.cleanup()

    def okt(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = okt.main(list(argv))
        return code, out.getvalue()

    def sync(self, *extra, now=NOW):
        return self.okt("sync", "--repos-file", str(self.repos_file), "--from-dir", str(self.repos), "--now", now, *extra)

    def sync_today(self):
        """Doctor compares the sync time to the real clock, so its tests sync now."""
        return self.sync(now=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat())

    def build(self):
        return okt.build(TODAY)


class ManifestTest(OrgCase):
    def test_valid_publication(self):
        pub = okt.load_published(self.cp / ".acme", "acme/cp", TODAY)
        self.assertEqual(pub.errors, [])
        self.assertEqual([c.id for c in pub.contracts], ["@cp/req"])
        self.assertEqual([a.id for a in pub.actions], ["@cp/new-proj"])
        self.assertEqual(pub.actions[0].target_repo, "acme/cp")
        self.assertEqual(pub.files, ["actions/new-proj/action.json", "actions/new-proj/p.tf.tmpl",
                                     "contracts/req.md", "repo.yaml"])

    def test_errors_and_warnings(self):
        d = self.base / "bad"
        write(d, "repo.yaml", "schema: 2\nsummary:\nprovides: [../x.md, contracts/missing.md, other/thing]\n"
                              "consumes: [\"not an id!\"]\ncolour: blue\n")
        pub = okt.load_published(d, "acme/bad", TODAY)
        msgs = "\n".join(pub.errors)
        for part in ("schema must be 1", "`summary` is required", "inside .acme/", "does not exist",
                     "contracts/<name>.md or actions/<name>", "is not an id"):
            self.assertIn(part, msgs)
        self.assertTrue(any("unknown field `colour`" in w for w in pub.warnings))

    def test_action_may_only_target_its_own_repo(self):
        spec = dict(ACTION, target_repo="acme/other")
        (self.cp / ".acme/actions/new-proj/action.json").write_text(json.dumps(spec))
        pub = okt.load_published(self.cp / ".acme", "acme/cp", TODAY)
        self.assertTrue(any("publishes actions only for itself" in e for e in pub.errors), pub.errors)

    def test_symlinked_provides_rejected(self):
        d = self.base / "sym"
        write(d, "repo.yaml", "schema: 1\nsummary: s\nprovides: [contracts/x.md]\n")
        (d / "contracts").symlink_to(self.cp / ".acme/contracts")
        pub = okt.load_published(d, "acme/sym", TODAY)
        self.assertTrue(any("no symlinks" in e for e in pub.errors), pub.errors)

    def test_readme_summary(self):
        text = "# Title\n\n[![b](x)](y)\n\n```\ncode\n```\n\nDoes **useful** [things](http://x)\nfor people.\n"
        self.assertEqual(okt.readme_summary(text), "Does useful things for people.")
        self.assertTrue(okt.readme_summary("word " * 200).endswith("…"))

    def test_init_and_check(self):
        repo = git_repo(self.base / "fresh", {"README.md": "# Fresh\n\nA fresh service.\n"}, "https://github.com/acme/fresh")
        code, out = self.okt("manifest", "check", "--dir", str(repo))
        self.assertEqual(code, 0)
        self.assertIn("unmanaged", out)
        self.assertEqual(self.okt("manifest", "init", "--dir", str(repo))[0], 0)
        self.assertIn('summary: "A fresh service."', (repo / ".acme/repo.yaml").read_text())
        self.assertEqual(self.okt("manifest", "init", "--dir", str(repo))[0], 1)
        code, out = self.okt("manifest", "check", "--dir", str(repo))
        self.assertEqual(code, 0, out)
        (repo / ".acme/repo.yaml").write_text("schema: 1\nsummary: s\nowners: [x]\nnode: nowhere\n"
                                                "consumes: [\"@ghost/thing\"]\n")
        code, out = self.okt("manifest", "check", "--dir", str(repo))
        self.assertEqual(code, 1)
        self.assertIn("node `nowhere` does not exist", out)
        self.assertIn("consumes `@ghost/thing` is not in the knowledge tree's graph", out)


class SyncTest(OrgCase):
    def test_statuses_and_published_files_only(self):
        git_repo(self.repos / "empty", {}, "https://github.com/acme/empty")
        self.repos_file.write_text(self.repos_file.read_text() + "acme/empty\nacme/ghost\n")
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        status = {d.name: json.loads((d / "_sync.json").read_text())["status"]
                  for d in okt_core.CATALOG.iterdir()}
        self.assertEqual(status, {"cp": "managed", "app": "managed", "web": "managed", "legacy": "unmanaged",
                                  "empty": "empty", "ghost": "unreachable"})
        cp = okt_core.CATALOG / "cp"
        self.assertEqual(sorted(str(p.relative_to(cp)) for p in cp.rglob("*") if p.is_file()),
                         ["_sync.json", "actions/new-proj/action.json", "actions/new-proj/p.tf.tmpl",
                          "contracts/req.md", "repo.yaml"])
        rec = json.loads((cp / "_sync.json").read_text())
        self.assertEqual((rec["sha"], rec["synced_at"], rec["repo"]), (sha(self.cp), NOW, "acme/cp"))
        self.assertIn('summary: "Old billing scripts that email invoices monthly."',
                      (okt_core.CATALOG / "legacy/repo.yaml").read_text())

    def test_sync_is_deterministic(self):
        self.sync()
        first = {p: p.read_bytes() for p in okt_core.CATALOG.rglob("*") if p.is_file()}
        self.sync()
        self.assertEqual(first, {p: p.read_bytes() for p in okt_core.CATALOG.rglob("*") if p.is_file()})

    def test_invalid_keeps_last_good_copy(self):
        self.sync()
        good = sha(self.cp)
        (self.cp / ".acme/repo.yaml").write_text("schema: 1\nprovides: [contracts/req.md]\n")
        subprocess.run([*GIT, "-C", str(self.cp), "commit", "-qam", "break"], check=True)
        _code, out = self.sync()
        self.assertIn("invalid", out)
        rec = json.loads((okt_core.CATALOG / "cp/_sync.json").read_text())
        self.assertEqual(rec["status"], "invalid")
        self.assertEqual(rec["last_good"]["sha"], good)
        self.assertIn("summary", rec["error"])
        self.assertTrue((okt_core.CATALOG / "cp/actions/new-proj/action.json").exists())
        _g, _e, warnings, _i = self.build()
        self.assertTrue(any("serving last good copy" in w for w in warnings), warnings)

    def test_symlink_in_the_manifest_dir_is_invalid(self):
        (self.web / ".acme/link.md").symlink_to("/etc/hostname")
        subprocess.run([*GIT, "-C", str(self.web), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(self.web), "commit", "-qm", "link"], check=True)
        _code, out = self.sync()
        self.assertIn("invalid", out)
        self.assertIn("symlinks", json.loads((okt_core.CATALOG / "web/_sync.json").read_text())["error"])

    def test_hostile_repo_names_are_refused_before_anything_is_written(self):
        for bad in ("acme/..", "acme/.", "../etc", "acme/.git", "acme/a/b", "acme/cp\nacme2/cp"):
            self.repos_file.write_text(bad + "\n")
            code, out = self.sync()
            self.assertEqual(code, 1, bad)
            self.assertIn("okt sync:", out)
            self.assertTrue((self.root / "tree").exists())
            self.assertFalse(okt_core.CATALOG.exists(), bad)

    def test_removed_repos_are_dropped(self):
        self.sync()
        self.repos_file.write_text("acme/cp\nacme/app\n")
        _code, out = self.sync("--prune")
        self.assertIn("removed     web", out)
        self.assertFalse((okt_core.CATALOG / "web").exists())

    def test_fetch_clones_then_updates(self):
        remote = self.base / "remote"
        git_repo(remote / "acme" / "solo", {".acme/repo.yaml": "schema: 1\nsummary: Version one.\n"})
        args = ("sync", "--repos-file", str(self.write_list("acme/solo")), "--git-base", str(remote),
                "--cache", str(self.base / "cache"), "--now", NOW)
        self.assertEqual(self.okt(*args)[0], 0)
        self.assertIn("Version one.", (okt_core.CATALOG / "solo/repo.yaml").read_text())
        (remote / "acme/solo/.acme/repo.yaml").write_text("schema: 1\nsummary: Version two.\n")
        subprocess.run([*GIT, "-C", str(remote / "acme/solo"), "commit", "-qam", "v2"], check=True)
        self.assertEqual(self.okt(*args)[0], 0)
        self.assertIn("Version two.", (okt_core.CATALOG / "solo/repo.yaml").read_text())

    def test_empty_remote_stays_empty_on_every_sync_then_becomes_real(self):
        remote = self.base / "remote"
        solo = git_repo(remote / "acme" / "solo", {})
        args = ("sync", "--repos-file", str(self.write_list("acme/solo")), "--git-base", str(remote),
                "--cache", str(self.base / "cache"), "--now", NOW)
        for _ in range(3):  # the first run clones, later runs update the cached clone
            code, out = self.okt(*args)
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads((okt_core.CATALOG / "solo/_sync.json").read_text())["status"], "empty", out)
        (solo / "README.md").write_text("# Solo\n\nNow it has a first commit.\n")
        subprocess.run([*GIT, "-C", str(solo), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(solo), "commit", "-qm", "first"], check=True)
        self.okt(*args)
        rec = json.loads((okt_core.CATALOG / "solo/_sync.json").read_text())
        self.assertEqual((rec["status"], rec["sha"]), ("unmanaged", sha(solo)))

    def test_clone_base_follows_this_checkouts_origin(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        cases = {"git@github.com:globex/org-knowledge-tree.git": "git@github.com:",
                 "https://github.com/globex/org-knowledge-tree": "https://github.com/",
                 "ssh://git@github.com/globex/org-knowledge-tree.git": "ssh://git@github.com/",
                 "/srv/git/acme/tree-repo/": "/srv/git/"}
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", "x"], check=True)
        for origin, base in cases.items():
            subprocess.run(["git", "-C", str(self.root), "remote", "set-url", "origin", origin], check=True)
            self.assertEqual(okt.default_git_base(), base, origin)
        self.assertEqual(okt.repo_url("git@github.com:", "acme/x"), "git@github.com:acme/x")
        self.assertEqual(okt.repo_url("https://github.com", "acme/x"), "https://github.com/acme/x")

    def test_sync_without_git_base_clones_from_where_the_tree_came_from(self):
        remote = self.base / "remote"
        git_repo(remote / "acme" / "solo", {".acme/repo.yaml": "schema: 1\nsummary: From the same remote.\n"})
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", str(remote / "acme" / "tree-repo")],
                       check=True)
        code, out = self.okt("sync", "--repos-file", str(self.write_list("acme/solo")),
                             "--cache", str(self.base / "cache"), "--now", NOW)
        self.assertEqual(code, 0, out)
        self.assertIn("From the same remote.", (okt_core.CATALOG / "solo/repo.yaml").read_text())

    def test_all_unreachable_is_a_failure_that_keeps_the_catalog(self):
        self.sync()
        before = (okt_core.CATALOG / "cp/repo.yaml").read_text()
        code, out = self.okt("sync", "--repos-file", str(self.repos_file), "--git-base", str(self.base / "nowhere"),
                             "--cache", str(self.base / "cache2"), "--now", NOW)
        self.assertEqual(code, 1)
        self.assertIn("no repo could be reached", out)
        self.assertEqual((okt_core.CATALOG / "cp/repo.yaml").read_text(), before)

    def write_list(self, *names):
        p = self.base / "list.txt"
        p.write_text("\n".join(names) + "\n")
        return p


class GraphTest(OrgCase):
    def setUp(self):
        super().setUp()
        self.sync()

    def test_entities_and_edges(self):
        g, errors, _w, _i = self.build()
        self.assertEqual(errors, [])
        self.assertEqual(g.get("@cp")["node"], "platform/cp")
        self.assertEqual(g.get("@legacy")["status"], "unmanaged")
        self.assertIn(["@app", "consumes", "@cp/new-proj"], g.edges)
        self.assertIn(["@cp", "provides", "@cp/req"], g.edges)
        self.assertIn(["@web", "belongs_to", "products/app"], g.edges)
        self.assertEqual(g.provider("@app/api")["id"], "@app")

    def test_output_is_stable_and_a_change_reaches_queries_without_a_build(self):
        self.sync()
        self.assertEqual(self.okt("build")[0], 0)
        first = (okt_core.GRAPH.read_text(), okt_core.INDEX.read_text())
        self.assertEqual(self.okt("build")[0], 0)
        self.assertEqual(first, (okt_core.GRAPH.read_text(), okt_core.INDEX.read_text()))
        before = okt.load_graph()
        self.assertIsNone(before.get("products/app/note"))
        write(okt_core.TREE, "products/app/note.md", "---\nkind: guide\ntitle: N\nsummary: n\ninherit: on-demand\n"
                                                     "when: [n]\nowners: [x]\nreview_by: 2099-01-01\n---\nn\n")
        # The same process (a long-running MCP server) sees the new unit on its next query, with no build step.
        self.assertIsNotNone(okt.load_graph().get("products/app/note"))
        self.assertIs(okt.load_graph(), okt.load_graph())  # and builds once per change
        write(okt_core.TREE, "products/NODE.md", "---\nkind: node\ntitle: P\nsummary: p\nowners: [x]\n"
                                                 "related: [platform/nowhere]\n---\n")
        self.assertEqual(self.okt("build", "--check")[0], 1)  # a broken tree still fails make check

    def test_cross_repo_errors(self):
        (okt_core.CATALOG / "web/repo.yaml").write_text(
            "schema: 1\nsummary: w\nnode: products/nowhere\nconsumes: [\"@cp/gone\"]\n")
        # A repo's own mistakes are its problem: warned about and left out, never an org-wide build failure.
        g, errors, warnings, _i = self.build()
        self.assertEqual(errors, [])
        self.assertTrue(any("@web: consumes `@cp/gone`, which no repo or tree node provides" in w for w in warnings))
        self.assertTrue(any("@web: claims node `products/nowhere`" in w for w in warnings), warnings)
        self.assertEqual(g.get("@web")["consumes"], [])
        # The tree is reviewed here, so its own broken references still fail the build.
        write(okt_core.TREE, "products/NODE.md", "---\nkind: node\ntitle: P\nsummary: p\nowners: [x]\n"
                                                 "related: [platform/nowhere]\n---\n")
        code, out = self.okt("build")
        self.assertEqual(code, 1)
        self.assertIn("outputs not written", out)

    def test_tree_binding_conflict_and_unsynced_repos(self):
        write(okt_core.TREE, "products/NODE.md", "---\nkind: node\ntitle: Products\nsummary: p\nowners: [x]\n"
                                                 "repos: [acme/cp, acme/never-synced]\n---\n")
        g, errors, warnings, _i = self.build()
        self.assertTrue(any("@cp: claims node `platform/cp`, not confirmed by the tree (bound to `products`)" in w
                            for w in warnings), warnings)
        self.assertEqual(g.get("@cp")["node"], "products")
        self.assertEqual(g.get("@never-synced")["status"], "unsynced")

    def test_unmanaged_repo_without_readme_borrows_its_tree_node_summary(self):
        git_repo(self.repos / "bare", {"main.tf": "#\n"}, "https://github.com/acme/bare")
        write(okt_core.TREE, "platform/cp/NODE.md", "---\nkind: node\ntitle: CP\nsummary: CP node\nowners: [x]\n"
                                                    "repos: [acme/bare]\n---\n")
        self.repos_file.write_text("acme/bare\n")
        self.sync()
        g, _e, _w, _i = self.build()
        self.assertTrue(g.get("@bare")["summary"].startswith("CP node [summary from tree node `platform/cp`"))

    def test_cycles_and_sync_age(self):
        (okt_core.CATALOG / "cp/repo.yaml").write_text(
            (okt_core.CATALOG / "cp/repo.yaml").read_text() + "consumes: [\"@app/api\"]\n")
        _g, _e, warnings, _i = self.build()
        self.assertTrue(any("dependency cycle" in w for w in warnings), warnings)
        _g, errors, warnings, _i = okt.build(dt.date(2026, 11, 1))
        self.assertTrue(any("last sync was 31 days ago" in w for w in warnings))
        _g, errors, _w, _i = okt.build(dt.date(2026, 11, 1), strict=True)
        self.assertTrue(any("last sync was 31 days ago" in e for e in errors))


class QueryTest(OrgCase):
    def setUp(self):
        super().setUp()
        self.sync()
        self.assertEqual(self.okt("build")[0], 0)

    def test_context_brings_provider_contracts_with_provenance(self):
        _c, out = self.okt("context", "--repo", "acme/app", "--task", "we need a gcp project for staging")
        self.assertIn("node `products/app`", out)
        self.assertIn(f"(`@cp/req`, contract; matched gcp project) (cp@{sha(self.cp)[:7]}, synced", out)
        self.assertIn("REQ-BODY", out)
        self.assertNotIn("@cp/new-proj", out)  # its trigger did not match, so it costs nothing here
        self.assertIn("`@cp/new-proj` [action, active]", self.okt("catalog", "--repo", "acme/app")[1])

    def test_context_for_unregistered_repo_sees_related_providers(self):
        _c, out = self.okt("context", "--repo", "acme/legacy", "--task", "new project please")
        self.assertIn("Not registered", out)
        self.assertIn("## Action: New project (`@cp/new-proj`; matched new project)", out)

    def test_search_proximity_and_unmanaged(self):
        _c, out = self.okt("search", "api", "--repo", "acme/web")
        self.assertTrue(out.splitlines()[0].startswith("- `@app/api` [contract]"), out)
        _c, out = self.okt("search", "invoices")
        self.assertIn("`@legacy` [repo]", out)
        _c, out = self.okt("search", "project", "factory")
        self.assertIn("`@cp` [repo]", out)  # via aliases

    def test_a_rare_word_in_a_long_task_still_finds_the_repo_it_names(self):
        # "invoices" appears only in the unmanaged legacy repo's description.
        _c, out = self.okt("ask", "the", "website", "needs", "art", "logo", "and", "copy", "for", "the", "invoices",
                           "page", "with", "screenshots", "--repo", "acme/web")
        self.assertIn("- `@legacy` [repo]: Old billing scripts that email invoices monthly.", out)
        self.assertIn("This repo publishes nothing to the graph yet: read acme/legacy itself, and ask its owners "
                      "to publish what you needed (`okt manifest init` in that repo starts its `.acme/`).", out)
        # Asked from the legacy repo itself, a pointer back to it would say nothing.
        _c, out = self.okt("ask", "what", "about", "the", "invoices", "scripts", "--repo", "acme/legacy")
        self.assertNotIn("`@legacy`", out)
        _c, out = self.okt("ask", "completely", "unrelated", "words", "about", "cron", "--repo", "acme/web")
        self.assertIn("Nothing in the org graph matches", out)

    def test_a_direct_question_gets_the_named_contracts_brief_even_without_a_declared_dependency(self):
        # @app/api is not visible from the control plane repo: no tree relation, no `consumes`.
        _c, out = self.okt("ask", "how", "do", "I", "call", "the", "orders", "endpoint", "of", "the", "app", "api",
                           "--repo", "acme/cp")
        self.assertIn(f"(`@app/api`, contract; search match) (app@{sha(self.app)[:7]}, synced", out)
        self.assertIn("API-BODY", out)
        self.assertIn("list it under `consumes`", out)
        self.assertNotIn("- `@app` [repo]", out)  # its provider is not repeated as a pointer
        # Without a question, nothing from that repo reaches the control plane's sessions.
        self.assertNotIn("@app", self.okt("context", "--repo", "acme/cp")[1])
        self.assertNotIn("API-BODY", self.okt("ask", "terraform", "state", "--repo", "acme/cp")[1])

    def test_who_provides_deps_impact_path(self):
        _c, out = self.okt("who-provides", "new", "project")
        self.assertIn("`@cp/new-proj` [action]", out.splitlines()[0])
        self.assertIn("provided by `@cp`", out)
        _c, out = self.okt("deps", "--repo", "acme/web", "--transitive")
        self.assertIn("`@app/api`", out)
        self.assertIn("indirectly:", out)
        self.assertIn("`@cp/new-proj`", out)
        _c, out = self.okt("impact", "@cp/new-proj")
        self.assertIn("`@app` (direct)", out)
        self.assertIn("`@web` (indirect)", out)
        _c, out = self.okt("impact", "@cp")
        self.assertIn("`@app` (direct)", out)
        _c, out = self.okt("path", "acme/web", "acme/cp")
        self.assertIn("Nearest shared node: `/`", out)
        _c, out = self.okt("path", "acme/web", "acme/app")
        self.assertIn("Nearest shared node: `products/app`", out)
        self.assertIn("`@web` uses `@app/api` from `@app`", out)

    def test_get_repo_and_contract(self):
        _c, out = self.okt("get", "@cp")
        self.assertIn("acme/cp (`@cp`, repo, managed)", out)
        self.assertIn("Used by: `@app`", out)
        _c, out = self.okt("get", "@app/api")
        self.assertIn("API-BODY", out)
        self.assertIn("Provided by `@app`. Used by: `@web`.", out)
        self.assertEqual(self.okt("get", "@nope")[0], 1)

    def test_repo_published_action_plans_and_applies(self):
        code, out = self.okt("action", "plan", "@cp/new-proj", "--set", "name=beta")
        self.assertEqual(code, 0, out)
        plan = json.loads(out)
        self.assertEqual((plan["target_repo"], plan["files"][0]["path"]), ("acme/cp", "projects/beta.tf"))
        code, out = self.okt("action", "apply", "@cp/new-proj", "--checkout", str(self.cp), "--base", "main",
                             "--set", "name=gamma")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.cp / "projects/gamma.tf").exists())

    def test_mcp_tools_for_a_consumer(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("okt_mcp", str(HERE.parent / "tools" / "okt-mcp"))
        mcp = importlib.util.module_from_spec(importlib.util.spec_from_loader("okt_mcp", loader))
        loader.exec_module(mcp)
        server = mcp.Server("acme/app")

        def call(name, args):
            r = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})["result"]
            return r["isError"], r["content"][0]["text"]
        names = [t["name"] for t in server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertEqual(names, ["okt_ask", "okt_get", "okt_plan"])
        err, text = call("okt_plan", {"action": "@cp/new-proj", "inputs": {"name": "delta"}})
        self.assertFalse(err, text)
        self.assertEqual(json.loads(text)["files"][0]["path"], "projects/delta.tf")
        self.assertTrue(call("okt_plan", {"action": "@cp/new-proj", "inputs": {"name": "BAD"}})[0])
        err, text = call("okt_plan", {"action": "@cp/new-proj"})
        self.assertIn("`name` (required; string, pattern", text)
        self.assertIn("Used by: `@web`", call("okt_get", {"id": "@app/api"})[1])  # impact, through okt_get
        self.assertIn("`@app/api`", call("okt_ask", {"task": "orders endpoint"})[1])
        # A repo nobody has registered still reaches the org-wide provider's action.
        loose = mcp.Server("acme/legacy")
        r = loose.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "okt_ask", "arguments": {"task": "new project please"}}})["result"]
        self.assertIn("## Action: New project (`@cp/new-proj`", r["content"][0]["text"])


class LocalTest(OrgCase):
    def test_install_hook_is_idempotent_and_preserves_settings(self):
        settings = self.base / "claude" / "settings.json"
        settings.parent.mkdir()
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-guard"}]}
        settings.write_text(json.dumps({"model": "x", "env": {"MINE": "1"}, "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "echo mine"}]}], "PreToolUse": [mine]}}))
        self.assertEqual(okt.install_hook(settings), "updated")
        self.assertEqual(okt.install_hook(settings), "unchanged")
        data = json.loads(settings.read_text())
        self.assertEqual((data["model"], data["env"]), ("x", {"MINE": "1"}))
        cmds = [h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertEqual(cmds, ["echo mine", okt.router_command("session")])
        self.assertTrue(cmds[1].startswith(f'"{okt.hook_python()}" -I "{self.base / "data" / "okt" / "router.py"}" '
                                           'session || echo'), cmds[1])
        pre = data["hooks"]["PreToolUse"]
        self.assertEqual(pre[0], mine)  # the user's own guard is untouched and still first
        self.assertEqual(pre[1]["matcher"], "Edit|Write|MultiEdit|NotebookEdit")
        self.assertTrue(pre[1]["hooks"][0]["command"].endswith("# okt-router edit"))
        self.assertEqual(len(list(settings.parent.glob("settings.json.okt-bak-*"))), 1)
        # Nothing in settings names a checkout, so another checkout or org installs the same hooks.
        self.assertNotIn(str(self.root), settings.read_text())
        write_org(self.base / "moved", org="other")
        okt_core.set_root(self.base / "moved")
        self.assertEqual(okt.install_hook(settings), "unchanged")

    def test_the_phase_1_hooks_are_replaced_and_okt_home_dropped(self):
        settings = self.base / "old.json"
        tools = self.root / "tools"
        settings.write_text(json.dumps({"env": {"OKT_HOME": str(self.root)}, "hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": f'OKT_HOME="{self.root}" "{self.root}/templates/consumer/'
                        '.agents/hooks/org-context.sh"', "timeout": 90}]}], "PreToolUse": [
            {"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [
                {"type": "command", "command": f'python3 "{tools}/okt" hook edit', "timeout": 10}]},
            {"matcher": "Bash", "hooks": [{"type": "command", "command": 'S="x"; exec python3 "$S" bash # okt-guard bash'}]},
            {"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [
                {"type": "command", "command": 'S="x"; exec python3 "$S" paths # okt-guard paths'}]}]}}))
        self.assertEqual(okt.install_hook(settings), "updated")
        data = json.loads(settings.read_text())
        self.assertNotIn("env", data)
        commands = [h["command"] for e in ("SessionStart", "PreToolUse") for g in data["hooks"][e] for h in g["hooks"]]
        self.assertEqual([c.rsplit("# okt-router ", 1)[1] for c in commands], ["session", "edit", "guard bash",
                                                                              "guard paths"])
        self.assertNotIn(str(self.root), settings.read_text())

    def test_install_local_without_claude_cli_prints_the_command(self):
        settings = self.base / "s.json"
        with no_cli(), working_tree_as_merged():
            code, out = self.okt("install-local", "--settings", str(settings))
        self.assertEqual(code, 0)
        self.assertIn(f"claude mcp add --scope user okt -- {okt.hook_python()} -I {self.base / 'data' / 'okt' / 'router.py'} mcp",
                      out)

    def test_doctor(self):
        cfg = self.base / "cfg"
        cfg.mkdir()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cfg)}), \
                no_cli(), \
                mock.patch("okt_lib.local._mcp_handshake", return_value=(True, "ok")):
            os.environ.pop("OKT_HOME", None)  # a machine with install-local done has it set; start clean
            code, out = self.okt("doctor", "--dir", str(self.app))
            self.assertIn("[ok  ] graph builds from tree/ and catalog/", out)
            self.assertIn("[warn] last sync: never", out)
            self.sync_today()
            code, out = self.okt("doctor", "--dir", str(self.app))
        self.assertEqual(code, 1, out)  # this checkout's org is not registered
        self.assertIn("[FAIL] this checkout's org: acme is not registered on this machine", out)
        self.assertIn("[ok  ] current repo: acme/app: managed, node `products/app`", out)
        self.assertIn("[warn] hook `router.py session`: absent", out)
        self.assertIn("[warn] registry: no org registered", out)

    def test_doctor_flags_okt_home_pointing_at_another_checkout(self):
        self.sync_today()
        self.okt("build")
        cfg = self.base / "cfg2"
        cfg.mkdir()
        # This checkout's org is installed, so the only failure left is the one under test. Its checks against
        # GitHub are tested end to end in test_multi_org.py.
        with no_cli(), working_tree_as_merged():
            self.assertEqual(self.okt("install-local", "--settings", str(cfg / "settings.json"))[0], 0)
        for home, mark in ((str(self.base / "elsewhere"), "[FAIL] OKT_HOME"), (str(self.root), "[ok  ] OKT_HOME")):
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cfg), "OKT_HOME": home}), \
                    no_cli(), \
                    mock.patch("okt_lib.local.org_checks"), \
                    mock.patch("okt_lib.local._mcp_handshake", return_value=(True, "ok")):
                code, out = self.okt("doctor", "--dir", str(self.app))
            self.assertIn(mark, out)
            self.assertEqual(code, 1 if "FAIL" in mark else 0, out)


if __name__ == "__main__":
    unittest.main()
