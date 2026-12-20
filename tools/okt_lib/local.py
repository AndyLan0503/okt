"""Local mode: register this checkout's org on the machine, so Claude Code serves it in that org's repos, and check
the wiring. Several orgs share one machine through the router (docs/MULTI-ORG.md, "One machine, several orgs")."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.machinery
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import core, guard, router
from .org import CONFIG_FILE as ORG_CONFIG, OrgError, parse as parse_org

GUARD_FILE = "tools/okt_lib/guard.py"
ROUTER_FILE = "tools/okt_lib/router.py"
ENGINE_PATHS = ("tools", router.SESSION_HOOK)  # what an org's installed engine holds
# Where a content repo pins the engine, as a git submodule (docs/MULTI-ORG.md, Layout). Without one, the engine is
# committed in the content repo itself.
ENGINE_SUBMODULE = "engine"
EDIT_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
SHA = re.compile(r"[0-9a-f]{40}")
# The engine this code runs from: a checkout's, or an org's installed copy.
ENGINE = Path(__file__).resolve().parent.parent.parent
# What a shell would read in a path inside double quotes: such a path never reaches a hook command or a shell file.
SHELL_UNSAFE = re.compile(r'["$`\\\n]')
# Unversioned interpreter paths that survive an upgrade: the hooks run one of these when it is the running Python.
STABLE_PYTHONS = ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3")


def user_settings_path() -> Path:
    return guard.claude_dir() / "settings.json"


# ---------------------------------------------------------------- the hooks in user settings

# (event, matcher, router arguments, timeout, the phase-1 hook it replaces). The guard's timeout covers every org's.
HOOKS = (("SessionStart", None, "session", 90, "org-context.sh"),
         ("PreToolUse", EDIT_MATCHER, "edit", 10, 'okt" hook edit'),
         ("PreToolUse", "Bash", "guard bash", 30, "# okt-guard bash"),
         ("PreToolUse", EDIT_MATCHER, "guard paths", 30, "# okt-guard paths"))


HOOK_TAG = "# okt-router "  # ends every hook command, with its arguments
# What runs after the router when it or the interpreter fails: a guard refuses; session start says so.
AFTER = {"session": " || echo 'okt: the Python the hooks run did not start; a human runs make install-local in an "
                    "org knowledge tree.'", "edit": ""}


def hook_python() -> str:
    """The interpreter this install records for the hooks and `make install-local`: an unversioned path that is
    the same file as this one, so an upgrade keeps it working, else this one."""
    real = os.path.realpath(sys.executable)
    return next((p for p in STABLE_PYTHONS if os.path.isfile(p) and os.path.realpath(p) == real), sys.executable)


def recorded_python() -> str | None:
    try:
        return router.python_record().read_text().strip() or None
    except OSError:
        return None


def interpreter() -> str:
    """What the hooks run: the recorded interpreter, or before any install the one this install would record."""
    return recorded_python() or hook_python()


SYSTEM_GIT = "/usr/bin/git"


def hook_git() -> str:
    """The git this install records, and runs itself, by its absolute path: the first on PATH outside the home
    folder (where any process of the user could replace it), else the system's."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        found = os.path.abspath(os.path.join(d, "git")) if d else ""
        if found and os.path.isfile(found) and os.access(found, os.X_OK) and not _under_home(found):
            return found
    if os.path.isfile(SYSTEM_GIT) and os.access(SYSTEM_GIT, os.X_OK):
        return SYSTEM_GIT
    raise InstallError(f"no git outside your home folder, on PATH or at {SYSTEM_GIT}; install one outside your home "
                       "folder, then run `make install-local` again")


def installed_repo(org: str) -> str | None:
    """The content repo the org's installed guard names in its org file, None when it names none."""
    try:
        repo = json.loads((router.guard_dir(org) / guard.ORG_FILE).read_text()).get("repo")
    except (OSError, ValueError, AttributeError):
        return None
    return repo if isinstance(repo, str) and router.REPO.fullmatch(repo) else None


def router_command(args: str) -> str:
    """The hook command: the recorded interpreter by its absolute path, isolated (`-I`), so neither PATH nor the
    user's site-packages decide what runs, running the installed router."""
    return (f'"{interpreter()}" -I "{router.router_path()}" {args}{AFTER.get(args, " || exit 2")} '
            f"{HOOK_TAG}{args}")


def install_command() -> str:
    """What `make install-local` runs once a router is installed; a human can run it in a checkout directly."""
    return f'"{interpreter()}" -I "{router.router_path()}" install-local'


def router_marks(args: str) -> tuple[str, str]:
    """How a hook command for `args` is recognised: the current tag, and the router command before it."""
    return HOOK_TAG + args, f'router.py" {args}'


def mcp_command() -> list[str]:
    return ["claude", "mcp", "add", "--scope", "user", "okt", "--", interpreter(), "-I", str(router.router_path()),
            "mcp"]


def _under_home(path: str) -> bool:
    homes = {os.path.abspath(Path.home()), os.path.realpath(Path.home())}
    return any((p + os.sep).startswith(h + os.sep) for p in (os.path.abspath(path), os.path.realpath(path))
               for h in homes)


def check_shell_paths() -> None:
    """The paths that reach shell text: the interpreter and the router in the hook commands, and the checkout in the
    session hook's `export OKT_HOME`. The interpreter must also be outside the home folder, where any process of
    the user could replace it, and so must git."""
    python = hook_python()
    hook_git()
    for label, path in (("the Python interpreter", python), ("the router", str(router.router_path())),
                        ("this checkout", str(core.ROOT))):
        if SHELL_UNSAFE.search(path):
            raise InstallError(f"{label} {path!r} has a character a shell would read (\", $, `, \\ or a newline); "
                               "move it to a plain path")
    if not os.path.isabs(python):
        raise InstallError(f"the Python interpreter {python!r} is not an absolute path")
    if _under_home(python):
        raise InstallError(f"the Python interpreter {python} is under your home folder, where any process of yours "
                           "can replace what every hook runs; run the install with a Python installed outside your "
                           "home folder")


def _valid_groups(groups) -> bool:
    return isinstance(groups, list) and all(
        isinstance(g, dict) and isinstance(g.get("hooks", []), list)
        and all(isinstance(h, dict) for h in g.get("hooks", [])) for g in groups)


def _drop(groups: list, marks: tuple[str, ...], keep: dict | None = None) -> None:
    """Remove every hook whose command carries one of `marks`, except `keep`, and the groups left empty."""
    for g in groups:
        g["hooks"] = [h for h in g.get("hooks", []) if h is keep or not any(m in str(h.get("command", ""))
                                                                              for m in marks)]
    groups[:] = [g for g in groups if g["hooks"]]


def _upsert(groups: list, marks: tuple[str, ...], entry: dict, matcher: str | None = None) -> None:
    """One hook for `entry`: the first hook carrying a mark is updated in place, the rest removed. A group that
    holds other hooks keeps its matcher: when it differs, the hook moves to a group of its own."""
    found = next(((g, h) for g in groups for h in g.get("hooks", []) if any(m in str(h.get("command", ""))
                                                                            for m in marks)), None)
    if found is not None and found[0].get("matcher") != matcher and len(found[0]["hooks"]) > 1:
        found[0]["hooks"].remove(found[1])
        found = None
    if found is None:
        hook = dict(entry)
        groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [hook]})
    else:
        group, hook = found
        hook.clear()
        hook.update(entry)
        if matcher:
            group["matcher"] = matcher
    _drop(groups, marks, keep=hook)


