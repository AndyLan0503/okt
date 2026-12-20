"""The org guard: PreToolUse hooks that refuse what no agent in an org repo may do.

    python3 guard.py bash     before a shell command
    python3 guard.py paths    before a file edit

Claude Code passes the tool call as JSON on stdin. A refusal exits 2 with the reason on stderr; anything else
exits 0 silently.

Scope: the org rules apply when the session is in an org repo (its origin is under the org, or it carries the
org's manifest directory), when a command `cd`s or `git -C`s into one, and when an edited file is in one. The rules that protect
the guard itself apply everywhere, since a session anywhere could switch off the guard for the org.

This file is self-contained and standard library only. `okt install-local` copies it, from the commit GitHub says
is the tip of the org's content repo, to `$XDG_DATA_HOME/okt/<org>/guard/guard.py`, read-only, with the org it
guards beside it in ORG_FILE. The router (router.py) runs every registered org's copy on every tool call, with an
absolute interpreter in isolated mode; this guard runs git by the absolute path install recorded beside the router,
or from PATH when none is recorded or it is gone. Without a valid org beside it, the guard treats every repo as an
org repo, and so it does when git fails or times out on a repo. Editing this file in a checkout, moving a local ref,
or a git filter changes nothing until GitHub's default branch changes and a human re-runs `make install-local`.

Matching is on the command as written, line by line, after joining `\\`-continued lines and blanking the text of
commit messages, PR titles and bodies, and heredocs not fed to a shell or an interpreter, so a message that
mentions a refused command is fine. The guard's own paths are also followed through `cd` and `pushd`, shell
keywords and function bodies, variables set earlier in the command, globs, `bash -c`, `eval`, `xargs` and heredocs
fed to a shell: a command may read them, but not write to them, nor hand them to anything but a reader, nor run
anything but a reader inside them; in a folder that holds them, a command may not create or replace one, nor
discard or move a whole git work tree.

It is a guard against an agent's mistakes and shortcuts. A determined process of the same user can get around any
local guard (PATH, the interpreter, the user's settings and files); the boundary that holds is GitHub: branch
protection, required review, CI and a human merge (docs/MULTI-ORG.md, "What this holds against"). It cannot follow
a command assembled at run time (command substitution).
"""
from __future__ import annotations

import fnmatch
import glob
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ORG_FILE = "org.json"  # beside the installed guard: {"org": ..., "manifest_dir": ...}
# The same patterns as okt_lib/org.py (this file stands alone), matched against the whole value.
ORG_NAME = re.compile(r"(?![^/]*--)[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?")
MANIFEST_DIR = re.compile(r"\.[a-z0-9][a-z0-9-]{0,30}")
REFUSED = 2

# What may follow a word for it to count as the whole word: a separator, a closing quote, or the end.
END = r"(?=\s|;|&|\||\)|['\"`]|$)"
# What may come before a file name.
START = r"(?:^|(?<=[\s/=<>'\"(`]))"
# A run of command text that stays inside one command.
SAME = r"[^;&|\n]*"
# `git`, with any options before the subcommand (`git -C ../web -c x=y push`).
GIT = r"\bgit(?:\s+(?:-[Cc]\s+\S+|--[\w-]+(?:=\S+)?))*\s+"
EXAMPLE = r"[\w.-]*\.(?:example|sample|template|dist)"
# `git stash` that saves the work (not drop, clear, pop or apply).
STASHED = re.compile(GIT + r"stash(?!\s+(?:drop|clear|pop|apply|list|show|branch))")


def push_to_branch(branch: str) -> str:
    # The branch by its short name (`main`, `HEAD:main`, `+main`, `'main'`) or its full one (`refs/heads/main`).
    return rf"{GIT}push{SAME}(?:[\s:+'\"]|refs/heads/){re.escape(branch)}{END}"


def writes_to(target: str, verbs: str = "cp|mv|ln|rm|rmdir|unlink|install|chmod|chown|chflags|truncate|touch|rsync|dd"
              ) -> str:
    """A command that writes, moves, deletes or opens up `target`."""
    return (rf"(?:>{{1,2}}\s*|\btee\s+(?:-a\s+)?|\bsed\s+(?:\S+\s+)*-i\S*\s+(?:\S+\s+)*|"
            rf"\bfind\s+(?={SAME}\s-(?:exec|execdir|ok|okdir|delete)\b)(?:\S+\s+)*|"
            rf"\b(?:{verbs})\s+(?:\S+\s+)*)"
            rf"\S*{target}")


# AI attribution in what a command publishes: a hard rule in every directory (working-agreement, rule 9).
AI = r"(?:claude|anthropic|openai|chatgpt|gpt-?\d|copilot|gemini|codex|cursor|devin|llm|\bai\b)"
ATTRIBUTION = re.compile("|".join([
    rf"co-authored-by:[^\n]*{AI}",
    rf"generated (?:with|by|using)[^\n]*{AI}",
    rf"(?:written|authored|created|drafted|made) (?:by|with|using) (?:an? )?{AI}",
    r"noreply@anthropic\.com|claude-session:|claude\.ai/code/session",
    "\U0001F916",  # the robot face used in attribution footers
    rf"--author[=\s]+[\"']?[^\"'\n]*{AI}",
    rf"user\.(?:name|email)=[\"']?[^\s\"';&|]*{AI}",
]), re.I)
# Commands that publish text: commits, tags, notes, and anything that writes to GitHub.
PUBLISHES = re.compile(GIT + r"(?:commit|tag|notes|merge|revert|cherry-pick)\b|\bgh\s+(?:pr|issue|release|api|gist)\b")
# Files a publishing command reads its text from.
TEXT_FILES = re.compile(r"(?:\s-F|--file|--body-file|--notes-file)(?:=|\s+)(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")


