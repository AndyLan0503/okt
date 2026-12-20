"""okt's router: the one program Claude Code's user settings run, for every org registered on this machine.

    python3 router.py session        SessionStart: the org context of the session's repo
    python3 router.py edit           PreToolUse on file edits: rules whose path triggers match
    python3 router.py guard bash     PreToolUse on shell commands: every registered org's guard
    python3 router.py guard paths    PreToolUse on file edits: every registered org's guard
    python3 router.py mcp            the `okt` MCP server of the working directory's org
    python3 router.py install-local  run in an org's checkout: an installed installer (`make install-local`)

The hooks in user settings run it with the interpreter install recorded, isolated (`-I`).

`okt install-local` copies this file to `$XDG_DATA_HOME/okt/router.py` (one per machine) and registers the org in
`$XDG_CONFIG_HOME/okt/orgs.json`. Each org's engine and guard are installed under `$XDG_DATA_HOME/okt/<org>/`
from the commit GitHub says is the tip of the org's content repo, so nothing here runs a checkout's working tree
(docs/MULTI-ORG.md, "One machine, several orgs").

A directory's org is the owner of its origin when that is a registered org, else a registered org whose manifest
directory the repo carries, else none. Outside every org, `session` and `edit` print nothing and `mcp` serves no
tools. The guard fails closed: a missing or broken guard refuses in its org's repos, a router error refuses in
every git repo, and an unreadable registry refuses in every git repo. It runs every installed guard, registered or
not. "In a repo" covers the cwd and every directory the command `cd`s into, and a git error or timeout while finding
a repo's org counts as being in every org. Finding the orgs and running their guards share one deadline inside the
hook's timeout; what is unresolved at the deadline refuses. Every Python process it starts is this interpreter in
isolated mode (`-I`), and git is the one install recorded, so neither PATH nor the user's site-packages decide what
runs. The interpreter and git are trusted as installed (docs/MULTI-ORG.md, "What this holds against").

This file is self-contained and standard library only, so the copy runs without any checkout.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Raised when this file changes in a way an older copy can't stand in for; install never replaces a newer router.
ROUTER_VERSION = 5

ORG_NAME = re.compile(r"(?![^/]*--)[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?")  # as okt_lib/org.py
MANIFEST_DIR = re.compile(r"\.[a-z0-9][a-z0-9-]{0,30}")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
SESSION_HOOK = "templates/consumer/.agents/hooks/org-context.sh"  # inside an installed engine
SHA = re.compile(r"[0-9a-f]{40}")
REFUSED = 2
GUARD_DEADLINE = 20  # seconds for every org's guard together; the hook's timeout is 30
GIT_TIMEOUT = 3
PYTHON = [sys.executable, "-I"]  # isolated: no PYTHON* variables, no user site-packages, no script folder
PYTHON_RECORD = "python.path"  # in okt_data(): the interpreter the hooks and `make install-local` run
GIT_RECORD = "git.path"  # in okt_data(): the git the router, the guards, the installer and the session hook run
SCHEMA = 1
ENTRY = {"checkout", "repo", "manifest_dir", "commit"}


# ---------------------------------------------------------------- where things are

def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")


def registry_path() -> Path:
    return config_home() / "okt" / "orgs.json"


def okt_data() -> Path:
    return data_home() / "okt"


def router_path() -> Path:
    return okt_data() / "router.py"


def org_dir(org: str) -> Path:
    return okt_data() / org


def engine_dir(org: str) -> Path:
    return org_dir(org) / "engine"


def guard_dir(org: str) -> Path:
    return org_dir(org) / "guard"


def org_cache(org: str) -> Path:
    return cache_home() / "okt" / org


def python_record() -> Path:
    return okt_data() / PYTHON_RECORD


def git_record() -> Path:
    return okt_data() / GIT_RECORD


def git() -> str:
    """git as install recorded it, by its absolute path; from PATH when nothing is recorded, or the recorded one is
    gone (doctor reports it)."""
    try:
        recorded = git_record().read_text().strip()
    except OSError:
        recorded = ""
    return recorded if os.path.isabs(recorded) and os.path.isfile(recorded) and os.access(recorded, os.X_OK) else "git"


# ---------------------------------------------------------------- the registry

class RegistryError(Exception):
    pass


def parse_registry(data) -> dict[str, dict]:
    """{org: {checkout, repo, manifest_dir, commit}}, checked whole: a registry with one bad entry is unreadable. An entry rebuilt from the installed folders, when the registry was unreadable, has
    no checkout, repo or commit (null) until its org is registered again."""
    if not (isinstance(data, dict) and data.get("schema") == SCHEMA and isinstance(data.get("orgs"), dict)
            and set(data) == {"schema", "orgs"}):
        raise RegistryError(f"not a schema {SCHEMA} registry")
    for org, entry in data["orgs"].items():
        if not (isinstance(org, str) and ORG_NAME.fullmatch(org) and isinstance(entry, dict) and set(entry) == ENTRY
                and (entry["checkout"] is None or isinstance(entry["checkout"], str) and os.path.isabs(entry["checkout"]))
                and (entry["repo"] is None or isinstance(entry["repo"], str) and REPO.fullmatch(entry["repo"]))
                and isinstance(entry["manifest_dir"], str) and MANIFEST_DIR.fullmatch(entry["manifest_dir"])
                and (entry["commit"] is None or isinstance(entry["commit"], str) and SHA.fullmatch(entry["commit"]))):
            raise RegistryError(f"entry {org!r} is not valid")
    return data["orgs"]


def read_registry(missing_ok: bool = False) -> dict[str, dict]:
    """The registry; RegistryError when it is missing (unless `missing_ok`) or not a valid one."""
    path = registry_path()
    try:
        text = path.read_bytes().decode()
    except UnicodeDecodeError:
        raise RegistryError(f"{path} is not UTF-8") from None
    except FileNotFoundError:
        if missing_ok:
            return {}
        raise RegistryError(f"{path} is missing") from None
    except OSError as e:
        raise RegistryError(f"cannot read {path}: {e}") from None
    try:
        return parse_registry(json.loads(text))
    except ValueError:
        raise RegistryError(f"{path} is not valid JSON") from None
    except RegistryError as e:
        raise RegistryError(f"{path}: {e}") from None


# ---------------------------------------------------------------- routing

class GitError(Exception):
    """git failed or timed out: what it would have said is unknown."""


class Deadline(Exception):
    """The guard's deadline passed before the orgs a call touches were known."""