def _load_settings(settings: Path) -> tuple[str, dict]:
    """The settings text and object, refusing a shape this code doesn't understand rather than guessing."""
    original = settings.read_text() if settings.exists() else ""
    data = json.loads(original) if original else {}
    if not isinstance(data, dict):
        raise ValueError(f"{settings} is not a JSON object")
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(data.get("env", {}), dict):
        raise ValueError("`env` and `hooks` must be JSON objects")
    if not all(_valid_groups(hooks.get(e, [])) for e in ("SessionStart", "PreToolUse")):
        raise ValueError("`hooks.SessionStart` / `hooks.PreToolUse` are not lists of {hooks: [...]} objects; "
                         "edit them by hand")
    return original, data


def _save_settings(settings: Path, original: str, data: dict) -> bool:
    """Write `data` when it differs, keeping a new timestamped backup of the previous file, so the user's original
    is never overwritten. False when nothing changed."""
    if original and json.loads(original) == data:
        return False
    settings.parent.mkdir(parents=True, exist_ok=True)
    if settings.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = settings.with_name(f"{settings.name}.okt-bak-{stamp}")
        n = 1
        while backup.exists():
            backup = settings.with_name(f"{settings.name}.okt-bak-{stamp}-{n}")
            n += 1
        shutil.copy2(settings, backup)
    settings.write_text(json.dumps(data, indent=2) + "\n")
    return True


def install_hook(settings: Path) -> str:
    """The four hooks, once each, all through the router: session start, rules on file edits, and the org guards
    on shell commands and file edits. Replaces the phase-1 hooks, and drops the OKT_HOME that pointed into a
    checkout. Idempotent."""
    original, data = _load_settings(settings)
    hooks = data.setdefault("hooks", {})
    for event, matcher, args, timeout, legacy in HOOKS:
        entry = {"type": "command", "command": router_command(args), "timeout": timeout}
        _upsert(hooks.setdefault(event, []), (*router_marks(args), legacy), entry, matcher)
    env = data.get("env")
    if isinstance(env, dict) and "OKT_HOME" in env:
        del env["OKT_HOME"]
        if not env:
            del data["env"]
    if not _save_settings(settings, original, data):
        return "unchanged"
    return "added" if not original else "updated"


def remove_hooks(settings: Path) -> str:
    """Take okt's hooks, current and phase-1, out of user settings."""
    if not settings.exists():
        return "absent"
    original, data = _load_settings(settings)
    hooks = data.get("hooks", {})
    for event in ("SessionStart", "PreToolUse"):
        if event in hooks:
            _drop(hooks[event], tuple(m for _e, _m, args, _t, legacy in HOOKS for m in (*router_marks(args), legacy)))
            if not hooks[event]:
                del hooks[event]
    return "removed" if _save_settings(settings, original, data) else "absent"


def hook_state(settings: Path) -> list[tuple[str, str]]:
    """(hook, state) for doctor: `present` when exactly the current router command is there once."""
    try:
        _original, data = _load_settings(settings)
    except (ValueError, OSError) as e:
        return [("hooks", f"unreadable: {e}")]
    out = []
    for event, _matcher, args, _t, legacy in HOOKS:
        found = [h.get("command") for g in data.get("hooks", {}).get(event, []) for h in g.get("hooks", [])
                 if any(m in str(h.get("command", "")) for m in (*router_marks(args), legacy))]
        out.append((args, "absent" if not found else "present" if found == [router_command(args)] else "stale"))
    return out


# ---------------------------------------------------------------- what GitHub says is merged

class InstallError(Exception):
    pass


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise InstallError(f"`{' '.join(cmd[:3])}` failed: {e}") from None


def _gh() -> str | None:
    """gh by its absolute path, or None when it is not on PATH. One under the home folder is refused: any process
    of the user could have put it there to answer for GitHub."""
    gh = shutil.which("gh")
    if not gh:
        return None
    gh = os.path.abspath(gh)
    if _under_home(gh):
        raise InstallError(f"gh on PATH is {gh}, under your home folder, where any process of yours can replace it "
                           "and answer for GitHub; put a gh installed outside your home folder first on PATH, or take "
                           "it off PATH so install asks `git ls-remote`")
    return gh


def _tip_from_gh(gh: str, repo: str) -> str:
    def api(path: str) -> dict:
        r = _run([gh, "api", path], text=True)
        try:
            data = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise InstallError(f"`gh api {path}`: {r.stderr.strip() or 'no answer'}")
        return data
    branch = api(f"repos/{repo}").get("default_branch")
    if not isinstance(branch, str) or not re.fullmatch(r"[\w./-]+", branch) or ".." in branch:
        raise InstallError(f"GitHub gave no usable default branch for {repo}")
    return (api(f"repos/{repo}/branches/{branch}").get("commit") or {}).get("sha")