def check_attribution(command: str, cwd: str) -> str | None:
    """The reason a publishing command is refused for carrying AI attribution, or None."""
    if not PUBLISHES.search(command):
        return None
    texts = [command]
    for raw in TEXT_FILES.findall(command):
        name = raw.strip("'\"")
        path = Path(name if os.path.isabs(name) else os.path.join(cwd, name))
        try:
            if name != "-" and path.is_file():
                texts.append(path.read_text(errors="replace")[:65536])
        except OSError:
            pass
    if any(ATTRIBUTION.search(t) for t in texts):
        return ("AI attribution in a commit, PR, comment or release is a hard rule against (no Co-Authored-By for an "
                "AI, no generated-with lines or robot footers, no AI author); remove it and run the command again")
    return None


# What install-local writes: the registry, the router, each org's engine and guard (okt/<org>/engine|guard) and the
# caches; the home folder's folders that hold them, named whole; and the XDG variables. A `.cache` in a repo is not
# one of them.
INSTALLED = (rf"(?:okt/(?:orgs\.json|router\.py)|okt/[\w.-]+/(?:engine|guard)\b"
             rf"|\.(?:cache|config|local/share)/okt\b|_HOME\}}?/okt\b"
             rf"|(?:~|\$\{{?HOME\}}?)/(?:\.cache|\.config|\.local(?:/share)?)/?{END})")
# Commands that write every path they name. The copiers (cp, ln, install, rsync, dd) write only their destination,
# which check_moves finds, so copying the installed folders elsewhere stays allowed.
NAMED_WRITERS = "mv|rm|rmdir|unlink|chmod|chown|chflags|truncate|touch"

# Rules that hold in every directory: they keep the guard itself in place.
SELF_RULES: list[tuple[str, str]] = [
    (writes_to(INSTALLED, NAMED_WRITERS) + r"|" + writes_to(r"(?:~|\$\{?HOME\}?)/\.claude/settings"),
     "the org guard and the user-level Claude settings are for a human to change"),
    # `make install-local`, `okt uninstall-local` and the like; any Python line that names them (`python3 -c`
    # calling the CLI); the phase-1 flag that switched the machine's guard; and the functions that write what
    # install-local installs.
    (r"\b(?:make|okt)\b[^;&|\n]*\b(?:un)?install-local\b|\bpython[\d.]*\b[^\n]*\b(?:un)?install-local\b"
     r"|--replace-org\b|\b(?:cmd_)?(?:un)?install_(?:guard|hook|local|engine|router)\b|\bwrite_registry\b",
     "installing, refreshing or removing the org guard is for a human"),
    (r"disableAllHooks", "turning hooks off is for a human"),
]

# (pattern, reason). The first rule that matches is the one reported.
RULES: list[tuple[str, str]] = [
    # Lost work. The tree-wide discards are fine right after a `git stash` (see `check_command`).
    (rf"(?<!git\s)\brm\s+(?:-[A-Za-z0-9-]+\s+)*['\"]?(?:/|/\*|~/?|\$HOME/?|\.{{1,2}}/?|\./\*|\*){END}",
     "deleting a root, home or whole working directory"),
    (GIT + r"reset\s+(?:\S+\s+)*--hard", "git reset --hard discards uncommitted work; commit or stash it first"),
    (rf"{GIT}clean(?!{SAME}(?:\s-[A-Za-z]*n|--dry-run)){SAME}\s(?:-[A-Za-z]*f[A-Za-z]*|--force){END}",
     "git clean -f deletes untracked files; preview with -n first"),
    (rf"{GIT}(?:checkout\s+--|restore)\s+(?!{SAME}--staged)(?:\S+\s+)*\.{END}",
     "discarding every uncommitted change in the tree; commit or stash it first"),
    # History and the default branch
    (rf"{GIT}push(?:{SAME}\s)(?:-[A-Za-z]*f[A-Za-z]*|--force|--mirror|--all|\+\S+){END}",
     "force-push, --mirror and --all rewrite or overwrite shared branches; --force-with-lease on your own "
     "branch is allowed"),
    # Bypassing checks
    (r"--no-verify", "--no-verify skips the checks that keep the repo healthy"),
    (rf"{GIT}commit(?:{SAME}\s)-[A-Za-z]*n[A-Za-z]*{END}", "git commit -n skips the commit hooks"),
    (r"core\.hooksPath|\bHUSKY=0", "turning git hooks off"),
    (r"gate-override", "only a human applies the gate-override label"),
    (r"\bgh\s+pr\s+merge|\bgh\s+api[^|;&\n]*/merge", "merging is for a human; open the PR and leave it"),
    # Untrusted code and loose permissions
    (rf"(?:curl|wget)[^|;&\n]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh{END}", "piping a download straight into a shell"),
    (r"(?:ba|z|da)?sh\s+<\(\s*(?:curl|wget)", "running a download straight in a shell"),
    (r"chmod\s+(?:-R\s+)?0?777", "world-writable permissions"),
    # Secrets. Every .env file named is judged on its own, so an example file elsewhere excuses nothing.
    (rf"(?<!--env-file[\s=])(?<!--env-file){START}\.env(?:rc)?(?!{EXAMPLE}{END})(?:\.[\w.-]+)?{END}",
     "reading or writing .env files; use .env.example for the shape"),
    (rf"{START}(?:id_rsa|id_ed25519|id_ecdsa)(?!\.pub){END}|\.(?:pem|p12|pfx|p8|jks|keystore|mobileprovision){END}",
     "key material is for a human to handle"),
    (r"\bgh\s+(?:secret|variable)\s+(?:set|delete|remove)|gcloud\s+secrets\s+versions\s+access",
     "secrets are for a human to set and read"),
    # What only a human or CI does
    (rf"(?:^|[\s;&|(])(?:terraform|tofu|terragrunt)\s+(?:\S+\s+)*(?:run-all\s+)?(?:apply|destroy|import|taint|"
     rf"untaint|force-unlock|state\s+(?:rm|mv|push|replace-provider)){END}",
     "infrastructure is applied by CI after a merge; run `terraform plan`"),
    (rf"\bgcloud\s+(?!components\b){SAME}\s(?:delete|deploy|create|update|submit|rm|set-iam-policy|"
     rf"add-iam-policy-binding|remove-iam-policy-binding|enable|disable){END}",
     "changing cloud resources is done through Terraform or CI; reads like describe and list are fine"),
    (rf"\bkubectl\s+(?:\S+\s+)*(?:apply|delete|create|replace|patch|scale|rollout|edit){END}|"
     rf"\bhelm\s+(?:install|upgrade|uninstall|rollback){END}|\bfirebase\s+(?:\S+\s+)*deploy|"
     rf"\bvercel\s+(?:\S+\s+)*(?:deploy|--prod)",
     "deploys happen by merging"),
    (rf"\b(?:npm|pnpm|yarn)\s+(?:publish|unpublish|deprecate|login|adduser|token){END}|cargo\s+publish|"
     rf"twine\s+upload|gem\s+push|\beas\s+(?:submit|update){END}|expo\s+publish",
     "publishing a release is for a human or CI"),
    (r"\bgh\s+(?:repo\s+(?:delete|archive|rename)|repo\s+edit[^;&|\n]*--visibility|release\s+delete)",
     "deleting, renaming or exposing a repository is for a human"),
    (GIT + r"config\s+(?:--global|--system)(?![^;&|\n]*\s(?:--get|--get-all|--get-regexp|--list|-l)\b)",
     "changing git's global settings; use `git -c` for one command"),
]
def _reason(start: str) -> str:
    return next(r for _p, r in RULES if r.startswith(start))


