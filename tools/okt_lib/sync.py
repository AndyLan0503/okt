"""okt sync: collect what every org repo publishes into catalog/.

Deterministic and model-free. For each repo it reads committed files straight from git objects at the
fetched commit (never the working tree, never following symlinks, never running the repo's code),
validates them with the same loader as `okt manifest check`, and writes catalog/<repo>/.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import core
from .router import org_cache
from .manifest import (MANIFEST_FILE, MAX_FILE_BYTES, MAX_REPO_BYTES, load_published, manifest_dir,
                       readme_summary, yaml_str)

SYNC_FILE = "_sync.json"
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


class SyncError(Exception):
    pass


REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def safe_tree_path(p: str) -> bool:
    """A path from `git ls-tree` that can be joined under a directory without escaping it."""
    parts = p.split("/")
    return bool(p) and not p.startswith("/") and all(x not in ("", ".", "..") for x in parts)


def valid_repo(full: str) -> bool:
    """OWNER/NAME with no path tricks: the name becomes a directory that sync replaces."""
    return bool(REPO_RE.match(full)) and not any(p in (".", "..") or p.startswith(".") for p in full.split("/"))


def git(*args: str, cwd: Path | None = None, timeout: int = 300, binary: bool = False):
    r = subprocess.run(["git", *(["-C", str(cwd)] if cwd else []), *args], capture_output=True,
                       timeout=timeout, env=GIT_ENV, text=not binary)
    if r.returncode:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        raise SyncError(err.strip().splitlines()[-1] if err.strip() else f"git {args[0]} failed")
    return r.stdout


# ---------------------------------------------------------------- which repos

def read_repos_file(path: Path) -> list[dict]:
    repos = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            if "/" not in line:
                line = f"{core.org().org}/{line}"
            repos.append({"full": line.lower()})
    return repos


def checked(repos: list[dict]) -> list[dict]:
    bad = [r["full"] for r in repos if not valid_repo(r["full"])]
    if bad:
        raise SyncError(f"not OWNER/NAME repo names: {', '.join(bad)}")
    names = [r["full"].split("/")[-1] for r in repos]
    dups = sorted({n for n in names if names.count(n) > 1})
    if dups:
        raise SyncError(f"two repos share a name ({', '.join(dups)}); catalog entries are keyed by name")
    return repos


def list_repos(org: str, repos_file: Path | None) -> tuple[list[dict], str]:
    """Explicit file first, then the GitHub CLI, then repos.txt in this checkout."""
    if repos_file:
        return checked(read_repos_file(repos_file)), str(repos_file)
    if shutil.which("gh"):
        r = subprocess.run(["gh", "repo", "list", org, "--limit", "1000", "--no-archived",
                            "--json", "nameWithOwner,description"], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            # Never fall back silently: a partial list would look like repos disappearing.
            raise SyncError(f"gh repo list failed ({(r.stderr or '').strip()[:200]}); run `gh auth login`, "
                            "or pass --repos-file")
        return (checked([{"full": x["nameWithOwner"].lower(), "description": x.get("description") or ""}
                         for x in json.loads(r.stdout)]), "gh repo list")
    default = core.ROOT / "repos.txt"
    if default.exists():
        return checked(read_repos_file(default)), "repos.txt"
    raise SyncError("no repo list: install and log in to the GitHub CLI (`gh`), or create repos.txt")


# ---------------------------------------------------------------- fetching and reading git objects

BASE_RE = re.compile(r"^(.*[:/])[^/:]+/[^/:]+?(?:\.git)?/?$")


def default_git_base() -> str:
    """Where to clone org repos from: the same place, over the same protocol, as this checkout's own origin.

    That origin is known to work with the user's git login, whether it is ssh or https.
    """
    try:
        origin = git("remote", "get-url", "origin", cwd=core.ROOT).strip()
    except (SyncError, OSError, subprocess.TimeoutExpired):
        return "https://github.com/"
    m = BASE_RE.match(origin)
    return m.group(1) if m else "https://github.com/"


def repo_url(git_base: str, full: str) -> str:
    return git_base + full if git_base.endswith((":", "/")) else f"{git_base}/{full}"


def fetch(full: str, cache: Path, git_base: str) -> Path:
    d = cache / full.replace("/", "__")
    url = repo_url(git_base, full)
    if not (d / ".git").exists():
        if d.exists():
            shutil.rmtree(d)
        d.parent.mkdir(parents=True, exist_ok=True)
        # No checkout: sync reads git objects only, so nothing from the repo is ever written as files.
        git("clone", "-q", "--depth", "1", "--no-tags", "--no-checkout", url, str(d))
    else:
        git("remote", "set-url", "origin", url, cwd=d)
        if not git("ls-remote", "origin", cwd=d).strip():
            # The remote has no commits (an empty repository), so there is nothing to fetch. Start the
            # cache over so a stale commit from before can't be read as its current state.
            shutil.rmtree(d)
            git("clone", "-q", "--depth", "1", "--no-tags", "--no-checkout", url, str(d))
            return d
        git("fetch", "-q", "--depth", "1", "--no-tags", "origin", "HEAD", cwd=d)
        git("update-ref", "--no-deref", "HEAD", "FETCH_HEAD", cwd=d)
    return d


def head_sha(repo_dir: Path, ref: str) -> str | None:
    try:
        return git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}", cwd=repo_dir).strip()
    except SyncError:
        return None  # an empty repository has no commits


def ls_tree(repo_dir: Path, sha: str, path: str, recursive: bool = True) -> list[tuple[str, str, int]]:
    """(mode, path, size) for every entry under path at sha."""
    out = git("ls-tree", *(["-r"] if recursive else []), "-l", "-z", sha, "--", path, cwd=repo_dir)
    entries = []
    for rec in filter(None, out.split("\0")):
        meta, p = rec.split("\t", 1)
        mode, _typ, _obj, size = meta.split()
        entries.append((mode, p, int(size) if size.isdigit() else 0))
    return entries


def read_blob(repo_dir: Path, sha: str, path: str) -> bytes:
    return git("cat-file", "blob", f"{sha}:{path}", cwd=repo_dir, binary=True)


# ---------------------------------------------------------------- collecting one repo

def collect(full: str, repo_dir: Path, ref: str, description: str = "") -> dict:
    """Read one repo at ref. Returns {status, sha, files: {relpath: bytes}, error, ...}."""
    sha = head_sha(repo_dir, ref)
    if sha is None:
        summary = description or "(empty repository: nothing committed yet)"
        return {"status": "empty", "sha": None, "last_commit": None,
                "files": {MANIFEST_FILE: unmanaged_yaml(summary).encode()}}
    last_commit = git("log", "-1", "--format=%cI", sha, cwd=repo_dir).strip()
    entries = ls_tree(repo_dir, sha, manifest_dir())
    if not any(p == f"{manifest_dir()}/{MANIFEST_FILE}" for _m, p, _s in entries):
        root_files = {p for _m, p, _s in ls_tree(repo_dir, sha, ".", recursive=False)}
        readme = next((n for n in ("README.md", "README", "readme.md", "Readme.md") if n in root_files), None)
        text = read_blob(repo_dir, sha, readme)[:MAX_FILE_BYTES].decode(errors="replace") if readme else ""
        summary = description or readme_summary(text) or "(no description or README)"
        return {"status": "unmanaged", "sha": sha, "last_commit": last_commit,
                "files": {MANIFEST_FILE: unmanaged_yaml(summary).encode()}}

    bad = [p for m, p, _s in entries if m not in ("100644", "100755") or not safe_tree_path(p)]
    if bad:
        return {"status": "invalid", "sha": sha, "last_commit": last_commit,
                "error": f"{manifest_dir()}/ may only hold regular files with plain paths, no symlinks or submodules (not: {', '.join(bad)[:300]})"}
    if sum(s for _m, _p, s in entries) > MAX_REPO_BYTES * 2:
        return {"status": "invalid", "sha": sha, "last_commit": last_commit, "error": f"{manifest_dir()}/ is too large"}
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "pub"
        for _m, p, size in entries:
            if size > MAX_FILE_BYTES:
                continue  # load_published reports anything it needs that is missing
            dest = base / Path(p).relative_to(manifest_dir())
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(read_blob(repo_dir, sha, p))
        pub = load_published(base, full)
        if pub.errors:
            return {"status": "invalid", "sha": sha, "last_commit": last_commit, "error": "; ".join(pub.errors[:5])}
        files = {f: (base / f).read_bytes() for f in pub.files}
    return {"status": "managed", "sha": sha, "last_commit": last_commit, "files": files,
            "warnings": pub.warnings}


def unmanaged_yaml(summary: str) -> str:
    return (f"# Generated by okt sync: this repo has no {manifest_dir()}/{MANIFEST_FILE}.\n"
            f"schema: 1\nmanaged: false\nsummary: {yaml_str(summary)}\n")


# ---------------------------------------------------------------- writing the catalog

def write_entry(full: str, result: dict, now: str, ref_label: str) -> str:
    """Replace catalog/<name>/ for a good result; for a failed one keep the last good files and record why."""
    name = full.split("/")[-1].lower()
    d = core.CATALOG / name
    prev = json.loads((d / SYNC_FILE).read_text()) if (d / SYNC_FILE).exists() else {}
    status = result["status"]
    record = {"repo": full, "status": status, "ref": ref_label, "synced_at": now,
              "sha": result.get("sha"), "last_commit": result.get("last_commit")}
    if status in ("managed", "unmanaged", "empty"):
        tmp = core.CATALOG / f".{name}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        for rel_path, data in sorted(result["files"].items()):
            dest = tmp / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        (tmp / SYNC_FILE).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        if d.exists():
            shutil.rmtree(d)
        tmp.rename(d)
        return status
    # invalid or unreachable: the last good copy stays, and so does its provenance (sha, synced_at),
    # so answers built from it are labelled with what they really are. The failed attempt is recorded apart.
    record["error"] = str(result.get("error", ""))[:500]
    good = {k: prev.get(k) for k in ("sha", "synced_at", "status")} if prev.get("status") in (
        "managed", "unmanaged", "empty") else prev.get("last_good")
    record["last_good"] = good
    record["attempt"] = {"sha": result.get("sha"), "at": now}
    record["sha"] = (good or {}).get("sha")
    record["synced_at"] = (good or {}).get("synced_at")
    record["last_commit"] = prev.get("last_commit")
    d.mkdir(parents=True, exist_ok=True)
    if not (d / MANIFEST_FILE).exists():
        (d / MANIFEST_FILE).write_text(unmanaged_yaml(f"(not synced: {status})"))
    (d / SYNC_FILE).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return status


def cmd_sync(args) -> int:
    org = core.org().org  # a catalog holds one org's repos: the one in okt.org.json
    try:
        repos, source = list_repos(org, Path(args.repos_file) if args.repos_file else None)
    except SyncError as e:
        print(f"okt sync: {e}", file=sys.stderr)
        return 1
    if args.only:
        wanted = {x.lower() if "/" in x else f"{org}/{x}".lower() for x in args.only}
        repos = [r for r in repos if r["full"] in wanted]
    now = args.now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    cache = Path(args.cache) if args.cache else org_cache(org) / "repos"
    git_base = args.git_base or default_git_base()
    core.CATALOG.mkdir(parents=True, exist_ok=True)
    print(f"okt sync: {len(repos)} repo(s) from {source}")
    counts: dict[str, int] = {}
    for r in repos:
        full = r["full"]
        try:
            if args.from_dir:
                repo_dir = Path(args.from_dir) / full.split("/")[-1]
                if not (repo_dir / ".git").exists():
                    raise SyncError(f"no checkout at {repo_dir}")
                ref, ref_label = args.ref, args.ref
            else:
                repo_dir, ref, ref_label = fetch(full, cache, git_base), "HEAD", "default branch"
            result = collect(full, repo_dir, ref, r.get("description", ""))
        except (SyncError, subprocess.TimeoutExpired, OSError) as e:
            result = {"status": "unreachable", "error": str(e)}
            ref_label = "?"
        except Exception as e:  # one repo's bad publication never stops the org's sync
            result = {"status": "invalid", "error": f"{type(e).__name__}: {e}"}
            ref_label = "?"
        status = write_entry(full, result, now, ref_label)
        counts[status] = counts.get(status, 0) + 1
        sha = (result.get("sha") or "")[:7]
        note = result.get("error") or "; ".join(result.get("warnings", [])[:2])
        print(f"  {status:<11} {full}{'@' + sha if sha else ''}{'  ' + note if note else ''}")
    if not args.only:
        listed = {r["full"].split("/")[-1] for r in repos}
        for d in sorted(p for p in core.CATALOG.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if d.name in listed:
                continue
            if args.prune:
                shutil.rmtree(d)
                counts["removed"] = counts.get("removed", 0) + 1
                print(f"  removed     {d.name} (no longer in the repo list)")
            else:
                counts["kept"] = counts.get("kept", 0) + 1
                print(f"  kept        {d.name} (not in the repo list; `--prune` removes it)")
    if repos and counts.get("unreachable") == len(repos):
        print(f"okt sync: no repo could be reached from {git_base} with your git login. Catalog entries were kept. "
              "Check `git ls-remote` on one repo, or pass --git-base.", file=sys.stderr)
        return 1
    print("okt sync: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) +
          ". Next: `make build`, review `git diff`, commit.")
    return 0