def _git(cwd: str, *args: str, absent: str = "", deadline: float | None = None) -> str:
    """git's answer, "" when its error output carries `absent` (a plain no), GitError for any other failure."""
    timeout = GIT_TIMEOUT
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise Deadline()
    try:
        try:
            r = subprocess.run([git(), "-C", cwd, *args], capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except OSError:  # the recorded git does not run: PATH's
            r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError(str(e)) from None
    if r.returncode == 0:
        return r.stdout.strip()
    if absent and absent in r.stderr:
        return ""
    raise GitError(r.stderr.strip() or f"exit {r.returncode}")


def toplevel(directory: str, deadline: float | None = None) -> str:
    """The repo `directory` is in, "" when it is in none; GitError when git can't say."""
    return _git(directory, "rev-parse", "--show-toplevel", absent="not a git repository", deadline=deadline)


def in_a_repo(directory: str) -> bool:
    """For failing closed: a directory counts as in a repo unless git says plainly it is not."""
    try:
        return bool(toplevel(directory))
    except GitError:
        return True


def owner_of(url: str) -> str:
    m = re.search(r"github\.com[:/]+([^/]+)/", url)
    return m.group(1).lower() if m else ""


def find_orgs(directory: str, mdirs: dict[str, str | None], deadline: float | None = None) -> list[str]:
    """Every org in `mdirs` ({org: manifest directory}) that `directory` belongs to: its origin's owner, and each
    org whose manifest directory the repo carries. When git fails or times out, every org: the guard treats an
    unknown repo as each org's. An org whose manifest directory is unknown (None) counts in every repo."""
    try:
        top = toplevel(directory, deadline)
        if not top:
            return []
        owner = owner_of(_git(directory, "remote", "get-url", "origin", absent="No such remote", deadline=deadline))
    except GitError:
        return sorted(mdirs)
    return sorted({owner} & set(mdirs) | {o for o, m in mdirs.items() if m is None or (Path(top) / m).is_dir()})


def find_org(directory: str, orgs: dict[str, dict], strict: bool = False) -> str | None:
    """The org whose context, edit rules and MCP server `directory` gets: its origin's owner when registered, else
    the first org whose manifest directory it carries, else None. When git fails: None, or with `strict`
    GitError."""
    try:
        top = toplevel(directory)
        if not top:
            return None
        owner = owner_of(_git(directory, "remote", "get-url", "origin", absent="No such remote"))
    except GitError:
        if strict:
            raise
        return None
    if owner in orgs:
        return owner
    return next((o for o in sorted(orgs) if (Path(top) / orgs[o]["manifest_dir"]).is_dir()), None)


def nearest_dir(path: str) -> str:
    while path and not os.path.isdir(path) and path != os.path.dirname(path):
        path = os.path.dirname(path)
    return path


def touched_dirs(kind: str, event: dict, cwd: str) -> list[str]:
    """The directories a tool call acts in, each once: its cwd, and what a command `cd`s or `git -C`s into, or the
    edited files' directories (the same scope the guard applies)."""
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    dirs = [cwd]
    if kind == "bash":
        command = tool_input.get("command")
        found = re.findall(r"(?:\bcd|\bpushd|\bgit\s+(?:\S+\s+)*?-C)\s+(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)",
                           command) if isinstance(command, str) else []
        for raw in found:
            d = os.path.expanduser(os.path.expandvars(raw.strip("'\"")))
            dirs.append(nearest_dir(d if os.path.isabs(d) else os.path.join(cwd, d)))
    else:
        for key in ("file_path", "notebook_path", "path"):
            value = tool_input.get(key)
            for f in value.split("\n") if isinstance(value, str) else []:
                if f:
                    full = f if os.path.isabs(f) else os.path.join(cwd, f)
                    dirs.append(nearest_dir(os.path.dirname(os.path.realpath(full))))
    return list(dict.fromkeys(dirs))


def engine_state(org: str, entry: dict) -> str | None:
    """Why the org's installed engine can't run, or None when it can."""
    if entry["checkout"] is None:
        return (f"the {org} org was recovered from its installed folders without its checkout; a human runs "
                "`make install-local` in its knowledge tree")
    if not (engine_dir(org) / "tools" / "okt").is_file():
        return f"the {org} engine is not installed. A human runs `make install-local` in {entry['checkout']}"
    return None


def _engine_env(org: str, entry: dict) -> dict:
    return {**os.environ, "OKT_ROOT": entry["checkout"], "OKT_HOME": entry["checkout"],
            "OKT_ENGINE": str(engine_dir(org)), "OKT_ORG": org, "OKT_MANIFEST_DIR": entry["manifest_dir"],
            **({"OKT_REPO": entry["repo"]} if entry.get("repo") else {}),
            "OKT_PYTHON": sys.executable, "OKT_GIT": git()}


def _event(raw: str) -> dict:
    try:
        event = json.loads(raw or "{}")
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _cwd(event: dict) -> str:
    cwd = event.get("cwd")
    if isinstance(cwd, str) and os.path.isdir(cwd):
        return cwd
    try:
        return os.getcwd()
    except OSError:  # the working directory is gone
        return "/"


def _orgs_or_none() -> dict[str, dict]:
    try:
        return read_registry(missing_ok=True)
    except RegistryError:
        return {}


# ---------------------------------------------------------------- the hooks

def session(raw: str) -> int:
    """Print the org context of the session's repo by running its org's installed session hook."""
    event = _event(raw)
    directory = os.environ.get("CLAUDE_PROJECT_DIR") or _cwd(event)
    try:
        orgs = read_registry()
    except RegistryError as e:
        if in_a_repo(directory):
            print(f"Warning: okt's registry is unreadable ({e}). Every tool call in a git repo is refused until a "
                  "human runs `make install-local` in an org's knowledge tree.")
        return 0
    try:
        org = find_org(directory, orgs, strict=True)
    except GitError as e:
        print(f"Org context unavailable: git could not say which repo {directory} is ({e}).")
        return 0
    if org is None:
        return 0
    why = engine_state(org, orgs[org])
    if why:
        print(f"Org context unavailable: {why}.")
        return 0
    hook = engine_dir(org) / SESSION_HOOK
    try:
        subprocess.run(["/bin/bash", str(hook)], env={**_engine_env(org, orgs[org]), "CLAUDE_PROJECT_DIR": directory},
                       cwd=directory, stdin=subprocess.DEVNULL, timeout=85)
    except (OSError, subprocess.TimeoutExpired):
        print(f"Org context unavailable: the {org} session hook failed.")
    return 0


def edit(raw: str) -> int:
    """Hand the edit to the org's installed `okt hook edit`. Never blocks."""
    orgs = _orgs_or_none()
    org = find_org(_cwd(_event(raw)), orgs)
    if org is None or engine_state(org, orgs[org]):
        return 0
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        r = subprocess.run([*PYTHON, str(engine_dir(org) / "tools" / "okt"), "hook", "edit"], input=raw,
                           capture_output=True, text=True, env=_engine_env(org, orgs[org]), timeout=9)
        sys.stdout.write(r.stdout)
    return 0


def refuse(reason: str) -> int:
    print(f"Blocked by okt's router: {reason}.\nIf this is genuinely needed, stop and ask a human to do it.",
          file=sys.stderr)
    return REFUSED


def guard(kind: str, raw: str) -> int:
    """Run every installed org guard on the tool call, and refuse when any refuses. Any failure of its own refuses
    whenever the call touches a git repo."""
    deadline = time.monotonic() + GUARD_DEADLINE
    event, cwd, dirs = {}, "/", []
    try:
        event = _event(raw)
        cwd = _cwd(event)
        dirs = touched_dirs(kind, event, cwd)
        try:
            orgs = read_registry()
        except RegistryError as e:
            if any(in_a_repo(d) for d in dirs):
                return refuse(f"the okt registry is unreadable ({e}); a human runs `make install-local` in an "
                              "org's knowledge tree, which sets the broken file aside and registers that org again")
            return run_guards(kind, raw, cwd, dirs, {}, deadline)  # every installed guard still protects itself
        return run_guards(kind, raw, cwd, dirs, orgs, deadline)
    except Deadline:
        return refuse("finding the orgs this call touches took longer than the hook may wait")
    except Exception as e:  # a routing mistake must not let a tool call in a repo through
        try:
            inside = any(in_a_repo(d) for d in (dirs or [cwd]))
        except Exception:
            inside = True
        if inside:
            return refuse(f"the router failed ({type(e).__name__}: {e})")
        return 0


def _run_guard(path: Path, kind: str, raw: str, cwd: str, deadline: float) -> tuple[int | None, str]:
    try:
        r = subprocess.run([*PYTHON, str(path), kind], input=raw, capture_output=True, text=True, cwd=cwd,
                           timeout=max(0.1, deadline - time.monotonic()))
        return r.returncode, r.stderr
    except subprocess.TimeoutExpired:
        return None, "it did not answer in time"
    except OSError as e:
        return None, str(e)


def installed_guards(orgs: dict[str, dict]) -> dict[str, str | None]:
    """{org: manifest directory} for every org with a guard folder under okt_data(), registered or not: an
    unregistered one (left by a registry that was set aside) names its org and manifest directory in org.json, and
    one whose org.json can't be read counts in every repo (None)."""
    out: dict[str, str | None] = {o: e["manifest_dir"] for o, e in orgs.items()}
    with contextlib.suppress(OSError):
        for d in okt_data().iterdir():
            if d.name in out or not ORG_NAME.fullmatch(d.name) or not (d / "guard" / "guard.py").is_file():
                continue
            try:
                data = json.loads((d / "guard" / "org.json").read_text())
                mdir = data.get("manifest_dir") if data.get("org") == d.name else None
            except (OSError, ValueError, AttributeError):
                mdir = None
            out[d.name] = mdir if isinstance(mdir, str) and MANIFEST_DIR.fullmatch(mdir) else None
    return out


def run_guards(kind: str, raw: str, cwd: str, dirs: list[str], orgs: dict[str, dict], deadline: float) -> int:
    """Each org's guard, all at once. A refusal from any guard stands; a missing, broken or late guard
    refuses in its org's repos, and in any repo that belongs to it among others."""
    mdirs = installed_guards(orgs)
    touched = {o for d in dirs for o in find_orgs(d, mdirs, deadline)}
    for org in sorted(touched):
        if not (guard_dir(org) / "guard.py").is_file():
            return refuse(f"the {org} org guard is not installed; a human runs `make install-local` in "
                          f"{(orgs.get(org) or {}).get('checkout') or 'its knowledge tree'}")
    present = [o for o in sorted(mdirs) if (guard_dir(o) / "guard.py").is_file()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(present))) as pool:
        futures = {o: pool.submit(_run_guard, guard_dir(o) / "guard.py", kind, raw, cwd, deadline) for o in present}
        results = {o: f.result() for o, f in futures.items()}
    for org in present:
        code, err = results[org]
        if code == REFUSED:
            sys.stderr.write(err)
            return REFUSED
    for org in present:
        code, err = results[org]
        if code != 0 and org in touched:
            where = (orgs.get(org) or {}).get("checkout") or "its knowledge tree"
            return refuse(f"the {org} org guard is broken ({(err.strip().splitlines() or ['no output'])[-1]}); "
                          f"a human runs `make install-local` in {where}")
    return 0


