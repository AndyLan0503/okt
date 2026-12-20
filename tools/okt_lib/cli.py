"""The okt command line."""
from __future__ import annotations

import argparse

import sys

from . import consumer, core, graph, guard, local, manifest, namescan, query, standard, sync

USAGE = """\
query:    ask, context, catalog, search, get, who-provides, deps, impact, path, where, tree, action
publish:  manifest init | manifest check        (run in any repo)
kit:      consumer render --dir <repo>         (the session hook and skill for cloud sessions)
standard: standard init | standard check        (run in any repo; set one up: okt get new-repo)
compile:  sync, build, validate                 (run in this repo)
scan:     namescan --names <file> <paths>       (internal names in the engine)
setup:    install-local, uninstall-local, doctor, guard bash|paths
"""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="okt", description="The org knowledge graph.", epilog=USAGE,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def repo_arg(sp):
        sp.add_argument("--repo", default="auto", help="OWNER/NAME of the asking repo (default: from git origin)")

    c = sub.add_parser("context", help="no task: the session-start index. With --task: the short answer for it")
    repo_arg(c)
    c.add_argument("--path", action="append", help="file you expect to touch (repeatable)")
    c.add_argument("--task", default="", help="the task in a sentence; matched against triggers and searched")
    c.add_argument("--budget", type=int, default=core.DEFAULT_BUDGET, help="max characters")
    c.set_defaults(fn=query.cmd_context)

    ask = sub.add_parser("ask", help="same as `context --task`: the short answer for a task")
    ask.add_argument("task", nargs="+")
    repo_arg(ask)
    ask.add_argument("--path", action="append", help="file you expect to touch (repeatable)")
    ask.add_argument("--budget", type=int, default=core.DEFAULT_BUDGET, help="max characters")
    ask.set_defaults(fn=lambda a: query.cmd_context(argparse.Namespace(
        repo=a.repo, task=" ".join(a.task), path=a.path, budget=a.budget)))

    cat = sub.add_parser("catalog", help="everything this repo can use, one line each")
    repo_arg(cat)
    cat.set_defaults(fn=query.cmd_catalog)

    hk = sub.add_parser("hook", help="entry points for Claude Code hooks")
    hsub = hk.add_subparsers(dest="hook_cmd", required=True)
    he = hsub.add_parser("edit", help="PreToolUse on file edits: hand over rules whose path triggers match")
    he.set_defaults(fn=local.cmd_hook_edit)

    gd = sub.add_parser("guard", help="the org guard, as a PreToolUse hook: the tool call as JSON on stdin")
    gd.add_argument("kind", choices=["bash", "paths"])
    gd.set_defaults(fn=lambda a: guard.main([a.kind]))
    s = sub.add_parser("search", help="ranked search, nearest to this repo first")
    s.add_argument("query", nargs="+")
    s.add_argument("--limit", type=int, default=10)
    repo_arg(s)
    s.set_defaults(fn=query.cmd_search)

    g = sub.add_parser("get", help="one entity by id (node, unit, repo `@name`, contract, action)")
    g.add_argument("id")
    g.set_defaults(fn=query.cmd_get)

    ui = sub.add_parser("ui-skills", help="the org's skills to build, mock up and audit screens (okt.org.json)")
    ui.set_defaults(fn=query.cmd_ui_skills)

    w = sub.add_parser("who-provides", help="which repos offer something (contracts, actions)")
    w.add_argument("query", nargs="+")
    w.add_argument("--limit", type=int, default=8)
    repo_arg(w)
    w.set_defaults(fn=query.cmd_who_provides)

    d = sub.add_parser("deps", help="what a repo depends on")
    repo_arg(d)
    d.add_argument("--transitive", action="store_true", help="also what its providers depend on")
    d.set_defaults(fn=query.cmd_deps)

    i = sub.add_parser("impact", help="which repos are affected if this changes")
    i.add_argument("id")
    i.set_defaults(fn=query.cmd_impact)

    pa = sub.add_parser("path", help="how two repos relate: chains, shared node, contracts between them")
    pa.add_argument("a")
    pa.add_argument("b")
    pa.set_defaults(fn=query.cmd_path)

    wh = sub.add_parser("where", help="a repo's home node")
    wh.add_argument("repo")
    wh.set_defaults(fn=query.cmd_where)

    t = sub.add_parser("tree", help="the tree with repos (* always, > action, @ repo)")
    t.set_defaults(fn=query.cmd_tree)

    a = sub.add_parser("action", help="typed actions: contracts you can plan and apply")
    asub = a.add_subparsers(dest="action_cmd", required=True)
    al = asub.add_parser("list", help="actions this repo can use")
    repo_arg(al)
    al.add_argument("--all", action="store_true", help="every action in the org")
    ash = asub.add_parser("show", help="an action's inputs and requirements")
    ash.add_argument("id")
    for name, hlp in (("plan", "validate inputs and print the rendered PR as JSON (writes nothing)"),
                      ("apply", "write the rendered files into a checkout on a new branch (no commit, no push)")):
        ap = asub.add_parser(name, help=hlp)
        ap.add_argument("id")
        ap.add_argument("--set", action="append", metavar="KEY=VALUE", help="an input (arrays: comma-separated)")
        ap.add_argument("--input", metavar="FILE", help="inputs as a JSON object (--set overrides)")
        if name == "apply":
            ap.add_argument("--checkout", required=True, help="local checkout of the target repo")
            ap.add_argument("--allow-draft", action="store_true", help="apply a draft action")
            ap.add_argument("--base", help="ref to branch from (default: origin's default branch)")
    a.set_defaults(fn=query.cmd_action)

    m = sub.add_parser("manifest", help="a repo's publication (the manifest directory in okt.org.json)")
    msub = m.add_subparsers(dest="manifest_cmd", required=True)
    mi = msub.add_parser("init", help="write a starter repo.yaml in the current repo")
    mi.add_argument("--dir", help="repo checkout (default: current directory)")
    mi.set_defaults(fn=manifest.cmd_manifest_init)
    mc = msub.add_parser("check", help="validate the publication exactly as sync and build will")
    mc.add_argument("--dir", help="repo checkout (default: current directory)")
    mc.add_argument("--repo", help="OWNER/NAME (default: from git origin)")
    mc.add_argument("--strict", action="store_true", help="fail on warnings too")
    mc.set_defaults(fn=manifest.cmd_manifest_check)

    cr = sub.add_parser("consumer", help="the kit a repo carries for cloud sessions, rendered from okt.org.json")
    csub = cr.add_subparsers(dest="consumer_cmd", required=True)
    crr = csub.add_parser("render", help="write the session hook and org-context skill, print the snippets to merge")
    crr.add_argument("--dir", help="the repo (default: the current directory)")
    crr.add_argument("--force", action="store_true", help="replace kit files that differ (a hook the repo changed)")
    crr.set_defaults(fn=consumer.cmd_consumer_render)

    ns = sub.add_parser("namescan", help="report every name of a private list, and of this content repo, in paths")
    ns.add_argument("--names", required=True,
                    help="the private list: a name per line, ~word, re:<pattern>, allow <phrase>")
    ns.add_argument("--redact", action="store_true", help="hide the names in what it prints (a list kept secret)")
    ns.add_argument("--export-list", action="store_true",
                    help="print the list's entries with comments left out (for the engine repo's secret), and stop")
    ns.add_argument("paths", nargs="*", help="files and folders to scan")
    ns.set_defaults(fn=namescan.cmd_namescan)

    st = sub.add_parser("standard", help="the org repo standard: apply the org layer, or check a repo against it")
    ssub = st.add_subparsers(dest="standard_cmd", required=True)
    sb = ssub.add_parser("bootstrap", help="set up an empty repo: the org's bootstrap tool (okt.org.json) at its pin, "
                                           "from a local checkout, then the org layer")
    sb.add_argument("--stack", help="the repo's stack, one of okt.org.json's `bootstrap.stacks` (when it lists any)")
    sb.add_argument("--summary", required=True, help="one line on what this repo is")
    sb.add_argument("--owner", action="append", required=True, help="a GitHub handle, e.g. @your-handle (repeatable)")
    sb.add_argument("--with", dest="with_", action="append",
                    help="a module to add, one of okt.org.json's `bootstrap.extras` (repeatable)")
    sb.add_argument("--dir", help="the repo (default: the current directory)")
    sb.set_defaults(fn=standard.cmd_standard_bootstrap)
    si = ssub.add_parser("init", help="apply the org layer after the bootstrap tool (idempotent)")
    si.add_argument("--summary", help="one line on what this repo is, for its repo.yaml")
    si.add_argument("--owner", action="append", help="a GitHub handle, e.g. @your-handle (repeatable)")
    si.add_argument("--dir", help="the repo (default: the current directory)")
    si.set_defaults(fn=standard.cmd_standard_init)
    sc = ssub.add_parser("check", help="check this repo against the org standard (what `make check` runs)")
    sc.add_argument("--dir", help="the repo (default: the current directory)")
    sc.set_defaults(fn=standard.cmd_standard_check)
    sy = sub.add_parser("sync", help="collect every org repo's publication into catalog/")
    sy.add_argument("--repos-file", help="explicit repo list (default: gh repo list, else repos.txt)")
    sy.add_argument("--only", nargs="+", help="sync just these repos")
    sy.add_argument("--from-dir", help="read existing checkouts DIR/<name> instead of fetching")
    sy.add_argument("--ref", default="HEAD", help="ref to read with --from-dir (default HEAD)")
    sy.add_argument("--cache", help="clone cache (default ~/.cache/okt/<org>/repos)")
    sy.add_argument("--git-base", help="where repos are cloned from, e.g. git@github.com: or https://github.com/ "
                                       "(default: the same host and protocol as this checkout's origin)")
    sy.add_argument("--prune", action="store_true",
                    help="remove catalog entries for repos no longer in the list (off by default)")
    sy.add_argument("--now", help=argparse.SUPPRESS)
    sy.set_defaults(fn=sync.cmd_sync)

    b = sub.add_parser("build", help="compile tree/ + catalog/ and report; writes graph.json and index.json (uncommitted) to inspect")
    b.add_argument("--check", action="store_true", help="fail if outputs are stale or checks fail; write nothing")
    b.add_argument("--strict", action="store_true", help="warnings fail too (and an old sync is an error)")
    b.add_argument("-v", "--verbose", action="store_true", help="also print info-level findings")
    b.set_defaults(fn=graph.cmd_build)

    v = sub.add_parser("validate", help="run every check (tree, catalog, graph) without writing")
    v.add_argument("--strict", action="store_true")
    v.add_argument("-v", "--verbose", action="store_true")
    v.set_defaults(fn=graph.cmd_validate)

    il = sub.add_parser("install-local", help="register this org on this machine (user-level hooks + MCP, through the router)")
    il.add_argument("--settings", help="settings.json to edit (default ~/.claude/settings.json)")
    il.add_argument("--no-mcp", action="store_true", help="don't register the MCP server")
    # Given by the router (`make install-local`), which runs an installed engine: the org comes from the registry
    # (--org) or from GitHub's tip of the checkout's origin (--register), never from the checkout's files.
    il.add_argument("--org", help=argparse.SUPPRESS)
    il.add_argument("--register", action="store_true", help=argparse.SUPPRESS)
    # Given by an installed installer handing over to the engine it just installed: the tip it read from GitHub.
    il.add_argument("--commit", help=argparse.SUPPRESS)
    il.set_defaults(fn=local.cmd_install_local)

    ul = sub.add_parser("uninstall-local", help="remove this org from the machine (the last org takes the hooks too)")
    ul.add_argument("--settings", help="settings.json to edit (default ~/.claude/settings.json)")
    ul.add_argument("--no-mcp", action="store_true", help="leave the MCP registration alone")
    ul.set_defaults(fn=local.cmd_uninstall_local)

    dr = sub.add_parser("doctor", help="check the local setup from any repo")
    dr.add_argument("--dir", help="repo to check (default: current directory)")
    dr.set_defaults(fn=local.cmd_doctor)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except core.OrgError as e:
        print(f"okt: {e}", file=sys.stderr)
        return 1