DISCARDS = {_reason("git reset --hard"), _reason("git clean -f"), _reason("discarding every")}
# Lines a rule does not apply to: git commands that name an .env file without opening it.
EXEMPT = {_reason("reading or writing .env"): re.compile(GIT + r"(?:check-ignore|ls-files|status|add\s+\.gitignore)\b")}

# Files an agent never edits, matched on the file name.
SECRET_FILES = [".env", ".env.*", ".envrc"]
KEY_FILES = ["*.pem", "*.key", "*.p12", "*.pfx", "*.p8", "*.jks", "*.keystore", "*.mobileprovision",
             "id_rsa*", "id_ed25519*", "id_ecdsa*", "*serviceaccount*.json", "*service-account*.json"]
EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist")


# ---------------------------------------------------------------- where things are

def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


def installed_dirs() -> list[Path]:
    """What install-local writes (as router.py names it; this file stands alone): the registry's folder, the
    router with every org's engine and guard, and the caches."""
    return [_xdg("XDG_CONFIG_HOME", ".config") / "okt", _xdg("XDG_DATA_HOME", ".local/share") / "okt",
            _xdg("XDG_CACHE_HOME", ".cache") / "okt"]


def recorded_git() -> str:
    """git as install recorded it beside the router, by its absolute path; from PATH when none is recorded, or the
    recorded one is gone."""
    try:
        found = (_xdg("XDG_DATA_HOME", ".local/share") / "okt" / "git.path").read_text().strip()
    except OSError:
        found = ""
    return found if os.path.isabs(found) and os.path.isfile(found) and os.access(found, os.X_OK) else "git"


def claude_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(base) if base else Path.home() / ".claude"


class GitError(Exception):
    """git failed or timed out: what it would have said is unknown."""


def _git(cwd: str, *args: str, absent: str | None = None) -> str:
    """git's answer, "" when it fails. With `absent`, only an error carrying it (a plain no) gives "": any other
    failure or a timeout raises GitError, so the caller can fail closed."""
    try:
        try:
            r = subprocess.run([recorded_git(), "-C", cwd, *args], capture_output=True, text=True, timeout=3,
                               stdin=subprocess.DEVNULL)
        except OSError:  # the recorded git does not run: PATH's
            r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=3,
                               stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        if absent is None:
            return ""
        raise GitError(str(e)) from None
    if r.returncode == 0:
        return r.stdout.strip()
    if absent is None or absent in r.stderr:
        return ""
    raise GitError(r.stderr.strip())


def owner_of(url: str) -> str:
    """The owner in a GitHub remote URL (https or ssh), lower case."""
    m = re.search(r"github\.com[:/]+([^/]+)/", url)
    return m.group(1).lower() if m else ""


def org_config() -> tuple[str, str] | None:
    """(org, manifest_dir) for the org this guard serves, or None when it can't be read or is invalid.

    The installed copy reads ORG_FILE beside itself. Run from a checkout (tests, `okt guard`), it reads the
    checkout's okt.org.json instead; an installed copy never looks anywhere else.
    """
    here = Path(__file__).resolve().parent
    path = here / ORG_FILE if here.name != "okt_lib" else here.parent.parent / "okt.org.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    org, mdir = (data.get("org"), data.get("manifest_dir")) if isinstance(data, dict) else (None, None)
    if not (isinstance(org, str) and ORG_NAME.fullmatch(org) and isinstance(mdir, str) and MANIFEST_DIR.fullmatch(mdir)):
        return None
    return org, mdir


def in_org(directory: str) -> bool:
    """True when `directory` is inside an org repo: its origin is under the org, or the repo carries the org's
    manifest directory. With no valid org config, every repo counts, and a repo git fails or times out on counts:
    the guard fails closed."""
    try:
        top = _git(directory, "rev-parse", "--show-toplevel", absent="not a git repository")
        if not top:
            return False
        config = org_config()
        if config is None:
            return True
        org, mdir = config
        origin = _git(directory, "remote", "get-url", "origin", absent="No such remote")
    except GitError:
        return True
    return owner_of(origin) == org or (Path(top) / mdir).is_dir()


