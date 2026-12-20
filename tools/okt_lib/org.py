"""The org a content checkout serves: `okt.org.json` at its root (docs/MULTI-ORG.md).

Everything that names the org reads it from here: the org on GitHub, its title in session text, the directory its
repos publish in, and the plugins and marketplaces `okt standard` turns on. A missing or invalid file stops okt
with the reason: guessing an org would show one org's knowledge, or apply its rules, in another org's repos.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

CONFIG_FILE = "okt.org.json"
SCHEMA = 1

# Every pattern is matched against the whole value (fullmatch): `$` alone would let a trailing newline through.
OWNER = r"(?![^/]*--)[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?"  # a GitHub org or user name, lower case
NAME = r"(?!\.\.?\Z)[a-z0-9._-]{1,100}"
REPO = re.compile(rf"{OWNER}/{NAME}")  # this content repo: in the org, so lower case like it
SOURCE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}")  # any GitHub repo
ORG = re.compile(OWNER)
SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")  # a plugin or marketplace name
MANIFEST_DIR = re.compile(r"\.[a-z0-9][a-z0-9-]{0,30}")
# Directories that already mean something to git, Claude Code, GitHub or the org standard.
RESERVED_DIRS = {".git", ".github", ".claude", ".claude-plugin", ".agents", ".vscode", ".idea", ".cache",
                 ".config", ".local"}
TITLE = re.compile(r"[^\x00-\x1f\x7f-\x9f\u2028\u2029`<>]{1,60}")  # one plain line of text
KEYS = {"schema", "org", "title", "repo", "manifest_dir", "sdlc_plugin", "plugins", "marketplaces"}
# Optional keys: the org's UI skills, the plugin the SDLC commands moved from, plugins `okt standard` turns off, the
# tool `okt standard bootstrap` sets a new repo up with, and what `okt standard` removes from a repo.
OPTIONAL = {"ui_skills", "renamed_from", "retired_plugins", "bootstrap", "standard"}
COMMIT = re.compile(r"[0-9a-f]{40}")
MODULES = re.compile(r"[a-z0-9-]+(?:,[a-z0-9-]+)*")
# A path inside a repo: no absolute path, no `.` or `..` part, nothing in `.git`.
REPO_PATH = re.compile(r"(?!(?:.*/)?\.git(?:/|\Z))\.?[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
                       r"(?:/\.?[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*)*")
WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.ya?ml")
# One argument of the bootstrap tool's command: plain text, or a placeholder okt fills in.
ARG = re.compile(r"[A-Za-z0-9_.,=:/@+-]+|\{(?:stack|owners|modules)\}")
BOOTSTRAP_KEYS = {"repo", "commit", "modules", "command"}
BOOTSTRAP_OPTIONAL = {"stacks", "extras"}
STANDARD_KEYS = {"remove_workflows", "plugin_replaces"}
UI_SKILL_ROLES = ("build", "mockup", "audit")  # build a screen, show a change of look as mockups, audit screens
COMMAND = re.compile(rf"/({SLUG.pattern}):{SLUG.pattern}")  # a plugin's slash command: /acme:ui-craft
PLUGIN_ID = re.compile(rf"{SLUG.pattern}@{SLUG.pattern}")


class OrgError(ValueError):
    pass


class Bootstrap(NamedTuple):
    """The org's bootstrap tool (okt.org.json `bootstrap`): the engine knows no tool's interface, so the config gives
    its command line."""
    repo: str  # GitHub OWNER/NAME
    commit: str  # the pinned commit every repo is set up from
    modules: str  # comma-separated, filled in for `{modules}` with the extras a repo asks for
    command: tuple[str, ...]  # the script in the tool's checkout, then its arguments, with `{stack}`, `{owners}`, `{modules}`
    stacks: tuple[str, ...] = ()  # the values `--stack` takes, for `{stack}`
    extras: tuple[str, ...] = ()  # the modules `--with` may add


@dataclass(frozen=True)
class Org:
    org: str  # the GitHub org, lower case
    title: str  # how sessions name it: "Acme Corp"
    repo: str  # this content repo, OWNER/NAME
    manifest_dir: str  # where the org's repos publish: ".acme"
    sdlc_plugin: str  # the plugin whose commands AGENTS.md names, as name@marketplace
    plugins: tuple[str, ...]  # every plugin `okt standard` enables, as name@marketplace
    marketplaces: tuple[tuple[str, str], ...]  # (name, OWNER/NAME on GitHub)
    ui_skills: tuple[tuple[str, str], ...] = ()  # (role, slash command), in UI_SKILL_ROLES order
    renamed_from: tuple[tuple[str, str], ...] = ()  # (old plugin name, the SDLC plugin's name)
    retired_plugins: tuple[str, ...] = ()  # name@marketplace, which `okt standard init` disables
    # The bootstrap tool, or None when the org has none.
    bootstrap: Bootstrap | None = None
    # Paths `okt standard init` removes from a repo and `check` fails on: workflows the org can't or won't run, and
    # the copies of what the SDLC plugin provides that the org's bootstrap tool writes. Empty unless the org asks.
    remove_workflows: tuple[str, ...] = ()
    plugin_replaces: tuple[str, ...] = ()
    # What a newer engine may know and this one doesn't: unknown keys, read past and reported by build and doctor.
    warnings: tuple[str, ...] = field(default=(), compare=False)

    @property
    def plugin_name(self) -> str:
        return self.sdlc_plugin.split("@")[0]

    def command(self, skill: str) -> str:
        """A slash command of the SDLC plugin: `/sdlc:ship`."""
        return f"/{self.plugin_name}:{skill}"

    def marketplace_source(self, name: str) -> dict:
        return {"source": {"source": "github", "repo": dict(self.marketplaces)[name]}, "autoUpdate": True}


def parse(data: object, where: str = CONFIG_FILE) -> Org:
    """Validate the config's JSON value. Every field is required: there are no defaults to fall back on. A key this
    engine doesn't know is a warning, never an error, so an engine installed before a newer config still reads it."""
    def fail(msg: str):
        raise OrgError(f"{where}: {msg}")

    if not isinstance(data, dict):
        fail("must be a JSON object")
    unknown = sorted(set(data) - KEYS - OPTIONAL)
    missing = sorted(KEYS - set(data))
    if missing:
        fail(f"missing keys: {', '.join(missing)}")
    if type(data["schema"]) is not int or data["schema"] != SCHEMA:
        fail(f"schema must be {SCHEMA}")

    def text(key: str, pattern: re.Pattern) -> str:
        v = data[key]
        if not isinstance(v, str) or not pattern.fullmatch(v):
            fail(f"`{key}` must match {pattern.pattern}")
        return v

    org, title, repo, mdir = (text("org", ORG), text("title", TITLE), text("repo", REPO),
                              text("manifest_dir", MANIFEST_DIR))
    if mdir in RESERVED_DIRS:
        fail(f"`manifest_dir` {mdir} is reserved")
    if repo.split("/")[0] != org:
        fail(f"`repo` {repo} must belong to the org {org}")
    markets = data["marketplaces"]
    if not isinstance(markets, dict) or not markets:
        fail("`marketplaces` must map at least one name to OWNER/NAME")
    for name, src in markets.items():
        if not SLUG.fullmatch(name):
            fail(f"marketplace name {name!r} must match {SLUG.pattern}")
        if not isinstance(src, str) or not SOURCE.fullmatch(src) or src.split("/")[1] in (".", ".."):
            fail(f"marketplace {name!r}: the source must be a GitHub OWNER/NAME, not {src!r}")
    plugins = data["plugins"]
    if (not isinstance(plugins, list) or not plugins or not all(isinstance(p, str) for p in plugins)
            or len(set(plugins)) != len(plugins)):
        fail("`plugins` must be a non-empty list of distinct name@marketplace")
    for p in plugins:
        name, _, market = p.partition("@") if isinstance(p, str) else ("", "", "")
        if not SLUG.fullmatch(name) or market not in markets:
            fail(f"plugin {p!r} must be name@marketplace, with the marketplace listed in `marketplaces`")
    sdlc = data["sdlc_plugin"]
    if sdlc not in plugins:
        fail("`sdlc_plugin` must be one of `plugins`")
    names = {p.split("@")[0] for p in plugins}
    # An optional key, when present, holds at least one entry: an empty one would read as set and mean nothing.
    ui = data.get("ui_skills", {})
    if "ui_skills" in data and (not isinstance(ui, dict) or not ui or not set(ui) <= set(UI_SKILL_ROLES)):
        fail(f"`ui_skills` must map some of {', '.join(UI_SKILL_ROLES)} to a slash command")
    for role, cmd in ui.items():
        m = COMMAND.fullmatch(cmd) if isinstance(cmd, str) else None
        if not m or m.group(1) not in names:
            fail(f"`ui_skills` {role}: {cmd!r} must be /plugin:skill of a plugin in `plugins`")
    renames = data.get("renamed_from", {})
    if "renamed_from" in data and (not isinstance(renames, dict) or not renames):
        fail("`renamed_from` must map an old plugin name to the SDLC plugin's name")
    for old, new in renames.items():
        if not SLUG.fullmatch(old) or new != sdlc.split("@")[0] or old == new:
            fail(f"`renamed_from` {old!r}: must be a plugin name mapped to {sdlc.split('@')[0]!r}, the SDLC plugin's")
    retired = data.get("retired_plugins", [])
    if "retired_plugins" in data and (
            not isinstance(retired, list) or not retired
            or not all(isinstance(p, str) and PLUGIN_ID.fullmatch(p) and p not in plugins for p in retired)
            or len(set(retired)) != len(retired)):
        fail("`retired_plugins` must be a non-empty list of distinct name@marketplace not in `plugins`")
    def strings(v: object, pattern: re.Pattern) -> bool:
        """A non-empty list of distinct strings, each matching `pattern`."""
        return (isinstance(v, list) and bool(v) and len(set(map(str, v))) == len(v)
                and all(isinstance(x, str) and pattern.fullmatch(x) for x in v))

    boot = data.get("bootstrap")
    if "bootstrap" in data and (
            not isinstance(boot, dict) or not BOOTSTRAP_KEYS <= set(boot) <= BOOTSTRAP_KEYS | BOOTSTRAP_OPTIONAL
            or not isinstance(boot["repo"], str) or not SOURCE.fullmatch(boot["repo"])
            or boot["repo"].split("/")[1] in (".", "..")
            or not isinstance(boot["commit"], str) or not COMMIT.fullmatch(boot["commit"])
            or not isinstance(boot["modules"], str) or not MODULES.fullmatch(boot["modules"])
            or not isinstance(boot["command"], list) or not boot["command"]
            or not all(isinstance(a, str) and ARG.fullmatch(a) for a in boot["command"])
            or not REPO_PATH.fullmatch(boot["command"][0])
            or ("stacks" in boot and not strings(boot["stacks"], SLUG))
            or ("extras" in boot and not strings(boot["extras"], SLUG))
            or ("{stack}" in boot["command"]) != ("stacks" in boot)):
        fail("`bootstrap` must be {\"repo\": a GitHub OWNER/NAME, \"commit\": its pinned 40-hex commit, "
             "\"modules\": comma-separated module names, \"command\": [the script in the tool's checkout, its "
             "arguments, with {stack}, {owners} and {modules} for what okt fills in], and, optional, \"stacks\": "
             "the values of {stack} (given exactly when the command has it), \"extras\": modules a repo may add}")
    std = data.get("standard", {})
    if "standard" in data and (not isinstance(std, dict) or not std or not set(std) <= STANDARD_KEYS
                               or ("remove_workflows" in std and not strings(std["remove_workflows"], WORKFLOW))
                               or ("plugin_replaces" in std and not strings(std["plugin_replaces"], REPO_PATH))):
        fail("`standard` must hold some of \"remove_workflows\": [.github/workflows/<file>.yml paths] and "
             "\"plugin_replaces\": [paths in a repo that the SDLC plugin replaces]")
    return Org(org=org, title=title, repo=repo, manifest_dir=mdir, sdlc_plugin=sdlc, plugins=tuple(plugins),
               marketplaces=tuple(sorted(markets.items())),
               ui_skills=tuple((r, ui[r]) for r in UI_SKILL_ROLES if r in ui),
               renamed_from=tuple(sorted(renames.items())), retired_plugins=tuple(retired),
               bootstrap=Bootstrap(boot["repo"], boot["commit"], boot["modules"], tuple(boot["command"]),
                                   tuple(boot.get("stacks", ())), tuple(boot.get("extras", ()))) if boot else None,
               remove_workflows=tuple(std.get("remove_workflows", ())),
               plugin_replaces=tuple(std.get("plugin_replaces", ())),
               warnings=tuple(f"{where}: unknown key {k!r}, ignored (an engine newer than this one may read it)"
                              for k in unknown))


def load(root: Path) -> Org:
    path = Path(root) / CONFIG_FILE
    try:
        raw = path.read_text()
    except OSError as e:
        raise OrgError(f"{path}: cannot read the org config ({e.strerror or e}); see docs/MULTI-ORG.md") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise OrgError(f"{path}: not valid JSON ({e})") from None
    return parse(data, str(path))
