"""Typed actions: schema checking, rendering, planning, validation, and applying into a checkout."""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from . import core
from .core import Action, Node, as_list, detect_repo, rel

# ---------------------------------------------------------------- actions
#
# An action is a contract made executable: a provider node declares the inputs it
# needs (a JSON Schema subset) and templates that render them into a PR against
# the provider repo. Rendering is pure: okt never commits, pushes, or calls an API.
# The agent writes the files (through the target repo's own hooks) and opens the PR.

SCHEMA_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list}
FILTERS = {
    "raw": lambda v: v if isinstance(v, str) else json.dumps(v),
    # A JSON string or list of strings is a valid HCL literal. `${` and `%{` are escaped so a value can
    # never become an HCL interpolation or directive, even if an action's pattern is too loose.
    "hcl": lambda v: json.dumps(v).replace("${", "$${").replace("%{", "%%{"),
    "snake": lambda v: re.sub(r"[^a-z0-9]+", "_", str(v).lower()).strip("_"),
    "bullets": lambda v: "\n".join(f"- `{x}`" for x in v) if v else "- (none)",
    # Free text in a PR body: inside a fence it can't add headings, ticked checklists, or links.
    "fenced": lambda v: "~~~text\n" + str(v).replace("~~~", "~ ~ ~").rstrip() + "\n~~~",
}
TEMPLATE_RE = re.compile(r"\{\{\s*(\w+)\s*(?:\|\s*(\w+)\s*)?\}\}")


class InputError(ValueError):
    pass


def check_value(name: str, value, prop: dict) -> list[str]:
    errs = []
    typ = prop.get("type", "string")
    py = SCHEMA_TYPES.get(typ) if isinstance(typ, str) else None
    if py is None:
        return [f"{name}: unsupported type {typ!r}"]
    if not isinstance(value, py) or (typ == "integer" and isinstance(value, bool)):
        return [f"{name}: expected {typ}, got {type(value).__name__}"]
    if "enum" in prop and value not in prop["enum"]:
        errs.append(f"{name}: {value!r} is not one of {prop['enum']}")
    if typ == "string":
        if "pattern" in prop and not re.fullmatch(prop["pattern"], value):
            errs.append(f"{name}: {value!r} does not match {prop['pattern']}")
        if len(value) < prop.get("minLength", 0):
            errs.append(f"{name}: shorter than {prop['minLength']}")
        if "maxLength" in prop and len(value) > prop["maxLength"]:
            errs.append(f"{name}: longer than {prop['maxLength']}")
    if typ == "integer":
        if "minimum" in prop and value < prop["minimum"]:
            errs.append(f"{name}: {value} is below the minimum {prop['minimum']}")
        if "maximum" in prop and value > prop["maximum"]:
            errs.append(f"{name}: {value} is above the maximum {prop['maximum']}")
    if typ == "array":
        if len(value) < prop.get("minItems", 0):
            errs.append(f"{name}: needs at least {prop['minItems']} item(s)")
        if "maxItems" in prop and len(value) > prop["maxItems"]:
            errs.append(f"{name}: at most {prop['maxItems']} item(s)")
        if prop.get("uniqueItems") and len(set(map(json.dumps, value))) != len(value):
            errs.append(f"{name}: items must be unique")
        for i, item in enumerate(value):
            errs += check_value(f"{name}[{i}]", item, prop.get("items", {}))
    return errs


def resolve_inputs(action: Action, given: dict) -> dict:
    """Apply defaults and validate against the action's schema. Raises InputError listing every problem."""
    schema = action.inputs
    props = schema.get("properties", {})
    errs = [f"{k}: unknown input (known: {', '.join(props)})" for k in given if k not in props]
    values = {}
    for k, prop in props.items():
        if k in given:
            values[k] = given[k]
        elif "default" in prop:
            values[k] = prop["default"]
        elif k in schema.get("required", []):
            errs.append(f"{k}: required")
    for k, v in values.items():
        errs += check_value(k, v, props[k])
    if errs:
        raise InputError("; ".join(errs))
    return values