def nearest_dir(path: str) -> str:
    while path and not os.path.isdir(path) and path != os.path.dirname(path):
        path = os.path.dirname(path)
    return path


def command_dirs(command: str, cwd: str) -> list[str]:
    """The directories a command moves into or points git at: `cd X`, `pushd X`, `git -C X`."""
    found = re.findall(r"(?:\bcd|\bpushd|\bgit\s+(?:\S+\s+)*?-C)\s+(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)", command)
    dirs = []
    for raw in found:
        d = os.path.expanduser(os.path.expandvars(raw.strip("'\"")))
        dirs.append(nearest_dir(d if os.path.isabs(d) else os.path.join(cwd, d)))
    return dirs


# Commands that change the files they name. The copiers write their destination (and `mv` its sources too); the
# tree writers change a whole folder below the one named.
WRITERS = {"cp", "mv", "ln", "rm", "rmdir", "unlink", "install", "chmod", "chown", "chflags", "truncate", "touch",
           "tee", "rsync", "dd", "sed", "find", "tar", "unzip", "patch", "ditto"}
TREE_WRITERS = {"mv", "rm", "rmdir", "chmod", "chown", "chflags", "rsync", "find"}
COPIERS = {"cp": {"-t"}, "mv": {"-t"}, "ln": {"-t"}, "install": {"-m", "-o", "-g", "-t", "-B", "-S"}, "rsync": {"-e"}}
FIND_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir", "-delete"}
# Commands that only read, wherever they run.
READERS = {"ls", "cat", "head", "tail", "less", "more", "wc", "file", "stat", "du", "grep", "egrep", "fgrep", "rg",
           "diff", "cmp", "shasum", "sha256sum", "md5", "md5sum", "jq", "echo", "printf", "pwd", "test", "[", "true",
           "false", "tree", "realpath", "readlink", "basename", "dirname", "which", "type", "sort", "uniq", "cut",
           "popd", "xxd", "od", "strings", "bat", "open"}
GIT_READS = {"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "cat-file", "blame", "grep",
             "describe", "shortlog"}
# Words that run the rest of the segment as a command, and their options that take a value.
WRAPPERS = {"sudo": {"-u", "-g", "-C", "-h"}, "env": {"-u", "-C", "-S"}, "command": set(), "builtin": set(),
            "exec": {"-a"}, "time": set(), "nice": {"-n"}, "nohup": set(), "timeout": {"-s", "-k"},
            "stdbuf": set(), "doas": {"-u"}, "xargs": {"-I", "-n", "-L", "-P", "-d", "-E", "-s", "-a"}}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# Shell keywords and builtins that lead a command without being it; the declaring ones take options and assignments.
KEYWORDS = {"if", "then", "do", "else", "elif", "while", "until", "{", "}", "!", "export", "declare", "typeset",
            "local", "readonly"}
# Programs that run a script: its path is what they run, not what they write. With code given inline (`-c`, `-e`),
# every argument is data, and so is every argument after a script read from stdin (`python3 -`, `sh -s`).
INTERPRETERS = re.compile(r"(?:python[\d.]*|perl|ruby|node|osascript|bash|sh|zsh|dash|ksh)")
INLINE_CODE = {"-c", "-e", "-E", "-m", "--eval"}
# Interpreter options that take a value (`python3 -X dev script`).
VALUE_OPTIONS = {"python": {"-X", "-W"}, "node": {"-r", "--require", "--import", "--loader"}, "ruby": {"-I", "-r"}}
AWKS = {"awk", "gawk", "mawk", "nawk"}
# What an argument may hold a path inside: code given inline, `--output=PATH`.
PATH_TOKEN = re.compile(r"[^\s'\"(),;=:]+")
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"}
WRITES_INTO = {">", ">>", ">|", "&>", "&>>", "<>"}
REDIRECTS = WRITES_INTO | {"<", "<<", "<<-", "<<<", ">&", "<&"}
ASSIGN = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
GLOB = re.compile(r"[*?[]")
# The guard's own paths and the folders that hold them, as written (the default places, or an XDG variable).
# The user settings only as the home folder's (`~/.claude/settings.json`): a repo's own `.claude/settings.json` is
# the repo's.
GUARDED_TEXT = re.compile(r"(?:^|/)\.(?:cache|config|local/share)/okt(?:/|$)"
                          r"|_HOME\}?/okt(?:/|$)"
                          r"|^(?:~|\$\{?HOME\}?)/\.claude/settings[^/]*$")
WRITE = "the org guard and the user-level Claude settings are for a human to change"


def _words(line: str) -> list[str]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return line.split()


def guarded_ancestors() -> set[str]:
    """The folders that hold the guard's own paths: removing or opening up one of them removes or opens up what it
    holds. Only the XDG folders themselves, the Claude folder, and folders between the home folder and them count:
    a `.cache` in a repo is not one."""
    home = os.path.realpath(Path.home())
    out = {os.path.realpath(claude_dir())}
    for d in installed_dirs():
        p = os.path.dirname(os.path.realpath(d))
        out.add(p)  # an XDG folder, wherever it is
        while p.startswith(home + os.sep):
            out.add(p)
            p = os.path.dirname(p)
    return out - {home, os.sep}