def _tip_from_ls_remote(repo: str) -> str:
    # Run outside every checkout, so no repository's config (`url.<x>.insteadOf`) can point it elsewhere.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")}
    r = _run([hook_git(), "ls-remote", f"https://github.com/{repo}", "HEAD"], text=True, cwd="/",
             env={**env, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise InstallError(f"cannot ask GitHub (`git ls-remote`): {r.stderr.strip() or 'no answer'}")
    return (r.stdout.split() or [""])[0]


def github_tip(repo: str) -> str:
    """The commit at the tip of `repo`'s default branch, asked of GitHub itself, never of local refs: `gh api` when
    gh is installed and answers, else `git ls-remote`."""
    gh = _gh()
    sha = None
    if gh:
        try:
            sha = _tip_from_gh(gh, repo)
        except InstallError as e:
            print(f"gh could not answer ({e}); asked `git ls-remote` instead", file=sys.stderr)
    if sha is None:
        sha = _tip_from_ls_remote(repo)
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise InstallError(f"GitHub gave no commit for {repo}'s default branch")
    return sha


# The hash of an object id by its length: sha1 repositories, and sha256 ones.
HASHES = {40: hashlib.sha1, 64: hashlib.sha256}
TREE_MODE, LINK_MODE, FILE_MODES = b"40000", b"160000", (b"100644", b"100755")


def tree_entries(data: bytes, width: int) -> list[tuple[bytes, str, str]]:
    """(mode, name, id) for each entry of a raw tree object whose ids are `width` bytes."""
    out, at = [], 0
    while at < len(data):
        space, nul = data.find(b" ", at), data.find(b"\0", at)
        if space < 0 or nul < space:
            raise InstallError("a tree object holds an entry git never writes")
        oid = data[nul + 1:nul + 1 + width]
        if len(oid) != width:
            raise InstallError("a tree object ends inside an entry")
        out.append((data[at:space], data[space + 1:nul].decode("utf-8", "surrogateescape"), oid.hex()))
        at = nul + 1 + width
    return out


class Commit:
    """A commit of a checkout, read as raw objects with `git cat-file --batch`: never through `git replace` objects,
    git filters or attributes, never the working tree. Every commit, tree and blob read is checked against its id, so
    a forged or corrupt object in the local object store is refused."""

    def __init__(self, sha: str, root: Path | None = None, git_dir: Path | None = None):
        self.sha, self.root, self.git_dir = sha, Path(root or core.ROOT), git_dir

    def _git(self, *args: str, **kw) -> subprocess.CompletedProcess:
        where = ["--git-dir", str(self.git_dir)] if self.git_dir else ["-C", str(self.root)]
        return _run([hook_git(), "--no-replace-objects", *where, *args], **kw)

    def objects(self, oids: list[str], kind: bytes) -> list[bytes]:
        """The objects `oids`, each of type `kind`, whose content hashes to its id."""
        if not oids:
            return []
        r = self._git("cat-file", "--batch", input="".join(f"{oid}\n" for oid in oids).encode())
        out, data, at = [], r.stdout, 0
        for oid in oids:
            end = data.find(b"\n", at)
            header = data[at:end].split() if end >= 0 else []
            if r.returncode != 0 or len(header) != 3 or header[:2] != [oid.encode(), kind]:
                raise InstallError(f"cannot read {kind.decode()} {oid[:12]} of commit {self.sha[:12]}")
            body = data[end + 1:end + 1 + int(header[2])]
            algo = HASHES.get(len(oid))
            if len(body) != int(header[2]) or not algo or \
                    algo(kind + b" %d\0" % len(body) + body).hexdigest() != oid:
                raise InstallError(f"{kind.decode()} {oid[:12]} of commit {self.sha[:12]} does not match its id: the "
                                   "local object store holds a forged or corrupt object; nothing is read from it")
            out.append(body)
            at = end + 2 + len(body)
        return out

    def root_tree(self) -> str:
        commit = self.objects([self.sha], b"commit")[0]
        first = commit.split(b"\n", 1)[0].split()
        if len(first) != 2 or first[0] != b"tree":
            raise InstallError(f"commit {self.sha[:12]} names no tree")
        return first[1].decode()

    def top(self) -> dict[str, tuple[bytes, str]]:
        """The commit's top-level entries: name -> (mode, id)."""
        root = self.root_tree()
        return {name: (mode, oid) for mode, name, oid in tree_entries(self.objects([root], b"tree")[0],
                                                                      len(root) // 2)}

    def engine(self) -> "Commit":
        """The commit the engine is read from: the engine commit this one pins as the submodule `engine/`, read from
        the submodule's own git folder (never its working tree), or this commit when it has no such submodule."""
        top = self.top()
        mode, oid = top.get(ENGINE_SUBMODULE, (b"", ""))
        if mode != LINK_MODE:
            return self
        pins = f"{self.sha[:12]} pins the engine at {oid[:12]} ({ENGINE_SUBMODULE}/)"
        name, git_dir = self.submodule_name(top), None
        if name:
            r = self._git("rev-parse", "--path-format=absolute", "--git-path", f"modules/{name}")
            git_dir = Path(r.stdout.decode().strip()) if r.returncode == 0 and r.stdout.strip() else None
        dot_git = self.root / ENGINE_SUBMODULE / ".git"
        if not (git_dir and git_dir.is_dir()) and dot_git.is_dir() and not dot_git.is_symlink():
            git_dir = dot_git  # an engine cloned in place, its git folder inside it
        if not git_dir or not git_dir.is_dir():
            if not name:
                raise InstallError(f"{pins}, and its .gitmodules names no submodule at {ENGINE_SUBMODULE}/: add the "
                                   f"entry (`git submodule add <url> {ENGINE_SUBMODULE}`)")
            raise InstallError(f"{pins}, whose git folder ({git_dir}) does not exist, and {dot_git} is no folder: run "
                               "`git submodule update --init`")
        engine = Commit(oid, self.root, git_dir)
        if not engine.exists():
            raise InstallError(f"{pins}, which this checkout does not have: run `git submodule update --init` "
                               f"(looked in {git_dir})")
        return engine

    def submodule_name(self, top: dict[str, tuple[bytes, str]]) -> str | None:
        """The name the committed .gitmodules gives the submodule whose path is `engine`, if any."""
        mode, oid = top.get(".gitmodules", (b"", ""))
        if mode not in FILE_MODES:
            return None
        r = _run([hook_git(), "config", "--file", "-", "--null", "--get-regexp", r"^submodule\..*\.path$"],
                 input=self.objects([oid], b"blob")[0], cwd=tempfile.gettempdir())
        for record in filter(None, r.stdout.split(b"\0")):
            key, _, value = record.partition(b"\n")
            if posixpath.normpath(value.decode(errors="replace").strip()) == ENGINE_SUBMODULE:  # `./engine`, `engine/`
                return key.decode(errors="replace")[len("submodule."):-len(".path")]
        return None

    def exists(self) -> bool:
        return self._git("cat-file", "-e", f"{self.sha}^{{commit}}").returncode == 0

    def tree(self, paths: tuple[str, ...]) -> dict[str, bytes]:
        """Every regular file under `paths` at this commit, by path, byte for byte as committed. Links and anything
        else are left out."""
        wanted = [p.strip("/") for p in paths]

        def under(path: str) -> bool:
            return any(path == w or path.startswith(w + "/") for w in wanted)

        files, level = {}, [("", self.root_tree())]
        while level:
            deeper = []
            for (prefix, oid), data in zip(level, self.objects([oid for _p, oid in level], b"tree")):
                for mode, name, child in tree_entries(data, len(oid) // 2):
                    path = prefix + name
                    if mode == TREE_MODE and (under(path) or any(w.startswith(path + "/") for w in wanted)):
                        deeper.append((path + "/", child))
                    elif not under(path):
                        continue
                    elif mode == LINK_MODE:
                        raise InstallError(f"{path} at {self.sha[:12]} is a submodule; install reads only files "
                                           "committed in the content repo")
                    elif mode in FILE_MODES:
                        files[path] = child
            level = deeper
        return dict(zip(files, self.objects(list(files.values()), b"blob")))

    def read(self, rel: str) -> bytes:
        found = self.tree((rel,))
        if rel not in found:
            raise InstallError(f"{rel} is not in commit {self.sha[:12]}")
        return found[rel]


def merged_source(sha: str | None = None) -> Commit:
    """The tip of the content repo's default branch on GitHub (or `sha`, the tip the installer handing over read),
    which must be in this checkout's object store."""
    o = core.org()
    commit = Commit(sha or github_tip(o.repo))
    if not commit.exists():
        raise InstallError(f"GitHub's {o.repo} is at {commit.sha[:12]}, which this checkout does not have: fetch "
                           "first (`git fetch origin`)")
    return commit


def tip_config(repo: str, sha: str | None = None) -> tuple:
    """(the org config, the commit) at GitHub's tip of `repo` (or `sha`, the tip the installer handing over read),
    read from the commit: never the working tree."""
    src = Commit(sha or github_tip(repo))
    if not src.exists():
        raise InstallError(f"GitHub's {repo} is at {src.sha[:12]}, which this checkout does not have: fetch first "
                           "(`git fetch origin`)")
    try:
        return parse_org(json.loads(src.read(ORG_CONFIG)), f"{src.sha[:12]}:{ORG_CONFIG}"), src
    except (ValueError, OrgError) as e:
        raise InstallError(str(e)) from None


def origin_repo(root: Path) -> str:
    r = _run([hook_git(), "-C", str(root), "remote", "get-url", "origin"], text=True, stdin=subprocess.DEVNULL)
    m = re.search(r"github\.com[:/]+([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+?)(?:\.git)?/?$", r.stdout.strip())
    if r.returncode != 0 or not m:
        raise InstallError(f"the origin of {root} is not a GitHub repository")
    return m.group(1)


def _flag_org(args) -> str | None:
    org = getattr(args, "org", None)
    return org if isinstance(org, str) else None


def _flag_register(args) -> bool:
    return getattr(args, "register", False) is True


def _flag_commit(args) -> str | None:
    """The tip an installer handing over already read from GitHub (`--commit`): only an installed engine takes it."""
    sha = getattr(args, "commit", None)
    if not isinstance(sha, str):
        return None
    if not SHA.fullmatch(sha) or not installed_engine():
        raise InstallError("--commit is only for an installed installer handing over to the engine it installed")
    return sha


def install_target(args, orgs: dict[str, dict]) -> tuple:
    """(the org config, the commit to install). Through the router, the org is the registered one whose checkout
    this is (`--org`), or the one GitHub's tip of the checkout's origin names (`--register`), read from that commit;
    run from a checkout, it is the checkout's own config, which must equal the tip's. An installer handing over
    passes the tip it read (`--commit`), so GitHub is asked once per install."""
    sha = _flag_commit(args)
    if _flag_org(args):
        entry = orgs.get(args.org)
        if not entry or not entry["checkout"] or os.path.realpath(entry["checkout"]) != os.path.realpath(core.ROOT):
            raise InstallError(f"{core.ROOT} is not the registered checkout of {args.org}")
        o, src = tip_config(entry["repo"], sha)
        if o.org != args.org:
            raise InstallError(f"GitHub's tip of {entry['repo']} names the org {o.org}, not {args.org}")
        return o, src
    if _flag_register(args):
        repo = origin_repo(core.ROOT)
        o, src = tip_config(repo, sha)
        if o.repo.lower() != repo.lower():
            raise InstallError(f"GitHub's tip of {repo} says its content repo is {o.repo}")
        if not sha:
            print(f"Registering new org {o.org} from github.com/{repo} at {src.sha}")
        return o, src
    return core.org(), merged_source(sha)


def planned(src: Commit, o=None) -> dict:
    """What an install writes, all from `src`: the engine, the guard and its org, and the router. Its org config
    must be `o` (the checkout's, by default)."""
    o = o or core.org()
    try:
        merged = parse_org(json.loads(src.read(ORG_CONFIG)), f"{src.sha[:12]}:{ORG_CONFIG}")
    except (ValueError, OrgError) as e:
        raise InstallError(str(e)) from None
    if merged != o:
        raise InstallError(f"{ORG_CONFIG} in this checkout differs from GitHub's default branch ({src.sha[:12]}); "
                           "install from a checkout of the merged default branch")
    org = json.dumps({"org": merged.org, "manifest_dir": merged.manifest_dir, "repo": merged.repo}, indent=2) + "\n"
    eng = src.engine()
    engine = eng.tree(ENGINE_PATHS)
    if "tools/okt" not in engine or router.SESSION_HOOK not in engine:
        raise InstallError(f"commit {eng.sha[:12]} has no engine (tools/okt, {router.SESSION_HOOK})")
    # The org file first: if the guard can't be written after it, the previous guard stays whole.
    guard_files = {guard.ORG_FILE: org.encode(), "guard.py": eng.read(GUARD_FILE)}
    return {"org": merged, "commit": src.sha, "engine": engine, "router": eng.read(ROUTER_FILE),
            "guard": guard_files}


def running_engine() -> dict[str, bytes]:
    """The `tools/` files of the engine this code runs from, by path. A link counts as a difference."""
    out = {}
    for d, dirs, files in os.walk(ENGINE / "tools"):
        dirs[:] = [x for x in dirs if x != "__pycache__" or os.path.islink(os.path.join(d, x))]
        for name in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            path = os.path.join(d, name)
            rel = os.path.relpath(path, ENGINE)
            out[rel] = b"\0link" if os.path.islink(path) else Path(path).read_bytes()
    return out


LOADABLE = (*importlib.machinery.all_suffixes(), ".pth")  # what Python would import or read from tools/


def installed_engine() -> bool:
    """This code runs from an org's installed engine, merged code installed from GitHub's tip of its day."""
    return ENGINE.name == "engine" and ENGINE.parent.parent == router.okt_data().resolve()


def check_running(src: Commit) -> str:
    """Refuse unless the engine running this install is GitHub's tip, byte for byte, in every path the tip tracks,
    with nothing Python would import besides: then an installer edited in a checkout can't install. Other untracked
    files (.DS_Store) and bytecode in __pycache__ (never read: install runs with its own pycache_prefix) are left
    out. "tip" when it is; "installed" when it is an installed engine, of any org: that installer installs the tip's
    engine and hands over to it."""
    have = running_engine()
    want = {k: v for k, v in src.engine().tree(("tools",)).items() if "__pycache__" not in k.split("/")}
    differ = sorted([k for k in want if have.get(k) != want[k]]
                    + [k for k in have if k not in want and k.endswith(LOADABLE)])
    if not differ:
        return "tip"
    if installed_engine():
        return "installed"
    raise InstallError(f"the engine running this install ({ENGINE / 'tools'}) differs from GitHub's tip "
                       f"{src.sha[:12]} in {', '.join(differ[:5])}{' and more' if len(differ) > 5 else ''}; install "
                       "from a clean checkout of the default branch, or through the installed router "
                       "(`make install-local`)")


# ---------------------------------------------------------------- read-only files

def _check_dir(folder: Path) -> None:
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise InstallError(f"{folder} is not a plain folder; a human looks at it and removes it")


@contextlib.contextmanager
def unlocked(*folders: Path):
    """Open read-only folders (outermost first) for writing, creating them, and lock them again after (0555), even
    when a write fails."""
    opened = []
    try:
        for folder in folders:
            _check_dir(folder)
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(0o755)
            opened.append(folder)
        yield
    finally:
        for folder in reversed(opened):
            with contextlib.suppress(OSError):
                folder.chmod(0o555)


def _same(folder: Path, files: dict[str, bytes]) -> bool:
    return all((folder / n).is_file() and not (folder / n).is_symlink() and (folder / n).read_bytes() == data
               for n, data in files.items())


def _relock(folders: tuple[Path, ...], files: list[Path]) -> bool:
    """Make `files` 0444 and `folders` 0555 again; True when any mode had changed."""
    changed = False
    for p, mode in [(f, 0o444) for f in files] + [(d, 0o555) for d in folders]:
        if not p.is_symlink() and p.exists() and p.stat().st_mode & 0o777 != mode:
            p.chmod(mode)
            changed = True
    return changed


def write_locked(folders: tuple[Path, ...], files: dict[str, bytes]) -> str:
    """Write `files` into the last of `folders`, each whole or not at all, read-only (0444 in 0555 folders)."""
    folder = folders[-1]
    if _same(folder, files):
        return "unchanged, read-only again" if _relock(folders, [folder / n for n in files]) else "unchanged"
    status = "updated" if any((folder / n).exists() for n in files) else "added"
    with unlocked(*folders):
        for name, data in files.items():
            # Write a new file beside the target, lock it, then rename over it. A failed write leaves the previous
            # file in place; a half-written guard would exit 1, which Claude Code doesn't treat as a refusal.
            # mkstemp creates the file itself (O_EXCL), and a rename replaces a planted link without following it.
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{name}.")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                    os.fchmod(f.fileno(), 0o444)
                os.replace(tmp, folder / name)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
    return status


def _removable_roots() -> list[tuple[Path, str]]:
    """(base, folder) pairs: okt's own folders in the XDG folders. The bases are the user's to place, links and
    all; nothing from a base down is ever a link."""
    return [(router.data_home(), "okt"), (router.config_home(), "okt"), (router.cache_home(), "okt")]


def remove_tree(path: Path) -> bool:
    """Delete an installed folder or file, read-only modes and all. Only ever under okt's own folders, and only
    through plain folders: a link anywhere from okt's folder down to the target's parent, or a
    target that resolves outside the folder, is refused. A link that is the target is removed itself, never
    followed."""
    full = Path(os.path.abspath(path))
    for base, rel in _removable_roots():
        base = Path(os.path.abspath(base))
        top = base / rel
        if full == top or top in full.parents:
            break
    else:
        raise InstallError(f"refusing to delete {full}: it is outside okt's folders")
    walk = base
    for part in full.relative_to(base).parts[:-1]:
        walk = walk / part
        if walk.is_symlink():
            raise InstallError(f"refusing to delete {full}: {walk} is a link")
    parent_real, top_real = os.path.realpath(full.parent), os.path.realpath(top)
    if not (full == top or parent_real == top_real or (parent_real + os.sep).startswith(top_real + os.sep)):
        raise InstallError(f"refusing to delete {full}: it resolves outside {top}")
    if not os.path.lexists(full):
        return False
    parent = full.parent
    mode = parent.stat().st_mode & 0o777
    parent.chmod(mode | 0o700)
    try:
        if full.is_symlink() or not full.is_dir():
            full.unlink()
        else:
            for d, dirs, _files in os.walk(full):  # never follows links
                os.chmod(d, 0o755)
                for name in dirs:
                    if not os.path.islink(os.path.join(d, name)):
                        os.chmod(os.path.join(d, name), 0o755)
            shutil.rmtree(full)
    finally:
        if parent.exists():
            parent.chmod(mode)
    return True


# ---------------------------------------------------------------- installing

def install_guard(org: str, files: dict[str, bytes]) -> str:
    """The guard folder holds exactly `files`: anything else found in it is removed."""
    status = write_locked((router.okt_data(), router.org_dir(org), router.guard_dir(org)), files)
    extra = [p for p in router.guard_dir(org).iterdir() if p.name not in files]
    if extra:
        with unlocked(router.okt_data(), router.org_dir(org), router.guard_dir(org)):
            for p in extra:
                remove_tree(p)
        status += f", {len(extra)} other file(s) removed"
    return status


def _plain_tree(folder: Path) -> bool:
    """Nothing under `folder` is a link or anything but files and folders: what install writes."""
    for d, dirs, names in os.walk(folder):
        for name in dirs + names:
            p = os.path.join(d, name)
            if os.path.islink(p) or not (os.path.isdir(p) or os.path.isfile(p)):
                return False
    return True


def _tree_files(folder: Path) -> dict[str, bytes] | None:
    if folder.is_symlink() or not folder.is_dir():
        return None
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()
            and not p.is_symlink()}


def install_engine(org: str, files: dict[str, bytes]) -> str:
    """Put the engine in place as a whole: a new read-only folder, swapped for the old one."""
    target = router.engine_dir(org)
    current = _tree_files(target)
    if current == files and _plain_tree(target):
        folders = [Path(d) for d, _dirs, _files in os.walk(target)]
        loose = _relock((router.okt_data(), router.org_dir(org), *folders),
                        [p for p in target.rglob("*") if p.is_file() and not p.is_symlink()])
        return "unchanged, read-only again" if loose else "unchanged"
    with unlocked(router.okt_data(), router.org_dir(org)):
        new = Path(tempfile.mkdtemp(dir=router.org_dir(org), prefix=".engine."))
        try:
            for rel, data in files.items():
                (new / rel).parent.mkdir(parents=True, exist_ok=True)
                (new / rel).write_bytes(data)
                (new / rel).chmod(0o444)
            for d, _dirs, _files in os.walk(new, topdown=False):
                os.chmod(d, 0o555)
            old = None
            if os.path.lexists(target):
                old = router.org_dir(org) / f".engine.old.{os.getpid()}"
                os.rename(target, old)
            os.rename(new, target)
        except BaseException:
            remove_tree(new)
            raise
        if old is not None:
            remove_tree(old)
    return "added" if current is None else "updated"


version_of = router.version_of


def install_router(data: bytes) -> str:
    """The machine's one router. One from an older engine never replaces a newer one."""
    path = router.router_path()
    installed = version_of(path.read_bytes()) if path.is_file() and not path.is_symlink() else 0
    if installed > version_of(data):
        return f"kept (version {installed} is newer than this engine's {version_of(data)})"
    return write_locked((router.okt_data(),), {path.name: data})


def write_registry(orgs: dict[str, dict]) -> str:
    """The registry: written after everything it points at is installed."""
    text = json.dumps({"schema": router.SCHEMA, "orgs": {o: orgs[o] for o in sorted(orgs)}}, indent=2) + "\n"
    router.parse_registry(json.loads(text))
    return write_locked((router.registry_path().parent,), {router.registry_path().name: text.encode()})


def record_python() -> str:
    """The interpreter the hooks and `make install-local` run, in a read-only file beside the router."""
    return write_locked((router.okt_data(),), {router.PYTHON_RECORD: (hook_python() + "\n").encode()})


def record_git() -> str:
    """The git the router, the guards and the session hook run, in a read-only file beside the router."""
    return write_locked((router.okt_data(),), {router.GIT_RECORD: (hook_git() + "\n").encode()})


def recorded_git() -> str | None:
    try:
        return router.git_record().read_text().strip() or None
    except OSError:
        return None


def _claude(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["claude", *args], capture_output=True, text=True, timeout=60)


def mcp_registration() -> list[str] | None:
    """The `okt` server's command and arguments, from `claude mcp get okt` (its `Command:` and `Args:` lines), or
    None when there is none."""
    r = _claude("mcp", "get", "okt")
    if r.returncode != 0:
        return None
    command = re.search(r"^\s*Command:[ \t]*(.*)$", r.stdout, re.M)
    args = re.search(r"^\s*Args:[ \t]*(.*)$", r.stdout, re.M)
    return [command.group(1).strip() if command else "", *(args.group(1).split() if args else [])]


def register_mcp(no_mcp: bool) -> str:
    cmd = mcp_command()
    if no_mcp:
        return "skipped (--no-mcp)"
    if not shutil.which("claude"):
        return "the `claude` CLI is not on PATH. Register it yourself:\n  " + " ".join(cmd)
    want = cmd[cmd.index("--") + 1:]
    have = mcp_registration()
    if have == want:
        return "already registered as the router"
    if have is not None:  # `claude mcp add` refuses a name that exists: the old one goes, and comes back on failure
        _claude("mcp", "remove", "okt", "-s", "user")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode == 0:
        return "registered as the router (user scope)"
    if have is not None:
        _claude("mcp", "add", "--scope", "user", "okt", "--", *have)
        return f"failed: {r.stderr.strip()}; the previous registration was put back"
    return f"failed: {r.stderr.strip()}"


LOCK = ".lock"  # beside the registry: install and uninstall hold it, so runs for different orgs serialize. Kept.


@contextlib.contextmanager
def registry_lock():
    folder = router.registry_path().parent
    _check_dir(folder)
    lock = folder / LOCK
    if not os.path.lexists(lock):
        with unlocked(folder):
            fd = os.open(lock, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o444)
    else:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def recovered_entries(skip: set[str]) -> dict[str, dict]:
    """Registry entries for the org folders installed under okt_data() that `skip` doesn't name, rebuilt from what
    is installed: the guard's org file gives the manifest directory. Their checkout, repo and commit are unknown
    until each org is registered again; doctor fails them till then."""
    out = {}
    data = router.okt_data()
    for d in sorted(data.iterdir()) if data.is_dir() and not data.is_symlink() else []:
        if d.name in skip or not router.ORG_NAME.fullmatch(d.name) or d.is_symlink() or not d.is_dir():
            continue
        try:
            mdir = json.loads((d / "guard" / guard.ORG_FILE).read_text()).get("manifest_dir")
        except (OSError, ValueError, AttributeError):
            mdir = None
        if not (isinstance(mdir, str) and router.MANIFEST_DIR.fullmatch(mdir)):
            continue  # the router still runs its guard, in every repo
        out[d.name] = {"checkout": None, "repo": None, "manifest_dir": mdir, "commit": None}
    return out


def read_or_recover(org: str) -> tuple[dict[str, dict], list[str]]:
    """The registry, or, when it is unreadable, one rebuilt from the installed folders: the broken file is set
    aside, read-only and timestamped, every other org's installed folders get an entry without a checkout, and
    those orgs, which must be registered again, are named. Without this, an
    unreadable registry refuses in every git repo until a human edits it."""
    try:
        return router.read_registry(missing_ok=True), []
    except router.RegistryError as e:
        path = router.registry_path()
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        aside, n = path.with_name(f"{path.name}.unreadable-{stamp}"), 1
        while os.path.lexists(aside):
            aside, n = path.with_name(f"{path.name}.unreadable-{stamp}-{n}"), n + 1
        with unlocked(path.parent):
            os.rename(path, aside)
            if not aside.is_symlink():
                aside.chmod(0o444)
        rebuilt = recovered_entries({org})
        print(f"registry {path}: unreadable ({e}); set aside as {aside}, read-only")
        if rebuilt:
            print(f"Rebuilt from their installed folders, without a checkout: {', '.join(rebuilt)}. Register again, "
                  f"with `make install-local` in each one's checkout: {', '.join(rebuilt)}")
        return rebuilt, sorted(rebuilt)


def _hand_over(engine: Path, args, sha: str) -> None:
    """Run `engine`'s installer in place of this one, at the tip this one read, so it never asks GitHub again. An
    engine from before `--commit` is run without it, and asks GitHub itself."""
    try:
        takes_commit = b'"--commit"' in (engine / "tools" / "okt_lib" / "cli.py").read_bytes()
    except OSError:
        takes_commit = False
    argv = [sys.executable, "-I", str(engine / "tools" / "okt"), "install-local",
            *(["--commit", sha] if takes_commit else []),
            *(["--settings", args.settings] if args.settings else []), *(["--no-mcp"] if args.no_mcp else []),
            *(["--org", args.org] if _flag_org(args) else []),
            *(["--register"] if _flag_register(args) else [])]
    sys.stdout.flush()
    os.execve(sys.executable, argv, {**os.environ, "OKT_ROOT": str(core.ROOT)})


def cmd_install_local(args) -> int:
    """Install everything from GitHub's tip, then write the registry that points at it, then the hooks: a failure at
    any point leaves the previous registry, and the next install finishes the work."""
    settings = Path(args.settings) if args.settings else user_settings_path()
    if not (_flag_org(args) or _flag_register(args)):
        core.org()  # an invalid config of the checkout installing itself stops here, before anything is written
    # Handed over, the engine at the tip is already in place: say so when this installer stops.
    handed = isinstance(getattr(args, "commit", None), str) and installed_engine()
    unchanged = ("Only the engine was installed; the registry is as it was, and `make install-local` finishes the "
                 "install" if handed else "Nothing was changed")
    try:
        hook_git()
    except InstallError as e:  # no later run finishes this one
        print(f"okt install-local: {e}.", file=sys.stderr)
        return 1
    try:
        _load_settings(settings)
        check_shell_paths()
        try:
            known = router.read_registry(missing_ok=True)
        except router.RegistryError:
            known = {}
        o, src = install_target(args, known)
        plan = planned(src, o)
    except (InstallError, ValueError, OSError) as e:
        print(f"okt install-local: {e}. {unchanged}.", file=sys.stderr)
        return 1
    try:
        with registry_lock():
            try:
                orgs = router.read_registry(missing_ok=True)
            except router.RegistryError:
                orgs = {}  # set aside below, once this install is known to go ahead
            try:
                running = check_running(src)
                clash = sorted(k for k, v in orgs.items() if k != o.org and v["manifest_dir"] == o.manifest_dir)
                if clash:
                    raise InstallError(f"{', '.join(clash)} already use{'s' if len(clash) == 1 else ''} the "
                                       f"manifest directory {o.manifest_dir}; each org needs its own")
                # The registry's repo, or, for an entry recovered without one or an unreadable registry, the one
                # its installed guard names.
                before = orgs.get(o.org)
                known = before and before["repo"] or installed_repo(o.org)
                if known and known.lower() != o.repo.lower():
                    where = before and before["checkout"]
                    raise InstallError(
                        f"{o.org} is registered from github.com/{known}{f' ({where})' if where else ''}, and this "
                        f"checkout's content repo is github.com/{o.repo}. To point {o.org} at it on purpose, a human "
                        f"runs `tools/okt uninstall-local` in {where or f'a checkout of github.com/{known}'} first, "
                        "then installs here")
                if running == "installed" and _flag_commit(args):
                    raise InstallError(f"the engine handed over to ({ENGINE}) is not GitHub's tip {src.sha[:12]}")
            except InstallError as e:
                print(f"okt install-local: {e}. {unchanged.replace('changed', 'installed')}.", file=sys.stderr)
                return 1
            if running == "installed":
                # The tip's engine first, then its installer does the rest at the same commit.
                was = (orgs.get(o.org) or {}).get("commit")
                print(f"{o.org} engine {router.engine_dir(o.org)}: {install_engine(o.org, plan['engine'])} "
                      f"(GitHub's tip {f'moved from {was[:12]} to' if was and was != plan['commit'] else 'is'} "
                      f"{plan['commit'][:12]}); its installer finishes")
                _hand_over(router.engine_dir(o.org), args, plan["commit"])
            orgs, _others = read_or_recover(o.org)
            return _install(o, plan, orgs, settings, args)
    except (OSError, ValueError, InstallError, router.RegistryError) as e:
        print(f"okt install-local: {e}", file=sys.stderr)
        return 1


def _install(o, plan: dict, orgs: dict[str, dict], settings: Path, args) -> int:
    before = orgs.get(o.org)
    if before and before["checkout"] != str(core.ROOT):
        print(f"{o.org} was registered from {before['checkout'] or 'an unknown checkout'}; it is now {core.ROOT}")
    entry = {"checkout": str(core.ROOT), "repo": o.repo, "manifest_dir": o.manifest_dir, "commit": plan["commit"]}
    # The files the hooks run first, then the registry that points at them, then the hooks that read it.
    print(f"{o.org} engine {router.engine_dir(o.org)}: {install_engine(o.org, plan['engine'])}")
    print(f"{o.org} org guard {router.guard_dir(o.org)}: {install_guard(o.org, plan['guard'])}")
    print(f"router {router.router_path()}: {install_router(plan['router'])}")
    print(f"interpreter {router.python_record()}: {record_python()} ({hook_python()})")
    print(f"git {router.git_record()}: {record_git()} ({hook_git()})")
    print(f"registry {router.registry_path()}: {write_registry({**orgs, o.org: entry})}")
    print(f"hooks in {settings}: {install_hook(settings)}")
    print(f"MCP server `okt`: {register_mcp(args.no_mcp)}")
    print(f"Installed {o.org} at {plan['commit']}. Open Claude Code in any repo; run `okt doctor` there to check.")
    return 0


def cmd_uninstall_local(args) -> int:
    """Remove this org from the registry with its installed files and caches; with no org left, the hooks, the MCP
    registration, the router, the interpreter and git records, and any org folder no registry names (an engine a
    failed hand-over left) too. Another org's installed folders always keep an entry, the hooks and the router: the
    registry is never emptied while they remain."""
    settings = Path(args.settings) if args.settings else user_settings_path()
    org = core.org().org
    try:
        with registry_lock():
            orgs, _others = read_or_recover(org)
            rest = {k: v for k, v in orgs.items() if k != org}
            rest.update(recovered_entries({org, *rest}))
            if rest:
                print(f"registry: {org} {'removed' if org in orgs else 'was not registered'}; "
                      f"{', '.join(sorted(rest))} stay{'s' if len(rest) == 1 else ''}")
                write_registry(rest)
                print(f"hooks in {settings}: {install_hook(settings)}")
            else:
                # Hooks first: they must never outlive the registry they read.
                print(f"hooks in {settings}: {remove_hooks(settings)}")
                print(f"registry {router.registry_path()}: "
                      f"{'removed' if remove_tree(router.registry_path()) else 'absent'}")
            print(f"{org} engine and guard: {'removed' if remove_tree(router.org_dir(org)) else 'absent'}")
            print(f"{org} caches: {'removed' if remove_tree(router.org_cache(org)) else 'absent'}")
            if not rest:
                data = router.okt_data()
                for d in sorted(data.iterdir()) if data.is_dir() and not data.is_symlink() else []:
                    if router.ORG_NAME.fullmatch(d.name) and d.is_dir() and not d.is_symlink():
                        print(f"{d.name}, registered nowhere: {'removed' if remove_tree(d) else 'absent'}")
                print(f"router: {'removed' if remove_tree(router.router_path()) else 'absent'}")
                remove_tree(router.python_record())
                remove_tree(router.git_record())
                # The registry's folder stays: it holds the lock another install may be waiting on.
                for folder in (router.okt_data(), router.cache_home() / "okt"):
                    if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                        remove_tree(folder)
                have = mcp_registration() if not args.no_mcp and shutil.which("claude") else None
                if have and str(router.router_path()) in have:
                    _claude("mcp", "remove", "okt", "-s", "user")
                    print("MCP server `okt`: removed")
    except (OSError, ValueError, InstallError, router.RegistryError) as e:
        print(f"okt uninstall-local: {e}", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- the edit hook

def sessions_dir() -> Path:
    return router.org_cache(core.org().org) / "sessions"


def in_org(repo: str | None, top: Path | None) -> bool:
    """The same scope as the session-start hook: an org repo by origin, or one that carries the manifest directory."""
    o = core.org()
    return bool(repo and repo.split("/")[0] == o.org) or bool(top and (top / o.manifest_dir).is_dir())


def cmd_hook_edit(args) -> int:
    """PreToolUse hook for file edits. Reads the hook JSON on stdin and, when the file matches an org rule's
    `path:` trigger, hands that rule to the agent once per session. Silent, and never blocks, otherwise."""
    from .graph import load_graph
    from .query import touch_text
    try:
        event = json.loads(sys.stdin.read() or "{}")
        file_path = (event.get("tool_input") or {}).get("file_path")
        cwd = event.get("cwd") or os.getcwd()
        if not file_path:
            return 0
        r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5)
        top = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
        repo = core.detect_repo(cwd)
        if top is None or not in_org(repo, top):
            return 0
        try:
            rel_path = str(Path(file_path).resolve().relative_to(top.resolve()))
        except ValueError:
            return 0  # the file is outside this repo
        session = "".join(c for c in str(event.get("session_id", "")) if c.isalnum() or c in "-_")[:80] or "nosession"
        state = sessions_dir() / f"{session}.json"
        seen = set(json.loads(state.read_text())) if state.exists() else set()
        before = set(seen)
        text = touch_text(load_graph(), repo, rel_path, seen)
        if not text:
            return 0
        if seen != before:
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps(sorted(seen)))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}))
    except Exception:  # a context hook must never get in the way of an edit
        return 0
    return 0