# ---------------------------------------------------------------- the MCP server

def mcp() -> int:
    """Become the org's installed MCP server, or serve one with no tools outside every org, or when the org's
    engine is missing (saying why)."""
    orgs = _orgs_or_none()
    org = find_org(_cwd({}), orgs)
    why = engine_state(org, orgs[org]) if org else None
    if org and not why:
        os.execve(sys.executable, [*PYTHON, str(engine_dir(org) / "tools" / "okt-mcp")], _engine_env(org, orgs[org]))
    why = f"This server has no tools: {why}." if why else None
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or msg.get("id") is None:
            continue
        method = msg.get("method")
        if method == "initialize":
            asked = (msg.get("params") or {}).get("protocolVersion")
            result = {"protocolVersion": asked if isinstance(asked, str) else "2025-06-18",
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "okt", "version": f"router-{ROUTER_VERSION}"}}
            if why:
                result["instructions"] = why
            reply = {"result": result}
        elif method == "tools/list":
            reply = {"result": {"tools": []}}
        elif method == "ping":
            reply = {"result": {}}
        else:
            reply = {"error": {"code": -32601, "message": "no okt tools outside a registered org"}}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **reply}) + "\n")
        sys.stdout.flush()
    return 0


# ---------------------------------------------------------------- install-local