class _Scope:
    """What a command may not write: the guarded paths, and the folders that hold them (by real path, or as
    written below the home folder)."""

    def __init__(self):
        self.guarded = guarded_paths()
        self.ancestors = guarded_ancestors()
        homes = {str(Path.home()), os.path.realpath(Path.home())}
        self.ancestor_text = re.compile(rf"(?:~|\$\{{?HOME\}}?|{'|'.join(map(re.escape, sorted(homes)))})"
                                        r"/\.(?:cache|config|local|local/share|claude)|\$\{?XDG_\w+_HOME\}?")
        self.names = [g.rstrip(os.sep) for g in self.guarded[1:]] + [
            os.path.join(os.path.realpath(claude_dir()), n) for n in ("settings.json", "settings.local.json")]

    def hit(self, real: str, text: str) -> bool:
        return any((real + os.sep).startswith(p) for p in self.guarded) or bool(GUARDED_TEXT.search(text))

    def holds(self, real: str, text: str) -> bool:
        """A guarded path, or any folder above one, the home folder too (a bare-dotfiles work tree)."""
        inside = real.rstrip(os.sep) + os.sep
        return self.zone(real, text) or any(p.startswith(inside) for p in self.guarded + self.names)

    def zone(self, real: str, text: str) -> bool:
        """A guarded path, or a folder that holds one."""
        return self.hit(real, text) or real in self.ancestors or bool(self.ancestor_text.fullmatch(text))

    def glob_hit(self, pattern: str, tree: bool) -> bool:
        """A pattern the shell may expand to a guarded path, or with `tree` to a folder that holds one."""
        return any(fnmatch.fnmatchcase(p, pattern) for p in self.names + (sorted(self.ancestors) if tree else []))


def _expand(word: str, assigned: dict[str, str]) -> str:
    """`word` with $VAR and ${VAR} replaced: assignments made earlier in the command, HOME and XDG_*."""
    known = {k: v for k, v in os.environ.items() if k in ("HOME", "CLAUDE_CONFIG_DIR") or k.startswith("XDG_")}
    known.update(assigned)
    return re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: known.get(m.group(1) or m.group(2), m.group(0)), word)


def check_moves(command: str, cwd: str, _depth: int = 0, _assigned: dict | None = None) -> str | None:
    """Follow `cd` and `pushd` through the command, and `bash -c`, `eval` and `xargs` into what they run: refuse a
    write to the guard's own paths, by any path that resolves there (relative to where the command has moved, through
    a variable set earlier, or a glob), a write into a folder that holds them that would create or replace one, a
    guarded path handed to any program but a reader, and any command but a reader run inside them. Shell keywords
    (`then`, `do`, `{`, `!`, `export`) and `for` loops are seen through, and a heredoc fed to a shell or an
    interpreter is code."""
    scope = _Scope()
    for line, bodies in heredocs(command):
        reason = _check_line(line, cwd, scope, dict(_assigned or {}), _depth, list(bodies))
        if reason:
            return reason
    return None