# ---------------------------------------------------------------- doctor

def _mcp_handshake(directory: str, timeout: int = 20) -> tuple[bool, str]:
    """Start the MCP server as Claude Code would in `directory`: the router when installed, else this checkout's."""
    server = router.router_path()
    cmd = [sys.executable, "-I", str(server if server.is_file() else core.ROOT / "tools" / "okt-mcp")]
    cmd += ["mcp"] if server.is_file() else []
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=directory, timeout=timeout,
                           input="\n".join(json.dumps(m) for m in msgs) + "\n")
        replies = {m.get("id"): m for m in map(json.loads, r.stdout.splitlines())}
        n = len(replies[2]["result"]["tools"])
        return True, f"answers initialize and lists {n} tools here"
    except (subprocess.TimeoutExpired, OSError, KeyError, json.JSONDecodeError) as e:
        return False, f"did not answer: {e}"


def last_sync(checkout: Path) -> str | None:
    stamps = []
    for p in (checkout / "catalog").glob("*/_sync.json"):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            stamps.append(json.loads(p.read_text()).get("synced_at"))
    stamps = [s for s in stamps if isinstance(s, str)]
    return max(stamps) if stamps else None


def org_checks(org: str, entry: dict, check) -> None:
    """One registered org: its checkout, its installed commit against GitHub's tip, its installed files against
    that commit (read as raw objects checked against their ids, like install), and its catalog's age."""
    if entry["checkout"] is None:
        check(False, f"{org}: checkout", "unknown: rebuilt from its installed folders when the registry was "
              "unreadable; run `make install-local` in its knowledge tree to register it again")
        return
    checkout = Path(entry["checkout"])
    if not (checkout / ORG_CONFIG).is_file():
        check(False, f"{org}: checkout", f"{checkout} is gone; run `make install-local` in the org's checkout")
        return
    check(True, f"{org}: checkout", str(checkout))
    try:
        tip = github_tip(entry["repo"])
        check(tip == entry["commit"] or None, f"{org}: installed commit",
              f"{entry['commit'][:12]}, GitHub's tip" if tip == entry["commit"] else
              f"{entry['commit'][:12]}, GitHub's tip is {tip[:12]}; fetch, then run `make install-local` in {checkout}")
    except InstallError as e:
        check(None, f"{org}: installed commit", f"{entry['commit'][:12]}; cannot compare: {e}")
    try:
        commit = Commit(entry["commit"], checkout)
        if not commit.exists():
            raise InstallError(f"commit {entry['commit'][:12]} is not in {checkout}")
        commit = commit.engine()
        want_guard = {guard.ORG_FILE: json.dumps({"org": org, "manifest_dir": entry["manifest_dir"],
                                                   "repo": entry["repo"]}, indent=2).encode() + b"\n",
                      "guard.py": commit.read(GUARD_FILE)}
        ok = _same(router.guard_dir(org), want_guard)
        check(ok, f"{org}: org guard", "matches the installed commit" if ok else
              f"differs from the installed commit: {router.guard_dir(org)}; run `make install-local` in {checkout}")
        ok = _tree_files(router.engine_dir(org)) == commit.tree(ENGINE_PATHS)
        check(ok, f"{org}: engine", "matches the installed commit" if ok else
              f"differs from the installed commit: {router.engine_dir(org)}; run `make install-local` in {checkout}")
    except InstallError as e:
        check(False, f"{org}: installed files", f"cannot check: {e}")
    loose = writable(router.org_dir(org))
    check(not loose, f"{org}: read-only", "every installed file and folder" if not loose else
          f"writable: {', '.join(loose[:3])}{' and more' if len(loose) > 3 else ''}; run `make install-local` in "
          f"{checkout}")
    sync_check(f"{org}: last sync", checkout, check)