def coerce_cli(action: Action, pairs: list[str]) -> dict:
    """--set key=value, typed from the schema. Arrays are comma-separated."""
    props = action.inputs.get("properties", {})
    out: dict = {}
    for pair in pairs:
        if "=" not in pair:
            raise InputError(f"--set {pair!r}: expected KEY=VALUE")
        k, v = pair.split("=", 1)
        typ = props.get(k, {}).get("type", "string")
        if typ == "array":
            out[k] = [x.strip() for x in v.split(",") if x.strip()]
        elif typ == "integer":
            try:
                out[k] = int(v)
            except ValueError:
                raise InputError(f"{k}: expected integer, got {v!r}") from None
        elif typ == "boolean":
            if v.lower() not in ("true", "false"):
                raise InputError(f"{k}: expected true or false, got {v!r}")
            out[k] = v.lower() == "true"
        else:
            out[k] = v
    return out


def render(template: str, values: dict) -> str:
    def sub(m):
        name, filt = m.group(1), m.group(2) or "raw"
        if name not in values:
            raise InputError(f"template uses undeclared input {name!r}")
        if filt not in FILTERS:
            raise InputError(f"template uses unknown filter {filt!r}")
        return FILTERS[filt](values[name])
    return TEMPLATE_RE.sub(sub, template)


def template_file(action: Action, name) -> Path:
    """A template inside the action's own directory: no absolute paths, no .., no symlinks."""
    if not isinstance(name, str) or not name or name.startswith(("/", "~")) or ".." in Path(name).parts:
        raise InputError(f"template {name!r} must be a relative path inside the action directory")
    p = action.path
    for part in Path(name).parts:
        p = p / part
        if p.is_symlink():
            raise InputError(f"template {name!r} passes through a symlink")
    if not p.is_file():
        raise InputError(f"template {name!r} not found")
    return p


def safe_relpath(path: str) -> bool:
    parts = Path(path).parts
    return (bool(parts) and not Path(path).is_absolute() and ".." not in parts and not path.startswith("~")
            and not any(p.lower() == ".git" for p in parts))


EDIT_KINDS = {"hcl_map_entry"}
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def insert_map_entry(text: str, map_name: str, key: str, entry: str) -> str:
    """Add `entry` (which declares `key = {...}`) to the top-level HCL map `map_name = { ... }`.

    Deliberately narrow: the map must be written as `name = {}` or as `name = {` ... a line `}` at column 0.
    Refuses anything else, and refuses a key that is already there. Entries are indented two spaces and
    separated by a blank line, which is what `terraform fmt` keeps.
    """
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if re.match(rf"^{re.escape(map_name)}\s*=", ln)]
    if len(starts) != 1:
        raise InputError(f"expected exactly one top-level `{map_name} = ...` line, found {len(starts)}")
    i = starts[0]
    body = ["  " + ln if ln.strip() else "" for ln in entry.strip("\n").splitlines()]
    if re.match(rf"^{re.escape(map_name)}\s*=\s*\{{\s*\}}\s*$", lines[i]):
        new = lines[:i] + [f"{map_name} = {{", *body, "}"] + lines[i + 1:]
    elif re.match(rf"^{re.escape(map_name)}\s*=\s*\{{\s*$", lines[i]):
        end = next((j for j in range(i + 1, len(lines)) if re.match(r"^\}\s*$", lines[j])), None)
        if end is None:
            raise InputError(f"`{map_name} = {{` has no closing `}}` at column 0")
        block = lines[i + 1:end]
        if any(re.match(rf'^ {{2}}"?{re.escape(key)}"?\s*=', ln) for ln in block):
            raise InputError(f"`{key}` is already in `{map_name}`")
        sep = [""] if any(ln.strip() for ln in block) and block[-1].strip() else []
        new = lines[:end] + sep + body + lines[end:]
    else:
        raise InputError(f"`{map_name}` is not written as a literal map (`{map_name} = {{ ... }}`)")
    return "\n".join(new) + "\n"