def _check_line(line: str, cwd: str, scope: _Scope, assigned: dict, depth: int, bodies: list[str]) -> str | None:
    here, text_here = cwd, cwd
    words = _words(line)
    words = [w for k, w in enumerate(words) if not (w.isdigit() and words[k + 1:k + 2] and words[k + 1] in REDIRECTS)]

    def paths(arg: str) -> tuple[tuple[str, str], list[tuple[str, str]]]:
        """(real, as written) for `arg`, and for each existing path its glob expands to."""
        word = _expand(arg, assigned)
        text = os.path.normpath(word if word.startswith(("/", "~", "$")) else os.path.join(text_here, word))
        full = os.path.expanduser(word)
        real = resolve(full, here).rstrip(os.sep) or os.sep
        found = [(os.path.realpath(g), g) for g in glob.glob(full if os.path.isabs(full) else os.path.join(here, full))
                 ] if GLOB.search(word) else []
        return (real, text), found

    def hits(arg: str, tree: bool = False) -> bool:
        (real, text), found = paths(arg)
        check = scope.zone if tree else scope.hit
        return check(real, text) or any(check(r, t) for r, t in found) or (
            bool(GLOB.search(_expand(arg, assigned))) and scope.glob_hit(real, tree))

    i = 0
    while i < len(words):
        j = i
        while j < len(words) and words[j] not in SEPARATORS:
            j += 1
        segment, i = words[i:j], j + 1
        xargs = False
        while segment:
            if segment[0] in KEYWORDS:
                segment = segment[1:]
                while segment and segment[0].startswith("-"):  # declare -x, export -n
                    segment = segment[1:]
            elif ASSIGN.fullmatch(segment[0]):
                name, value = ASSIGN.fullmatch(segment[0]).groups()
                assigned[name] = os.path.expanduser(_expand(value, assigned))
                segment = segment[1:]
            elif os.path.basename(segment[0]) in WRAPPERS:
                wrapper, segment = os.path.basename(segment[0]), segment[1:]
                xargs = xargs or wrapper == "xargs"
                while segment and (segment[0].startswith("-") or wrapper == "env" and ASSIGN.fullmatch(segment[0])):
                    option = segment.pop(0)
                    if option in WRAPPERS[wrapper] and segment:
                        segment.pop(0)
                if wrapper == "timeout" and segment:
                    segment.pop(0)
            else:
                break
        if segment[:1] == ["for"] and segment[2:3] == ["in"]:
            # `for NAME in WORDS`: NAME stands for a guarded word when one is, else the first.
            values = segment[3:]
            if values:
                assigned[segment[1]] = os.path.expanduser(_expand(
                    next((v for v in values if hits(v, tree=True)), values[0]), assigned))
            continue
        if not segment:
            continue
        verb, rest = os.path.basename(segment[0]), segment[1:]
        verb = "tar" if verb in ("bsdtar", "gtar") else verb
        for body in [bodies.pop(0) for _ in range(min(rest.count("<<"), len(bodies)))]:
            if verb in SHELLS:
                reason = check_moves(body, here, depth + 1, assigned) if depth < 4 else WRITE
                if reason:
                    return reason
            elif INTERPRETERS.fullmatch(verb) and any(hits(t) for t in PATH_TOKEN.findall(body)):
                return WRITE
        for k in range(len(rest) - 1):
            if rest[k] in WRITES_INTO and hits(rest[k + 1]):
                return WRITE
        args = [a for k, a in enumerate(rest) if a not in REDIRECTS and not (k and rest[k - 1] in REDIRECTS)]
        positional = [a for a in args if not a.startswith("-")]
        if verb in ("cd", "pushd"):
            if not positional:
                here = text_here = str(Path.home())
                continue
            (real, text), found = paths(positional[0])
            here, text_here = found[0] if len(found) == 1 else (real, text)
            continue
        if verb in SHELLS:
            flag = next((k for k, a in enumerate(args) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
            if flag is not None and flag + 1 < len(args):
                reason = check_moves(args[flag + 1], here, depth + 1, assigned) if depth < 4 else WRITE
                if reason:
                    return reason
                continue
        if verb == "eval":
            reason = check_moves(" ".join(args), here, depth + 1, assigned) if depth < 4 else WRITE
            if reason:
                return reason
            continue
        in_zone = scope.zone(here, text_here)  # a guarded folder, or one that holds them
        if verb == "git":
            reason = _git_write(args, here, text_here, scope, hits, paths)
            if reason:
                return reason
            continue
        if verb in READERS or verb == "sed" and not any(a.startswith(("-i", "--in-place")) for a in args) or \
                verb == "find" and not set(args) & FIND_ACTIONS or verb == "okt" and args[:1] == ["doctor"] or \
                verb in AWKS and not any(a.startswith(("-i", "--inplace")) or re.search(r"[>|]|system", a)
                                         for a in args):
            continue
        if verb == "scp":  # writes its destination only
            if positional and hits(positional[-1]):
                return WRITE
            continue
        if verb not in WRITERS:
            # What it writes is unknown: refuse it inside a guarded folder, and when handed a guarded path.
            if scope.hit(here, text_here) or any(hits(t) for a in _data_args(verb, args)
                                                  for t in PATH_TOKEN.findall(a)):
                return WRITE
            continue
        if xargs and (in_zone or any(hits(w, tree=True) for w in words if w.startswith(("/", "~", "$")))):
            return WRITE  # the paths it writes come from its input
        if verb == "tar":
            extract, archive, into = _tar(args)
            if extract and (hits(into, tree=True) if into else in_zone) or not extract and archive and hits(archive):
                return WRITE
            continue
        if verb in ("unzip", "patch"):
            into = next((args[k + 1] for k, a in enumerate(args[:-1]) if a == "-d"), None)
            if (hits(into, tree=True) if into else in_zone) or verb == "patch" and any(map(hits, positional)):
                return WRITE
            continue
        if verb == "ditto":  # copies a folder's contents into its destination
            if len(positional) > 1 and (hits(positional[-1], tree=True) or any(map(hits, positional[:-1]))):
                return WRITE
            continue
        if verb == "dd":
            if any(hits(a[3:]) for a in args if a.startswith("of=")):
                return WRITE
            continue
        if verb in COPIERS:
            if _copy_writes(verb, args, scope, hits, paths):
                return WRITE
            continue
        if verb == "find":
            positional = list(itertools.takewhile(lambda a: not a.startswith(("-", "(", "!")), args)) or ["."]
        for a in positional:
            if hits(a, tree=verb in TREE_WRITERS):
                return WRITE
    return None


def _data_args(verb: str, args: list[str]) -> list[str]:
    """The arguments of a program that may name what it writes: all of them, but an interpreter's options and the
    script it runs. `python3 -m json.tool IN` only reads IN; it writes its second file."""
    if not INTERPRETERS.fullmatch(verb):
        return args
    if args[:2] == ["-m", "json.tool"]:
        return [a for a in args[2:] if not a.startswith("-") and not a.isdigit()][1:]
    if set(args) & INLINE_CODE:
        return args
    takes_value = VALUE_OPTIONS.get("python" if verb.startswith("python") else verb, set())
    k = 0
    while k < len(args) and args[k].startswith("-") and args[k] != "-" and not (verb in SHELLS and args[k] == "-s"):
        k += 2 if args[k] in takes_value else 1
    return args[k + 1:]  # after the script, or after `-` / `-s`, which read it from stdin


def _tar(args: list[str]) -> tuple[bool, str | None, str | None]:
    """(extracts, the archive it names, the folder it extracts into) for tar's arguments."""
    extract, archive, into, k = False, None, None, 0
    while k < len(args):
        a, value = args[k], args[k + 1] if k + 1 < len(args) else None
        if a.startswith("--"):
            name, eq, given = a.partition("=")
            extract = extract or name in ("--extract", "--get")
            if name in ("--directory", "--file"):
                if not eq:
                    given, k = value, k + 1
                into, archive = (given, archive) if name == "--directory" else (into, given)
        elif a.startswith("-") or k == 0 and re.fullmatch(r"[A-Za-z]+", a):
            cluster = a.lstrip("-")
            extract = extract or "x" in cluster
            if cluster == "C" or "f" in cluster:
                if cluster == "C":
                    into = value
                else:
                    archive = value
                k += 1
        k += 1
    return extract, archive, into


def _copy_writes(verb: str, args: list[str], scope: _Scope, hits, paths) -> bool:
    """cp, mv, ln, install and rsync write their destination; into a folder that holds the guard's paths, they
    write each source's name there. mv also removes its sources."""
    positional, target, k = [], None, 0
    while k < len(args):
        a = args[k]
        if a.startswith("--target-directory="):
            target = a.split("=", 1)[1]
        elif a in COPIERS[verb] and k + 1 < len(args):
            target = args[k + 1] if a == "-t" else target
            k += 1
        elif not a.startswith("-"):
            positional.append(a)
        k += 1
    if target is None and verb == "ln" and len(positional) == 1:
        target = "."
    if target is None:
        if len(positional) < 2:
            return False
        target, positional = positional[-1], positional[:-1]
    if verb == "mv" and any(hits(s, tree=True) for s in positional):
        return True
    if hits(target):
        return True
    (real, text), _found = paths(target)
    # `cp -r SRC/. DEST`, `cp -R SRC/ DEST`: each entry of SRC lands in DEST.
    contents = [s for s in positional if s.endswith("/") or s == "." or s.endswith("/.")]
    if contents and scope.holds(real, text):
        for source in contents:
            (src, _t), _f = paths(source)
            if not os.path.isdir(src) or any(scope.zone(os.path.join(real, n), os.path.join(text, n))
                                             or scope.hit(os.path.join(real, n), os.path.join(text, n))
                                             for n in os.listdir(src)):
                return True
    if not hits(target, tree=True):
        return False
    for source in positional:
        if source in contents:
            continue
        name = os.path.basename(source.rstrip("/"))
        if GLOB.search(source) or not name or verb == "rsync" and source.endswith("/") or \
                scope.zone(os.path.join(real, name), os.path.join(text, name)):
            return True
    return False


# git that discards or moves a whole work tree: in one that holds the guard's paths, it could replace them.
TREE_MOVES = {"stash", "merge", "rebase", "pull", "switch", "clean"}
WHOLE_TREE = {".", "./", "*", ":/"}


def _git_write(args: list[str], here: str, text_here: str, scope: _Scope, hits, paths) -> str | None:
    """git that writes in a guarded folder, writes a guarded path it names, clones into a folder that holds one, or
    discards or moves a whole work tree that holds one (`stash`, `checkout .`, `reset --hard`, `pull`), however the
    repo is named (`cd`, `-C`, `--work-tree`)."""
    k, real, text, work_tree = 0, here, text_here, None
    while k < len(args) and args[k].startswith("-"):
        option, eq, value = args[k].partition("=")
        if option in ("-C", "--work-tree", "--git-dir") and not eq and k + 1 < len(args):
            value, k = args[k + 1], k + 1
        if option == "-C" and value:
            (real, text), _found = paths(value)
        elif option == "--work-tree" and value:
            work_tree = paths(value)[0]
        k += 2 if option == "-c" and not eq else 1
    sub, rest = (args[k], args[k + 1:]) if k < len(args) else (None, [])
    if sub == "clone":
        positional = [a for n, a in enumerate(rest) if not a.startswith("-") and not (
            n and rest[n - 1] in ("-b", "--branch", "-o", "--origin", "--depth", "-c", "--config", "-j", "--reference"))]
        if positional:
            dest = positional[1] if len(positional) > 1 else re.sub(r"\.git$", "", positional[0].rstrip("/"))
            dest = os.path.basename(dest) if len(positional) == 1 else dest
            full = dest if dest.startswith(("/", "~", "$")) else os.path.join(text, dest)
            if hits(full, tree=True):
                return WRITE
        return None
    if sub in GIT_READS or sub is None or sub == "stash" and rest[:1] in (["list"], ["show"]):
        return None
    tree_real, tree_text = work_tree or (real, text)
    named = [a if a.startswith(("/", "~", "$")) else os.path.join(tree_text, a) for a in rest if not a.startswith("-")]
    if scope.hit(real, text) or scope.hit(tree_real, tree_text) or sub != "add" and any(hits(a) for a in named):
        return WRITE
    if _whole_tree(sub, rest, tree_real):
        top = _git(tree_real, "rev-parse", "--show-toplevel") if not work_tree and os.path.isdir(tree_real) else ""
        if scope.holds(tree_real, tree_text) or top and scope.holds(os.path.realpath(top), top):
            return WRITE
    return None


def _whole_tree(sub: str, rest: list[str], tree: str) -> bool:
    """git that discards or moves the whole work tree: the history moves, `reset --hard`, and `checkout` or `restore`
    of `.` or of no path (`checkout main`)."""
    if sub in TREE_MOVES or sub == "reset" and "--hard" in rest:
        return True
    if sub not in ("checkout", "restore") or sub == "restore" and {"--staged", "-S"} & set(rest) and not \
            {"--worktree", "-W"} & set(rest):
        return False
    if "--" in rest:
        named = rest[rest.index("--") + 1:]
    else:
        values = {"-s", "--source", "-b", "-B"}
        named = [a for n, a in enumerate(rest) if not a.startswith("-") and not (n and rest[n - 1] in values)]
        if sub == "checkout":  # a revision, or the paths that exist
            named = [a for a in named if os.path.exists(os.path.join(tree, a))]
    return not named or bool(WHOLE_TREE & set(named))


def default_branches(cwd: str) -> list[str]:
    head = _git(cwd, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    found = head.split("/", 1)[1] if "/" in head else ""
    return sorted({"main", found} - {""})


# ---------------------------------------------------------------- the checks

HEREDOC = re.compile(r"(?<!<)<<-?\s*['\"]?(\w+)['\"]?")
MESSAGE = re.compile(r"(\s(?:-m|--message|-t|--title|-b|--body)(?:=|\s+))(\"(?:[^\"\\]|\\.)*\"|'[^']*')")


def heredocs(command: str) -> list[tuple[str, list[str]]]:
    """The command's lines, with continuations joined and message text blanked, each with the bodies of the
    heredocs it opens, in order."""
    command = re.sub(r"\\\r?\n", " ", command)
    out: list[tuple[str, list[str]]] = []
    ends: list[str] = []
    for line in command.split("\n"):
        if ends:
            bodies = out[-1][1]
            if line.strip() == ends[0]:
                ends.pop(0)
            else:
                bodies[len(bodies) - len(ends)] += line + "\n"
            continue
        ends = HEREDOC.findall(line)
        # The values of message options say what a change is; they are not commands.
        out.append((MESSAGE.sub(r'\1""', line), [""] * len(ends)))
    return out


def runs_code(line: str) -> bool:
    """True when a line names a shell or an interpreter: a heredoc it opens may be code."""
    return any(INTERPRETERS.fullmatch(os.path.basename(w)) for w in _words(line))


def prepare(command: str) -> list[str]:
    """The command's lines, with continuations joined and message text blanked. A heredoc's body is left out
    (`git commit -F- <<EOF`, `cat > notes.md <<EOF`), unless the line feeds it to a shell or an interpreter: then
    its lines are judged too."""
    out = []
    for line, bodies in heredocs(command):
        out.append(line)
        if bodies and runs_code(line):
            for body in bodies:
                out += prepare(body)
    return out


def pushes_from_head(line: str) -> bool:
    """True when a `git push` names no branch, or pushes HEAD: it pushes whatever is checked out."""
    for segment in re.split(r"&&|\|\||;|\|", line):
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if "git" not in words:
            continue
        rest, i = words[words.index("git") + 1:], 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if rest[i] in ("-C", "-c") else 1
        if rest[i:i + 1] != ["push"]:
            continue
        args = [w for w in rest[i + 1:] if not w.startswith("-")]
        refs = args[1:]
        if not refs or any(r in ("HEAD", "@") for r in refs):
            return True
    return False


def check_command(command: str, branches: list[str], current: str = "", org: bool = True) -> str | None:
    """The reason the command is refused, or None when it may run. `org` False applies only the guard's own rules."""
    lines = prepare(command)
    rules = list(SELF_RULES)
    if org:
        rules += RULES + [(push_to_branch(b), f"direct push to {b}; push a branch and open a PR") for b in branches]
    stashed = any(STASHED.search(line) for line in lines)
    for pattern, reason in rules:
        if stashed and reason in DISCARDS:
            continue
        if any(re.search(pattern, line) and not (reason in EXEMPT and EXEMPT[reason].search(line))
               for line in lines):
            return reason
    if org and current in branches and any(pushes_from_head(line) for line in lines):
        return f"this pushes {current}, the default branch; switch to a branch and open a PR"
    return None


def resolve(path: str, cwd: str) -> str:
    """Where `path` really is: symlinks and `..` resolved in the directories that exist, the rest kept as written."""
    full = path if os.path.isabs(path) else os.path.join(cwd, path)
    directory, missing = os.path.dirname(full), []
    while not os.path.isdir(directory) and directory != os.path.dirname(directory):
        missing.insert(0, os.path.basename(directory))
        directory = os.path.dirname(directory)
    return os.path.join(os.path.realpath(directory), *missing, os.path.basename(full))


def guarded_paths() -> list[str]:
    """The user settings (a prefix: settings.json, settings.local.json), and the installed folders."""
    return [os.path.realpath(claude_dir()) + os.sep + "settings",
            *(os.path.realpath(d) + os.sep for d in installed_dirs())]


def check_path(path: str, cwd: str, org: bool = True, new_text: str = "") -> str | None:
    """The reason editing `path` is refused, or None when it is allowed. `org` False applies only the guard's own."""
    real = resolve(path, cwd)
    if any((real + os.sep).startswith(p) for p in guarded_paths()):
        return f"editing {path}: the org guard and the user-level Claude settings are for a human to change"
    if "disableAllHooks" in new_text:
        return f"editing {path}: turning hooks off is for a human"
    if not org:
        return None
    if ".." in real.split(os.sep):
        # A `..` that survives resolution goes through a directory that does not exist yet.
        return f"editing {path}: paths through '..' cannot be checked; use the direct path"
    name = os.path.basename(real)
    if name.endswith(EXAMPLE_SUFFIXES):
        return None
    if any(fnmatch.fnmatchcase(name, p) for p in SECRET_FILES):
        return f"editing {path}: secret files are for a human to change"
    if any(fnmatch.fnmatchcase(name, p) for p in KEY_FILES):
        return f"editing {path}: key material is for a human to handle"
    return None


def edited_files(tool_input: dict) -> list[str]:
    names = [tool_input.get(k) for k in ("file_path", "notebook_path", "path")]
    return [line for n in names if isinstance(n, str) for line in n.split("\n") if line]


def new_text(tool_input: dict) -> str:
    parts = [tool_input.get(k) for k in ("new_string", "content", "new_source")]
    parts += [e.get("new_string") for e in tool_input.get("edits") or [] if isinstance(e, dict)]
    return "\n".join(p for p in parts if isinstance(p, str))


# ---------------------------------------------------------------- the hook

def main(argv: list[str]) -> int:
    kind = argv[0] if argv else ""
    if kind not in ("bash", "paths"):
        print("usage: guard.py bash|paths  (a PreToolUse hook: the tool call as JSON on stdin)", file=sys.stderr)
        return 1
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0  # nothing to judge
    if not isinstance(event, dict):
        return 0
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else os.getcwd()
    reason = None
    if kind == "bash":
        command = tool_input.get("command")
        if isinstance(command, str):
            reason = check_attribution(command, cwd) or check_moves(command, cwd)
        if isinstance(command, str) and not reason:
            org = in_org(cwd) or any(in_org(d) for d in command_dirs(command, cwd))
            current = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD") if org else ""
            reason = check_command(command, default_branches(cwd) if org else [], current, org)
    else:
        text = new_text(tool_input)
        for f in edited_files(tool_input):
            real = resolve(f, cwd)
            reason = check_path(f, cwd, in_org(cwd) or in_org(nearest_dir(os.path.dirname(real))), text)
            if reason:
                break
    if reason:
        config = org_config()
        print(f"Blocked by the {config[0] + ' org guard' if config else 'org guard'}: {reason}.\n"
              "If this is genuinely needed, stop and ask a human to do it.", file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