def writable(*paths: Path) -> list[str]:
    """What under `paths` (links not followed) anyone could write: an installed file must be 0444, a folder 0555."""
    out = []
    for top in paths:
        if not os.path.lexists(top):
            continue
        walk = [(str(top), [], [])] if not top.is_dir() or top.is_symlink() else os.walk(top)
        for d, dirs, files in walk:
            for p in [d, *(os.path.join(d, n) for n in dirs + files)]:
                if not os.path.islink(p) and os.lstat(p).st_mode & 0o222 and p not in out:
                    out.append(p)
    return out


def sync_check(label: str, checkout: Path, check) -> None:
    synced = last_sync(checkout)
    if synced is None:
        check(None, label, "never: run `make sync`")
    else:
        days = (dt.date.today() - dt.date.fromisoformat(synced[:10])).days
        check(days <= 10 or None, label, f"{days} day(s) ago" + ("; run `make sync`" if days > 10 else ""))


def python_checks(check) -> None:
    """The recorded interpreter: there, outside the home folder, and running."""
    python = recorded_python()
    if python is None:
        check(False, "interpreter", f"none recorded in {router.python_record()}; run `make install-local`")
        return
    if not os.path.isfile(python):
        check(False, "interpreter", f"{python}, which the hooks run, is missing: every guarded call fails closed "
              "until a human runs `make install-local` with an installed Python")
        return
    try:
        ran = subprocess.run([python, "-I", "-c", "pass"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ran = False
    check(ran and not _under_home(python), "interpreter", f"{python}" + (
        "" if ran and not _under_home(python) else " does not run" if not ran else " is under your home folder")
        + ("" if ran and not _under_home(python) else "; run `make install-local` with an installed Python"))


def git_checks(check) -> None:
    """The recorded git: there and running. The hooks fall back to PATH's when it is not."""
    git = recorded_git()
    try:
        ran = bool(git) and subprocess.run([git, "--version"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ran = False
    check(ran, "git", f"{git}" if ran else f"{git or 'none recorded'} in {router.git_record()} does not run; the "
          "hooks use the git on PATH until a human runs `make install-local`")


def cmd_doctor(args) -> int:
    from .graph import build
    results: list[tuple[str, str, str]] = []  # (mark, check, detail)

    def check(ok: bool | None, name: str, detail: str):
        results.append(("ok  " if ok else "warn" if ok is None else "FAIL", name, detail))

    check(True, "knowledge tree checkout", str(core.ROOT))
    try:
        orgs = router.read_registry(missing_ok=True)
        check(bool(orgs) or None, "registry", f"{router.registry_path()}: {', '.join(sorted(orgs))}" if orgs else
              f"no org registered in {router.registry_path()}; run `make install-local`")
    except router.RegistryError as e:
        check(False, "registry", f"{e}; every git repo refuses tool calls until a human runs `make install-local`")
        orgs = {}
    env_home = os.environ.get("OKT_HOME")
    homes = {str(Path(e["checkout"]).resolve()) for e in orgs.values() if e["checkout"]} | {str(core.ROOT.resolve())}
    check(None if not env_home else str(Path(env_home).resolve()) in homes, "OKT_HOME",
          env_home or "not set in this shell (the session hook sets it in Claude Code sessions)")
    try:
        g, errors, warnings, _ = build()
        check(not errors, "graph builds from tree/ and catalog/", f"{len(g.entities)} entities, {len(errors)} error(s), "
              f"{len(warnings)} warning(s)"
              + ("; run `okt validate`" if errors or warnings else ""))
        for w in core.org().warnings:
            check(None, "org config", w)
    except Exception as e:  # doctor reports, never crashes
        check(False, "build", f"{type(e).__name__}: {e}")
        g = None
    if g is not None:
        repo = core.detect_repo(args.dir or ".")
        r = g.repo(repo)
        if repo is None:
            check(None, "current repo", "not a git checkout with an origin")
        elif r is None:
            check(None, "current repo", f"{repo} is not in the graph (sync it, or publish {core.org().manifest_dir}/repo.yaml)")
        else:
            check(True if r.get("node") else None, "current repo",
                  f"{repo}: {r['status']}, node `{r.get('node') or 'none (unregistered)'}`")
    if core.org().org not in orgs:
        check(False, "this checkout's org", f"{core.org().org} is not registered on this machine; a human runs "
              "`make install-local` here")
        sync_check("last sync", core.ROOT, check)
    for org in sorted(orgs):
        org_checks(org, orgs[org], check)
    server = router.router_path()
    if orgs or server.exists():
        check(server.is_file() or False, "router", f"{server}, version {version_of(server.read_bytes())}"
              if server.is_file() else f"{server} is missing; run `make install-local`")
        loose = writable(router.okt_data() / "router.py", router.python_record(), router.registry_path(),
                         router.registry_path().parent, router.okt_data())
        loose = [p for p in loose if not p.startswith(str(router.okt_data()) + os.sep)
                 or p.endswith(("router.py", router.PYTHON_RECORD))]
        check(not loose, "router and registry read-only", "yes" if not loose else
              f"writable: {', '.join(loose[:3])}; run `make install-local`")
        python_checks(check)
        git_checks(check)
        check(True, "install command", f"{install_command()}: what `make install-local` runs; in a checkout you "
              "do not trust, run it directly instead of make")
    settings = user_settings_path()
    for args_, st in hook_state(settings):
        check(st == "present" or None, f"hook `router.py {args_}`", f"{st} in {settings}"
              + ("" if st == "present" else "; run `make install-local`"))
    ok, detail = _mcp_handshake(args.dir or ".")
    check(ok, "MCP server", detail)
    if shutil.which("claude"):
        have = mcp_registration()
        ours = have is not None and str(server) in have
        check(ours or None, "MCP registration", "the router" if ours else
              ("registered, but not as the router" if have is not None else "not registered")
              + "; run `make install-local`")
    for mark, name, detail in results:
        print(f"[{mark}] {name}: {detail}")
    return 1 if any(m == "FAIL" for m, _n, _d in results) else 0
