#!/usr/bin/env bash
# SessionStart hook: prints this repo's inherited org context from
# {{repo}}. Claude Code adds a SessionStart hook's stdout
# to the session context. Never fails the session: if the tree can't be
# found or fetched, it says so in one line and exits 0.
# `okt consumer render` fills in the org's values from okt.org.json. The installed copy
# the router runs keeps the placeholders: the router passes every value below (OKT_ORG,
# OKT_MANIFEST_DIR, OKT_REPO).
set -u
DEFAULT_ORG='{{org}}'
DEFAULT_MANIFEST_DIR='{{manifest_dir}}'
# The router passes the org's content repo (OKT_REPO), so the installed copy never prints a placeholder.
DEFAULT_REPO='{{repo}}'
REPO="${OKT_REPO:-$DEFAULT_REPO}"
REPO_NAME="${REPO#*/}"
REPO_LC="$(printf '%s' "$REPO" | /usr/bin/tr '[:upper:]' '[:lower:]')"
export GIT_TERMINAL_PROMPT=0  # never wait on a credential prompt
# The router passes the git install recorded (OKT_GIT), by its absolute path; the kit's copies use PATH's.
GIT="${OKT_GIT:-git}"
TREE_URL="${OKT_URL:-https://github.com/$REPO}"
cd "${CLAUDE_PROJECT_DIR:-$("$GIT" rev-parse --show-toplevel 2>/dev/null || pwd)}" || exit 0

# Installed at user level, this hook runs in every repo on the machine. Stay silent
# outside the org: speak only when the origin is under the org, or the repo carries
# the org's manifest folder (an org repo that has no remote yet). `make install-local`
# sets both from okt.org.json; the defaults are for this kit's rendered copies in the org's repos.
ORG="${OKT_ORG:-$DEFAULT_ORG}"
MANIFEST_DIR="${OKT_MANIFEST_DIR:-$DEFAULT_MANIFEST_DIR}"
# The tree's clone, under the org the router passes (OKT_ORG) or the rendered default.
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/okt/$ORG/tree"
origin="$("$GIT" remote get-url origin 2>/dev/null | /usr/bin/tr '[:upper:]' '[:lower:]' || true)"  # owners ignore case
case "$origin" in
  *[:/]"$ORG"/*) ;;
  *) [ -d "$MANIFEST_DIR" ] || exit 0 ;;
esac

# timeout, by its absolute path where the system has one (older macOS has none: then no limit, and the router's own
# timeout still holds).
with_timeout() {
  local secs=$1 t; shift
  for t in /usr/bin/timeout /bin/timeout /opt/homebrew/bin/gtimeout /usr/local/bin/gtimeout; do
    if [ -x "$t" ]; then "$t" "$secs" "$@"; return; fi
  done
  "$@"
}

is_tree() {  # a checkout whose origin is the org's knowledge tree (owner and name, whole), engine committed or engine/
  { [ -x "$1/tools/okt" ] || [ -x "$1/engine/tools/okt" ]; } || return 1
  local url
  url="$("$GIT" -C "$1" remote get-url origin 2>/dev/null | /usr/bin/tr '[:upper:]' '[:lower:]')" || return 1
  url="${url%/}"; url="${url%.git}"
  case "$url" in
    *[:/]"$REPO_LC") return 0 ;;
    *) return 1 ;;
  esac
}

# Where is the tree? An explicit OKT_HOME, a sibling checkout, or a cached clone.
home="${OKT_HOME:-}"
if [ -z "$home" ] && is_tree "../$REPO_NAME"; then
  home="$(cd "../$REPO_NAME" && pwd)"
fi
if [ -z "$home" ]; then
  home="$CACHE"
  stamp="$home/.git/okt-fetched"
  if [ ! -x "$home/tools/okt" ] && [ ! -x "$home/engine/tools/okt" ]; then
    # Clone beside the cache and move it into place, so concurrent sessions can't clobber each other.
    mkdir -p "$(dirname "$home")"
    tmp="$(mktemp -d "$(dirname "$home")/.clone.XXXXXX")" || exit 0
    if with_timeout 60 "$GIT" clone --quiet --depth 1 --recurse-submodules --shallow-submodules "$TREE_URL" "$tmp/t" \
        >/dev/null 2>&1; then
      [ -e "$home" ] || mv "$tmp/t" "$home" 2>/dev/null || true
    fi
    rm -rf "$tmp"
    touch "$stamp" 2>/dev/null
  elif [ ! -e "$stamp" ] || [ -n "$(find "$stamp" -mmin +60 2>/dev/null)" ]; then
    touch "$stamp" 2>/dev/null  # stamp the attempt, so an offline machine retries hourly, not every session
    with_timeout 20 "$GIT" -C "$home" pull --quiet --ff-only --recurse-submodules >/dev/null 2>&1 || true
  fi
fi
# The engine that runs: the router passes the org's installed copy (OKT_ENGINE, read-only) and the checkout it
# reads (OKT_HOME); otherwise the checkout's own: its submodule engine/, or its tools/.
engine="${OKT_ENGINE:-$home}"
if [ -z "${OKT_ENGINE:-}" ] && [ -f "$home/engine/tools/okt" ]; then
  engine="$home/engine"
fi
if [ ! -f "$engine/tools/okt" ]; then
  echo "Org context unavailable: could not reach $TREE_URL. Set OKT_HOME to a local checkout of $REPO."
  exit 0
fi

# Let later shell commands in this session find the tool. OKT_ROOT stays out of the session's environment, so
# tools/okt in a worktree or copy of a content repo reads its own tree; the CLI line below carries it instead.
if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  echo "export OKT_HOME=\"$home\"" >> "$CLAUDE_ENV_FILE"
fi

# No task yet, so this prints the session-start index: who this repo is, the always-on rules as one line
# each, and how to ask. Everything else is fetched when a task or a file edit calls for it.
# The router passes its own interpreter (OKT_PYTHON), run isolated so PATH and the user's site-packages can't
# change what runs.
export OKT_ROOT="$home"
with_timeout 20 "${OKT_PYTHON:-python3}" -I "$engine/tools/okt" context --repo auto --budget "${OKT_BUDGET:-1500}" 2>/dev/null \
  || echo "Org context unavailable: okt failed in $home."
if [ -n "${OKT_ENGINE:-}" ]; then
  # Installed read-only (0444), so it runs through the recorded interpreter, isolated, as above.
  echo "CLI: \`OKT_ROOT=\"$home\" \"${OKT_PYTHON:-python3}\" -I \"$engine/tools/okt\"\`"
else
  echo "CLI: \`$engine/tools/okt\`"
fi
exit 0