def plan_action(action: Action, given: dict) -> dict:
    values = resolve_inputs(action, given)
    out = action.spec.get("output", {})
    allowed = action.spec.get("allowed_paths", [])

    def checked_path(template: str) -> str:
        path = render(template, values)
        if not safe_relpath(path) or not any(fnmatch.fnmatch(path, g) for g in allowed):
            raise InputError(f"rendered path {path!r} is outside allowed_paths {allowed}")
        return path

    files, edits = [], []
    for f in out.get("files", []):
        path = checked_path(f["path"])
        if any(x["path"] == path for x in files):
            raise InputError(f"two output files render to {path!r}")
        files.append({"path": path, "content": render(template_file(action, f["template"]).read_text(), values)})
    for ed in out.get("edits", []):
        path, key = checked_path(ed["path"]), render(ed["key"], values)
        if any(x["path"] == path for x in files + edits):
            raise InputError(f"{path!r} is both created and edited, or edited twice")
        content = render(template_file(action, ed["template"]).read_text(), values)
        first = content.strip("\n").splitlines()[0] if content.strip() else ""
        if not re.match(rf'^"?{re.escape(key)}"?\s*=\s*\{{', first):
            raise InputError(f"edit template must start with `{key} = {{`")
        edits.append({"path": path, "kind": ed["kind"], "map": ed["map"], "key": key, "content": content})
    body = render(template_file(action, out["body_template"]).read_text(), values) if out.get("body_template") else ""
    return {
        "action": action.id,
        "status": action.status,
        "target_repo": action.target_repo,
        "branch": render(out.get("branch", f"feat/{action.id.rsplit('/', 1)[-1]}"), values),
        "title": render(out.get("title", action.title), values),
        "body": body,
        "files": files,
        "edits": edits,
        "requires": as_list(action.spec.get("requires")),
        "inputs": values,
    }


def tool_name(action_id: str) -> str:
    """The MCP tool name for an action. okt validate rejects collisions."""
    return ("plan_" + re.sub(r"[^A-Za-z0-9_-]", "_", action_id))[:64]


def signature(action: Action) -> str:
    props = action.inputs.get("properties", {})
    req = set(action.inputs.get("required", []))
    lines = [f"Target: `{action.target_repo}` (opens a PR there). Status: {action.status}."]
    for r in as_list(action.spec.get("requires")):
        lines.append(f"Requires: {r}")
    lines.append("Inputs:")
    for k, p in props.items():
        bits = [p.get("type", "string")]
        if "enum" in p:
            bits.append("one of " + "|".join(map(str, p["enum"])))
        elif "pattern" in p:
            bits.append(f"pattern `{p['pattern']}`")
        if "default" in p:
            bits.append(f"default {json.dumps(p['default'])}")
        flag = "required" if k in req else "optional"
        lines.append(f"- `{k}` ({flag}; {', '.join(bits)}): {p.get('description', '')}")
    out = action.spec.get("output", {})
    changes = [f"creates `{f['path']}`" for f in out.get("files", [])]
    changes += [f"adds an entry to `{e['map']}` in `{e['path']}`" for e in out.get("edits", [])]
    if changes:
        lines.append("Changes: " + "; ".join(changes) + ".")
    lines.append(f"Plan it with `okt action plan {action.id} --set key=value ...`; "
                 "nothing is written until you apply it in a checkout of the target repo.")
    return "\n".join(lines)


def file_uses(template: str) -> set[str]:
    return {m.group(1) for m in TEMPLATE_RE.finditer(template)}