def version_of(source: bytes) -> int:
    m = re.search(rb"^ROUTER_VERSION = (\d+)$", source, re.M)
    return int(m.group(1)) if m else 0


def installed_engines() -> list[str]:
    """Every org with an engine installed under okt_data(), registered or not."""
    with contextlib.suppress(OSError):
        return sorted(d.name for d in okt_data().iterdir() if ORG_NAME.fullmatch(d.name)
                      and (d / "engine" / "tools" / "okt").is_file())
    return []


def install_local(argv: list[str]) -> int:
    """`make install-local`, from an org's checkout: run an installed installer, never the checkout's engine.
    The checkout's org is the registered org whose checkout it is, never what its files say. Its own installed
    engine runs when it is there; else (a new org, an engine left missing, or an unreadable registry) the newest
    installed engine runs, and reads the org from GitHub's tip of the checkout's origin. Whatever an earlier install
    left half done, the next one finishes."""
    def stop(message: str) -> int:
        print(f"router.py install-local: {message}", file=sys.stderr)
        return 1
    try:
        top = toplevel(_cwd({}))
    except GitError as e:
        return stop(f"git could not say which repo this is ({e})")
    if not top:
        return stop("run it in an org's knowledge tree checkout")
    top = os.path.realpath(top)
    try:
        orgs = read_registry(missing_ok=True)
    except RegistryError as e:
        print(f"{e}; the installer sets it aside")
        orgs = {}
    org = next((o for o, e in sorted(orgs.items()) if e["checkout"] and os.path.realpath(e["checkout"]) == top), None)
    if org and engine_state(org, orgs[org]) is None:
        engine, mode = engine_dir(org), ["--org", org]
        print(f"running the installed {org} installer ({engine})")
    else:
        if org:
            print(engine_state(org, orgs[org]))
        engines = installed_engines()
        if not engines:
            return stop("no installed engine is left to install with. A human runs `tools/okt install-local` in a "
                        "clean checkout of the org's default branch: its engine must be GitHub's tip")
        newest = max(engines, key=lambda o: (version_of((engine_dir(o) / "tools" / "okt_lib" / "router.py")
                                                        .read_bytes()), o))
        engine, mode = engine_dir(newest), (["--org", org] if org else ["--register"])
        print(f"running the installed {newest} installer ({engine}) for this checkout")
    sys.stdout.flush()
    os.execve(sys.executable, [*PYTHON, str(engine / "tools" / "okt"), "install-local", *mode, *argv],
              {**os.environ, "OKT_ROOT": top, "OKT_PYTHON": sys.executable})
    return 1


def main(argv: list[str]) -> int:
    if argv == ["mcp"]:
        return mcp()
    if argv[:1] == ["install-local"] and set(argv[1:]) <= {"--no-mcp"}:
        return install_local(argv[1:])
    if argv in (["session"], ["edit"], ["guard", "bash"], ["guard", "paths"]):
        raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
        if argv[0] == "guard":
            return guard(argv[1], raw)
        return session(raw) if argv == ["session"] else edit(raw)
    print("usage: router.py session | edit | guard bash|paths | mcp | install-local [--no-mcp]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