def validate_action(a: Action, root: Node, today: dt.date) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    f = rel(a.path / "action.json")
    required = ("title", "summary", "owners", "review_by", "inputs", "output", "allowed_paths", "example")
    for k in required + (() if a.repo else ("target_repo",)):
        if not a.spec.get(k):
            errors.append(f"{f}: missing `{k}`")
    if not isinstance(a.spec, dict):
        return [f"{f}: must be a JSON object"], []
    if a.status not in ("draft", "active"):
        errors.append(f"{f}: status must be draft or active")
    if a.target_repo and a.node is not None and a.target_repo not in a.node.repos:
        errors.append(f"{f}: target_repo {a.target_repo} is not bound to `{core.node_label(a.node.id)}`; "
                      "an action belongs to the node that owns its target repo")
    if a.repo and a.target_repo != a.repo.lower():
        errors.append(f"{f}: target_repo {a.target_repo} is not {a.repo}; a repo publishes actions only for itself")
    if not a.when:
        warnings.append(f"{f}: no `when` triggers; agents only find it by listing actions")
    rb = a.spec.get("review_by")
    if rb:
        try:
            if dt.date.fromisoformat(str(rb)) < today:
                warnings.append(f"{f}: review_by {rb} has passed; re-verify or update it")
        except ValueError:
            errors.append(f"{f}: review_by {rb!r} is not YYYY-MM-DD")
    schema = a.inputs
    props = schema.get("properties", {}) if isinstance(schema, dict) else {}
    if schema and (schema.get("type") != "object" or schema.get("additionalProperties") is not False):
        errors.append(f"{f}: inputs must be type object with additionalProperties: false")
    for k in schema.get("required", []) if isinstance(schema, dict) else []:
        if k not in props:
            errors.append(f"{f}: required input {k!r} is not in properties")
    # Inputs that land in files must be constrained, so no input can inject code into the target repo.
    out = a.spec.get("output", {})
    shape = []
    if not isinstance(out, dict):
        shape.append("`output` must be an object")
        out = {}
    for k in ("files", "edits"):
        if k in out and not (isinstance(out[k], list) and all(isinstance(x, dict) for x in out[k])):
            shape.append(f"`output.{k}` must be a list of objects")
            out = {**out, k: []}
    if not isinstance(props, dict):
        shape.append("`inputs.properties` must be an object")
        props = {}
    if not isinstance(a.spec.get("allowed_paths", []), list):
        shape.append("`allowed_paths` must be a list")
    for k in ("branch", "title", "body_template"):
        if k in out and not isinstance(out[k], str):
            shape.append(f"`output.{k}` must be a string")
    if shape:
        return errors + [f"{f}: {m}" for m in shape], warnings
    file_inputs: set[str] = set()
    for fl in out.get("files", []):
        try:
            tpl = template_file(a, fl.get("template"))
        except InputError as e:
            errors.append(f"{f}: {e}")
            continue
        file_inputs |= file_uses(tpl.read_text()) | file_uses(fl.get("path", ""))
    for ed in out.get("edits", []):
        if ed.get("kind") not in EDIT_KINDS:
            errors.append(f"{f}: edit kind {ed.get('kind')!r} is not one of {sorted(EDIT_KINDS)}")
        if not IDENT_RE.match(str(ed.get("map", ""))):
            errors.append(f"{f}: edit map {ed.get('map')!r} is not an HCL identifier")
        try:
            tpl = template_file(a, ed.get("template"))
        except InputError as e:
            errors.append(f"{f}: {e}")
            continue
        file_inputs |= file_uses(tpl.read_text()) | file_uses(ed.get("path", "")) | file_uses(ed.get("key", ""))
    file_inputs |= file_uses(out.get("branch", ""))
    for k, p in props.items():
        typ = p.get("type", "string") if isinstance(p, dict) else None
        if not isinstance(typ, str) or typ not in SCHEMA_TYPES:
            errors.append(f"{f}: input {k!r} has unsupported type {typ!r} (one of {', '.join(SCHEMA_TYPES)})")
        elif typ == "array" and p.get("items", {}).get("type", "string") not in ("string", "integer", "boolean"):
            errors.append(f"{f}: input {k!r} must be an array of scalars (no nested arrays or objects)")
    for k in sorted(file_inputs):
        p = props.get(k)
        if not isinstance(p, dict):
            continue  # reported as undeclared when the example renders
        leaf = p.get("items", {}) if p.get("type") == "array" else p
        if leaf.get("type", "string") == "string" and "enum" not in leaf and "pattern" not in leaf:
            errors.append(f"{f}: input {k!r} reaches a file or branch but has no pattern or enum")
    if out.get("body_template"):
        try:
            body_tpl = template_file(a, out["body_template"]).read_text()
            for m in TEMPLATE_RE.finditer(body_tpl):
                p = props.get(m.group(1))
                if isinstance(p, dict) and p.get("type", "string") == "string" and "enum" not in p \
                        and "pattern" not in p and m.group(2) != "fenced":
                    warnings.append(f"{f}: free-text input {m.group(1)!r} reaches the PR body unfenced; use "
                                    f"{{{{{m.group(1)}|fenced}}}} so it can't add headings or ticked checklists")
        except InputError as e:
            errors.append(f"{f}: body_template: {e}")
    for g in a.spec.get("allowed_paths", []):
        if not isinstance(g, str) or not safe_relpath(g.replace("*", "x")):
            errors.append(f"{f}: allowed_paths entry {g!r} must be a relative path pattern outside .git/")
    if a.spec.get("example") and not any(e.startswith(f) for e in errors):
        try:
            plan_action(a, a.spec["example"])
        except (InputError, KeyError, OSError, TypeError, ValueError, AttributeError) as e:
            errors.append(f"{f}: example does not plan: {e}")
    return errors, warnings


def default_base(git: list[str]) -> str | None:
    """The ref a new branch starts from: origin's default branch, else origin/main, else main."""
    head = subprocess.run([*git, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"],
                          capture_output=True, text=True).stdout.strip()
    for ref in (head, "origin/main", "main"):
        if ref and subprocess.run([*git, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}"],
                                  capture_output=True).returncode == 0:
            return ref
    return None


def apply_plan(a: Action, plan: dict, checkout: Path, allow_draft: bool, base: str | None = None) -> int:
    """Write a plan's files into a checkout on a new branch from the default branch.

    Every check runs before anything changes. Never commits or pushes.
    """
    def fail(msg: str) -> int:
        print(f"okt: {msg}", file=sys.stderr)
        return 1

    def git_out(*args: str) -> tuple[int, str]:
        r = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True)
        return r.returncode, r.stdout.strip() or r.stderr.strip()

    if a.status != "active" and not allow_draft:
        return fail(f"{a.id} is a draft ({'; '.join(plan['requires']) or 'not yet active'}); pass --allow-draft to try it")
    code, top = git_out("rev-parse", "--show-toplevel")
    if code or Path(top).resolve() != checkout.resolve():
        return fail(f"{checkout} is not the top of a git checkout ({top})")
    if detect_repo(str(checkout)) != a.target_repo:
        return fail(f"{checkout} is not a checkout of {a.target_repo}")
    if git_out("status", "--porcelain")[1]:
        return fail(f"{checkout} has uncommitted changes; commit or stash them first")
    git = ["git", "-C", str(checkout)]
    base = base or default_base(git)
    if not base or git_out("rev-parse", "-q", "--verify", f"{base}^{{commit}}")[0]:
        return fail(f"no base ref to branch from ({base or 'origin/HEAD, origin/main, main'}); pass --base")
    if not git_out("rev-parse", "-q", "--verify", f"refs/heads/{plan['branch']}")[0]:
        return fail(f"branch {plan['branch']} already exists in {checkout}")
    for f in plan["files"]:
        if not git_out("cat-file", "-e", f"{base}:{f['path']}")[0]:
            return fail(f"{f['path']} already exists on {base}; this action only creates files")
    edited: dict[str, str] = {}  # computed against the base's copy, before anything changes
    for ed in plan.get("edits", []):
        code, _ = git_out("cat-file", "-e", f"{base}:{ed['path']}")
        if code:
            return fail(f"{ed['path']} does not exist on {base}, so the entry has nowhere to go")
        try:
            raw = subprocess.run(["git", "-C", str(checkout), "show", f"{base}:{ed['path']}"],
                                 capture_output=True, text=True, check=True).stdout
            edited[ed["path"]] = insert_map_entry(raw, ed["map"], ed["key"], ed["content"])
        except InputError as e:
            return fail(f"cannot add `{ed['key']}` to {ed['path']} on {base}: {e}")
    for path in [f["path"] for f in plan["files"]] + [e["path"] for e in plan.get("edits", [])]:
        if not safe_relpath(path):
            return fail(f"refusing to write {path!r}")
        parts = Path(path).parts
        for i in range(1, len(parts) + 1):  # what the base commit has at each prefix: never a symlink
            prefix = "/".join(parts[:i])
            code, entry = git_out("ls-tree", base, "--", prefix)
            if entry.startswith("120000") or (code == 0 and entry.startswith("160000")):
                return fail(f"{path} passes through a symlink or submodule on {base}; refusing to write outside the checkout")
    code, git_dir = git_out("rev-parse", "--absolute-git-dir")
    if code:
        return fail(f"cannot find the git directory of {checkout}")
    body_file = Path(git_dir) / "OKT_PR_BODY.md"
    try:
        body_file.write_text(plan["body"])
    except OSError as e:
        return fail(f"cannot write {body_file}: {e}")

    code, err = git_out("checkout", "-q", "--no-track", "-b", plan["branch"], base)
    if code:
        return fail(f"could not create branch {plan['branch']} from {base}: {err}")
    written: list[str] = []
    try:
        for f in plan["files"]:
            dest = checkout / f["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f["content"])
            written.append(f["path"])
        for path, content in edited.items():
            (checkout / path).write_text(content)
            written.append(path)
    except OSError as e:
        return fail(f"writing {f['path']} failed: {e}. Left behind: branch {plan['branch']} (checked out), "
                    f"files {written or 'none'}. Undo with `git checkout -` and `git branch -D {plan['branch']}`.")
    print(f"okt: wrote {len(written)} file(s) on branch {plan['branch']} (from {base}) in {checkout}:")
    for path in written:
        print(f"  {path}")
    print(f"PR title: {plan['title']}\nPR body:  {body_file}\n"
          f"Next: run the target repo's checks (`make check`), commit, push, and open the PR. A human merges.")
    return 0


