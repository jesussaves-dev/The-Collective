#!/bin/sh
# Install The Collective (brain + unimatrix) and, when omp is present, the
# OMP extension and second-brain skill from this checkout.
#
#   ./install.sh [--all|--standalone|--omp] [--bin-dir DIR] [--replace]
#   ./install.sh --check [--all|--standalone|--omp] [--bin-dir DIR]
#   ./install.sh --uninstall [--all|--standalone|--omp] [--bin-dir DIR]
#   ./install.sh --dry-run ...
#   ./install.sh --version
#
# One checkout is one install: brain, unimatrix and the OMP extension of
# this checkout share this checkout's vault/ and index/. The installer only
# creates links in the bin dir and OMP registration; it never creates,
# moves or deletes vault/ or index/, never edits a shell profile, and
# refuses to run as root. It makes no network calls and needs no sudo.
#
# Idempotent: re-running changes nothing. An existing brain/unimatrix in
# the bin dir that is not our link, or an OMP registration of another
# Collective checkout, is a conflict: the installer names it, changes
# nothing, and exits nonzero. --replace overrides a conflict and prints
# how to undo it (previous link target, backup path, or old checkout).
#
# Bin links are installed before OMP registration, and every destination
# is checked for writability before the first change. A failing or
# unparsable `omp config get` / `omp plugin list` query aborts before
# anything is changed: such a failure never looks like an empty
# registration. If a later step fails, the steps already completed are
# listed; re-running is safe (idempotent) and --uninstall removes this
# checkout's links.
set -u

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
if [ -z "$ROOT" ] || [ ! -f "$ROOT/bin/brain" ]; then
  printf 'install.sh: cannot find this checkout (bin/brain missing under %s)\n' "$ROOT" >&2
  exit 1
fi

# The version lives in brain/brain.py; read it from there, never duplicate it.
VERSION=$(sed -n 's/^VERSION = "\([^"]*\)".*/\1/p' "$ROOT/brain/brain.py" | head -n 1)
if [ -z "$VERSION" ]; then
  printf 'install.sh: cannot read VERSION from brain/brain.py under %s\n' "$ROOT" >&2
  exit 1
fi
PKG_VERSION=

MODE=all
ACTION=install
DRY=0
REPLACE=0
BIN_DIR_RAW=
CHECK_FAIL=0
CONFLICTS=
DONE_STEPS=
UNINSTALL_LEFT=
NO_OMP_UNCHECKED=0
AGENT_EXISTED=0
PY=
PKG_NAME=the-collective
AGENT_DIR=
BIN_DIR=
EFF_ROOT=
EFF_VAULT=
EFF_DB=
EFF_SWARM=
OMP_EXT_OURS=0
OMP_PLUGIN_OURS=0
OMP_CONF_OURS=0
OMP_OTHERS=
OMP_EXT_FILE=
SKILL_OURS=0
SKILL_OTHER=
SKILL_CONF_OURS=0

TMPD=$(mktemp -d) || exit 1
trap 'rm -rf "$TMPD"' 0
trap 'exit 130' 1 2 15

TAB=$(printf '\t')

usage() {
  cat <<'EOF'
Usage: install.sh [--all|--standalone|--omp] [--bin-dir DIR] [--replace]
       install.sh --check    [--all|--standalone|--omp] [--bin-dir DIR]
       install.sh --uninstall [--all|--standalone|--omp] [--bin-dir DIR]
       install.sh --dry-run  (print actions, write nothing)
       install.sh --version  (print this checkout's version)

  --all         standalone links plus OMP registration when omp is found (default)
  --standalone  only brain/unimatrix links
  --omp         only the OMP extension and second-brain skill registration
  --bin-dir DIR where brain/unimatrix links go (default ~/.local/bin)
  --replace     replace a conflicting link or other-checkout registration
  --check       verify links and registration; nonzero on mismatch
  --uninstall   remove only this installer's links and registration
  --version     print this checkout's version and exit
  -h, --help    this text

No network, no sudo, no shell profile edits. vault/ and index/ are never
created, moved or deleted by this script.
EOF
}

info() { printf '%s\n' "$*"; }
warn() { printf 'warn  %s\n' "$*" >&2; }
note_done() {
  DONE_STEPS="$DONE_STEPS- $1
"
}
# On failure after changes were made, name exactly what was done and say
# that re-running (or --uninstall) is safe.
die() {
  printf 'install.sh: %s\n' "$*" >&2
  if [ -n "$DONE_STEPS" ]; then
    printf 'install.sh: steps already completed:\n%s' "$DONE_STEPS" >&2
    printf '%s\n' "install.sh: re-running install.sh is safe (idempotent), or run --uninstall to remove this checkout's links." >&2
  fi
  exit 1
}
bad() { printf 'FAIL  %s\n' "$*"; CHECK_FAIL=1; }
add_conflict() { CONFLICTS="$CONFLICTS$1
"; }
add_left() {
  UNINSTALL_LEFT="$UNINSTALL_LEFT- $1
"
}

while [ $# -gt 0 ]; do
  case $1 in
    --all) MODE=all ;;
    --standalone) MODE=standalone ;;
    --omp) MODE=omp ;;
    --check)
      [ "$ACTION" = install ] || { printf 'install.sh: --check and --uninstall cannot be combined\n' >&2; exit 2; }
      ACTION=check ;;
    --uninstall)
      [ "$ACTION" = install ] || { printf 'install.sh: --check and --uninstall cannot be combined\n' >&2; exit 2; }
      ACTION=uninstall ;;
    --dry-run) DRY=1 ;;
    --replace) REPLACE=1 ;;
    --bin-dir)
      [ $# -ge 2 ] || { printf 'install.sh: --bin-dir needs a directory\n' >&2; exit 2; }
      [ -n "$2" ] || { printf 'install.sh: --bin-dir needs a directory\n' >&2; exit 2; }
      BIN_DIR_RAW=$2; shift ;;
    --bin-dir=*)
      BIN_DIR_RAW=${1#--bin-dir=}
      [ -n "$BIN_DIR_RAW" ] || { printf 'install.sh: --bin-dir needs a directory\n' >&2; exit 2; } ;;
    --version) printf 'install.sh %s\n' "$VERSION"; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    --) shift; break ;;
    *) printf 'install.sh: unknown option %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done
[ $# -eq 0 ] || { printf 'install.sh: unexpected arguments: %s\n' "$*" >&2; exit 2; }
if [ "$REPLACE" = 1 ] && [ "$ACTION" != install ]; then
  printf 'install.sh: --replace only applies to installing\n' >&2; exit 2
fi
case $MODE in all|standalone|omp) ;; *) die "internal: bad mode";; esac

WANT_STANDALONE=0
WANT_OMP=0
case $MODE in
  all) WANT_STANDALONE=1; WANT_OMP=1 ;;
  standalone) WANT_STANDALONE=1 ;;
  omp) WANT_OMP=1 ;;
esac

# --- small helpers -------------------------------------------------------

canon() {
  # Physical path (symlinks resolved) for existing or not-yet-existing paths.
  if [ -n "$PY" ] && [ -x "$PY" ]; then
    "$PY" -B -c 'import os, sys; sys.stdout.write(os.path.realpath(sys.argv[1]))' "$1" 2>/dev/null && return 0
  fi
  readlink -f -- "$1" 2>/dev/null && return 0
  printf '%s' "$1"
}

# Resolve the interpreter bin/brain will really use: $BORG_PYTHON when set
# (it must be absolute, exactly as bin/brain requires), otherwise the
# first python3 in the system directories. PATH python3 is NOT consulted:
# it may be older or lack FTS5 while the system one is fine (or vice
# versa). Sets $PY; returns nonzero when no usable candidate exists.
resolve_py() {
  PY=
  if [ -n "${BORG_PYTHON:-}" ]; then
    case $BORG_PYTHON in
      /*) [ -x "$BORG_PYTHON" ] || return 1; PY=$BORG_PYTHON ;;
      *) return 1 ;;
    esac
    return 0
  fi
  for _c in /usr/bin/python3 /usr/local/bin/python3 /bin/python3 /opt/homebrew/bin/python3; do
    if [ -x "$_c" ]; then PY=$_c; return 0; fi
  done
  return 1
}

# bin/unimatrix starts through its env-python3 shebang, so it runs the
# python3 on PATH, which need not be $PY.
warn_path_python() {
  python3 -B -c 'import sqlite3, sys; c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE t USING fts5(x)"); sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1 ||
    warn "the python3 on your PATH is missing, older than 3.10 or lacks sqlite3 FTS5; unimatrix uses it and will not work (brain uses $PY)"
}

py_ok() {
  [ -n "$PY" ] && [ -x "$PY" ]
}

# shellcheck disable=SC2088
expand_home() {
  case $1 in
    '~') printf '%s' "${HOME:-}" ;;
    '~/'*) printf '%s/%s' "${HOME:-}" "${1#??}" ;;
    *) printf '%s' "$1" ;;
  esac
}

abs_path() {
  _p=$(expand_home "$1")
  case $_p in
    /*) printf '%s' "$_p" ;;
    *) printf '%s/%s' "$PWD" "$_p" ;;
  esac
}

resolve_bin_dir() {
  if [ -n "$BIN_DIR_RAW" ]; then
    BIN_DIR=$(abs_path "$BIN_DIR_RAW")
  else
    [ -n "${HOME:-}" ] || die "HOME is not set; pass --bin-dir DIR"
    BIN_DIR="$HOME/.local/bin"
  fi
  while [ "$BIN_DIR" != / ]; do
    case $BIN_DIR in */) BIN_DIR=${BIN_DIR%/} ;; *) break ;; esac
  done
  if [ "$(canon "$BIN_DIR")" = "$(canon "$ROOT/bin")" ]; then
    printf 'install.sh: bin dir %s resolves to this checkout'\''s own bin/ directory (%s); refusing (links there would replace the real brain/unimatrix)\n' "$BIN_DIR" "$ROOT/bin" >&2
    exit 2
  fi
}

# Run a mutating command, or only print it in dry-run mode. On success the
# step is recorded for the failure report in die().
run_action() {
  _desc=$1; shift
  if [ "$DRY" = 1 ]; then
    printf 'dry-run: %s\n' "$_desc"
    return 0
  fi
  "$@"
  _rc=$?
  [ "$_rc" -eq 0 ] && note_done "$_desc"
  return "$_rc"
}

refuse_root() {
  if [ "$(id -u 2>/dev/null || printf '?')" = 0 ]; then
    die "refusing to run as root; run as your normal user"
  fi
}

preflight() {
  # Required pieces, checked before anything is written. The interpreter
  # tested (and used for every python call below) is the one bin/brain
  # will use, resolved exactly as bin/brain resolves it.
  resolve_py ||
    die "no usable python3 for bin/brain (set BORG_PYTHON to an absolute path to a Python 3.10+ interpreter with sqlite3 FTS5, or install one in /usr/bin, /usr/local/bin, /bin or /opt/homebrew/bin)"
  "$PY" -B -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' ||
    die "python3 at $PY (the interpreter bin/brain will use) is older than 3.10; set BORG_PYTHON to an absolute path to a newer python3"
  "$PY" -B -c 'import sqlite3; c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE t USING fts5(x)")' 2>/dev/null ||
    die "python3 at $PY (the interpreter bin/brain will use) lacks sqlite3 FTS5 (needed by the brain index); set BORG_PYTHON to an absolute path to a python3 with FTS5"
  [ "$WANT_STANDALONE" = 0 ] || warn_path_python
  command -v git >/dev/null 2>&1 || die "git not found"
  [ -f "$ROOT/bin/unimatrix" ] || die "missing bin/unimatrix in $ROOT"
  [ -f "$ROOT/brain/brain.py" ] || die "missing brain/brain.py in $ROOT"
  if [ "$WANT_OMP" = 1 ]; then
    [ -f "$ROOT/omp-extension/second-brain.ts" ] || die "missing omp-extension/second-brain.ts in $ROOT"
    [ -f "$ROOT/skills/second-brain/SKILL.md" ] || die "missing skills/second-brain/SKILL.md in $ROOT"
  fi
  # Optional drone sandbox backends: report, never fail.
  if command -v bwrap >/dev/null 2>&1; then
    info "ok    bwrap (drone sandbox)"
  elif command -v unshare >/dev/null 2>&1 && unshare --user --map-root-user --mount true >/dev/null 2>&1; then
    info "ok    unshare with unprivileged user namespaces (drone sandbox)"
  else
    warn "no drone sandbox backend found (install bubblewrap, or enable unprivileged user namespaces); unimatrix drones get no shell until then"
  fi
}

read_pkg_version() {
  PKG_VERSION=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$ROOT/omp-extension/package.json" | head -n 1)
}

read_pkg_name() {
  if [ -f "$ROOT/omp-extension/package.json" ]; then
    _n=$(sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$ROOT/omp-extension/package.json" | head -n 1)
    case $_n in
      ''|*[!A-Za-z0-9@._/-]*) : ;;
      *) PKG_NAME=$_n ;;
    esac
  fi
}

omp_bin() {
  command -v omp 2>/dev/null || true
}

# Run omp from a neutral directory: a project .omp/config.yml in the
# caller's cwd shadows the global config on reads (config get returns
# the effective value) while config set writes the global file, which
# would silently drop global entries. All paths passed are absolute.
omp_run() {
  (CDPATH='' cd -- "$TMPD" && "$@")
}

resolve_agent_dir() {
  AGENT_DIR=
  _omp=$(omp_bin)
  if [ -n "$_omp" ]; then
    _out=$(omp_run "$_omp" config path 2>/dev/null | tail -n 1)
    [ -n "$_out" ] && AGENT_DIR=$_out
  fi
  if [ -z "$AGENT_DIR" ] && [ -n "${HOME:-}" ]; then
    AGENT_DIR="$HOME/.omp/agent"
  fi
}

# Print the Collective root if a resolved path is that checkout's
# omp-extension dir or second-brain.ts file; otherwise print nothing.
collective_root_for() {
  _r=$1
  if [ -f "$_r/second-brain.ts" ]; then
    _cand=$(dirname -- "$_r")
    if [ -f "$_cand/bin/brain" ] && [ -f "$_cand/skills/second-brain/SKILL.md" ]; then
      printf '%s' "$_cand"; return 0
    fi
  fi
  if [ -f "$_r" ] && [ "$(basename -- "$_r")" = second-brain.ts ]; then
    _cand=$(dirname -- "$(dirname -- "$_r")")
    if [ -f "$_cand/bin/brain" ] && [ -f "$_cand/skills/second-brain/SKILL.md" ]; then
      printf '%s' "$_cand"; return 0
    fi
  fi
  printf ''
}

# True if $1 is one of the other-checkout roots in $OMP_OTHERS
# (newline-separated).
is_other_root() {
  case "
$OMP_OTHERS" in
    *"
$1
"*) return 0 ;;
    *) return 1 ;;
  esac
}

add_other_root() {
  [ -n "$1" ] || return 0
  if is_other_root "$1"; then return 0; fi
  OMP_OTHERS="$OMP_OTHERS$1
"
}

# Registry (config/plugin) entries are only trusted when they start
# with / or ~/; relative entries are meant project-relative by omp
# and must never be resolved against our cwd, counted as ours, or
# deleted.
# shellcheck disable=SC2088
registry_entry_ok() {
  case $1 in
    /*|'~/'*) return 0 ;;
    *) return 1 ;;
  esac
}

# Query `omp config get $1 --json` into file $2, one value per line.
# A failing or unparsable query is fatal: it must never look like an
# unset key. A successfully reported empty value (unset key) is fine.
config_list_raw() {
  _key=$1; _out=$2
  _omp=$(omp_bin)
  [ -n "$_omp" ] || die "omp not found; cannot query $_key (omp config get $_key --json)"
  if ! omp_run "$_omp" config get "$_key" --json > "$TMPD/config-get.json" 2>/dev/null; then
    die "omp config get $_key --json failed; refusing to continue (OMP registration state is unknown)"
  fi
  "$PY" -B -c '
import json, sys
try:
    with open(sys.argv[1]) as fh:
        data = json.load(fh)
except Exception:
    sys.exit(1)
value = data.get("value", []) if isinstance(data, dict) else data
if value is None:
    value = []
if not isinstance(value, list):
    sys.exit(1)
for item in value:
    if not isinstance(item, str):
        sys.exit(1)
    print(item)
' "$TMPD/config-get.json" > "$_out" || \
    die "omp config get $_key --json returned unparsable output; refusing to continue (OMP registration state is unknown)"
}

# Query `omp plugin list --json` into file $1 as name<TAB>path lines.
# A failing or unparsable query is fatal, as in config_list_raw.
plugin_entries() {
  _out=$1
  _omp=$(omp_bin)
  [ -n "$_omp" ] || die "omp not found; cannot query omp plugin list --json"
  if ! omp_run "$_omp" plugin list --json > "$TMPD/plugins.json" 2>/dev/null; then
    die "omp plugin list --json failed; refusing to continue (OMP registration state is unknown)"
  fi
  "$PY" -B -c '
import json, sys
try:
    with open(sys.argv[1]) as fh:
        data = json.load(fh)
except Exception:
    sys.exit(1)
if not isinstance(data, dict):
    sys.exit(1)
for section in ("npm", "marketplace"):
    entries = data.get(section, [])
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        sys.exit(1)
    for entry in entries:
        if isinstance(entry, dict) and entry.get("path"):
            if not isinstance(entry["path"], str):
                sys.exit(1)
            print(str(entry.get("name", "")) + "\t" + entry["path"])
' "$TMPD/plugins.json" > "$_out" || \
    die "omp plugin list --json returned unparsable output; refusing to continue (OMP registration state is unknown)"
}

probe_omp() {
  OMP_EXT_OURS=0; OMP_PLUGIN_OURS=0; OMP_CONF_OURS=0; OMP_OTHERS=; OMP_EXT_FILE=
  SKILL_OURS=0; SKILL_OTHER=; SKILL_CONF_OURS=0
  resolve_agent_dir
  _omp=$(omp_bin)
  [ -n "$_omp" ] || return 0

  plugin_entries "$TMPD/plugin-entries"
  while IFS="$TAB" read -r _name _path || [ -n "$_name" ]; do
    [ -n "$_path" ] || continue
    registry_entry_ok "$_path" || continue
    _resolved=$(canon "$(abs_path "$_path")")
    _croot=$(collective_root_for "$_resolved")
    [ -n "$_croot" ] || continue
    if [ "$_croot" = "$ROOT" ]; then
      OMP_PLUGIN_OURS=1; OMP_EXT_OURS=1
      case $_resolved in
        */second-brain.ts) OMP_EXT_FILE=$_resolved ;;
        *) OMP_EXT_FILE="$_resolved/second-brain.ts" ;;
      esac
    else
      add_other_root "$_croot"
    fi
  done < "$TMPD/plugin-entries"

  config_list_raw extensions "$TMPD/ext-entries"
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    [ -n "$_raw" ] || continue
    registry_entry_ok "$_raw" || continue
    _resolved=$(canon "$(abs_path "$_raw")")
    _croot=$(collective_root_for "$_resolved")
    [ -n "$_croot" ] || continue
    if [ "$_croot" = "$ROOT" ]; then
      OMP_CONF_OURS=1; OMP_EXT_OURS=1
      case $_resolved in
        */second-brain.ts) OMP_EXT_FILE=$_resolved ;;
        *) OMP_EXT_FILE="$_resolved/second-brain.ts" ;;
      esac
    else
      add_other_root "$_croot"
    fi
  done < "$TMPD/ext-entries"

  if [ -n "$AGENT_DIR" ] && [ -d "$AGENT_DIR/extensions" ]; then
    for _entry in "$AGENT_DIR"/extensions/*; do
      [ -e "$_entry" ] || [ -L "$_entry" ] || continue
      _resolved=$(canon "$_entry")
      _croot=$(collective_root_for "$_resolved")
      [ -n "$_croot" ] || continue
      if [ "$_croot" = "$ROOT" ]; then
        OMP_EXT_OURS=1
        case $_resolved in
          */second-brain.ts) OMP_EXT_FILE=$_resolved ;;
          *) OMP_EXT_FILE="$_resolved/second-brain.ts" ;;
        esac
      else
        add_other_root "$_croot"
      fi
    done
  fi

  if [ -n "$AGENT_DIR" ]; then
    _skill="$AGENT_DIR/skills/second-brain"
    if [ -e "$_skill" ] || [ -L "$_skill" ]; then
      _resolved=$(canon "$_skill")
      if [ "$_resolved" = "$ROOT/skills/second-brain" ]; then
        SKILL_OURS=1
      else
        SKILL_OTHER=$_resolved
      fi
    fi
  fi
  config_list_raw skills.customDirectories "$TMPD/skill-entries"
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    [ -n "$_raw" ] || continue
    registry_entry_ok "$_raw" || continue
    _resolved=$(canon "$(abs_path "$_raw")")
    if [ "$_resolved" = "$ROOT/skills" ]; then
      SKILL_OURS=1; SKILL_CONF_OURS=1
    fi
  done < "$TMPD/skill-entries"
  return 0
}

collect_bin_conflicts() {
  for _name in brain unimatrix; do
    _dst="$BIN_DIR/$_name"
    if [ -L "$_dst" ]; then
      if [ "$(canon "$_dst")" != "$ROOT/bin/$_name" ]; then
        add_conflict "bin: $_dst is a link to $(readlink "$_dst" 2>/dev/null || printf '?'), not $ROOT/bin/$_name"
      fi
    elif [ -e "$_dst" ]; then
      add_conflict "bin: $_dst exists and is not our link"
    fi
  done
}

collect_omp_conflicts() {
  probe_omp
  printf '%s\n' "$OMP_OTHERS" > "$TMPD/others-list"
  while IFS= read -r _other || [ -n "$_other" ]; do
    [ -n "$_other" ] || continue
    add_conflict "omp: extension registered from another Collective checkout: $_other (this checkout: $ROOT)"
  done < "$TMPD/others-list"
  if [ -n "$SKILL_OTHER" ] && [ -n "$AGENT_DIR" ]; then
    add_conflict "omp: skill second-brain already present at $AGENT_DIR/skills/second-brain pointing to $SKILL_OTHER"
  fi
}

# A destination about to be created in must exist as a writable directory
# or be creatable under a writable ancestor directory.
check_dest_dir() {
  _path=$1
  if [ -e "$_path" ] || [ -L "$_path" ]; then
    [ -d "$_path" ] || die "destination $_path exists but is not a directory; refusing to change anything"
    if ! { [ -w "$_path" ] && [ -x "$_path" ]; }; then
      die "destination directory $_path is not writable; refusing to change anything"
    fi
  else
    _anc=$_path
    while [ ! -e "$_anc" ] && [ ! -L "$_anc" ]; do
      _parent=$(dirname -- "$_anc")
      [ "$_parent" = "$_anc" ] && break
      _anc=$_parent
    done
    [ -d "$_anc" ] || die "cannot create $_path: $_anc is not a directory; refusing to change anything"
    if ! { [ -w "$_anc" ] && [ -x "$_anc" ]; }; then
      die "cannot create $_path: directory $_anc is not writable; refusing to change anything"
    fi
  fi
}

check_destinations() {
  if [ "$WANT_STANDALONE" = 1 ]; then
    check_dest_dir "$BIN_DIR"
  fi
  if [ "$WANT_OMP" = 1 ]; then
    [ -n "$AGENT_DIR" ] || die "cannot find the omp agent directory (omp config path failed; HOME unset?)"
    check_dest_dir "$AGENT_DIR/skills"
  fi
}

# Replace a foreign file/link, printing how to undo. A symlink is removed
# (its old target is printed); a real file or directory is moved aside to
# <path>.collective-backup[.N], never deleted.
replace_foreign_path() {
  _path=$1
  if [ -L "$_path" ]; then
    _old=$(readlink "$_path" 2>/dev/null || printf '?')
    if [ "$DRY" = 1 ]; then
      info "replace: would remove link $_path -> $_old (undo: ln -s \"$_old\" \"$_path\" after removing this install's link there)"
    else
      info "replace: $_path -> $_old (undo: ln -s \"$_old\" \"$_path\" after removing this install's link there)"
    fi
    run_action "remove link $_path" rm -f -- "$_path" || die "cannot remove $_path"
  elif [ -e "$_path" ]; then
    _backup="$_path.collective-backup"
    _n=1
    while [ -e "$_backup" ] || [ -L "$_backup" ]; do
      _backup="$_path.collective-backup.$_n"
      _n=$((_n + 1))
    done
    if [ "$DRY" = 1 ]; then
      info "replace: would move $_path aside to $_backup (undo: mv \"$_backup\" \"$_path\")"
    else
      info "replace: moved $_path aside to $_backup (undo: mv \"$_backup\" \"$_path\")"
    fi
    run_action "move $_path to $_backup" mv -- "$_path" "$_backup" || die "cannot move $_path aside"
  fi
}

# Set config list $1 from entries (one per line) in file $2, via omp.
# Returns nonzero (with a warning) if omp refuses; callers decide whether
# that is fatal or a leftover to report.
config_set_from_file() {
  _key=$1; _file=$2
  _omp=$(omp_bin)
  if [ -z "$_omp" ]; then
    warn "omp not found; cannot set $_key"
    return 1
  fi
  _json=$("$PY" -B -c '
import json, sys
with open(sys.argv[1]) as fh:
    entries = [line.rstrip("\n") for line in fh if line.rstrip("\n") != ""]
sys.stdout.write(json.dumps(entries))
' "$_file") || { warn "cannot encode config value for $_key"; return 1; }
  if [ "$DRY" = 1 ]; then
    printf 'dry-run: omp config set %s %s\n' "$_key" "$_json"
    return 0
  fi
  if omp_run "$_omp" config set "$_key" "$_json" >/dev/null 2>&1; then
    note_done "omp config set $_key"
    return 0
  fi
  warn "omp config set $_key failed"
  return 1
}

# Remove other checkouts' OMP registrations (only with --replace), using
# the registration state queried in the preflight probe. Any failure is
# fatal and names the checkout still registered.
cleanup_other_omp() {
  [ -n "$OMP_OTHERS" ] || return 0
  _omp=$(omp_bin)
  [ -n "$_omp" ] || die "omp not found; cannot remove other checkout registration(s): $OMP_OTHERS"
  if [ "$OMP_PLUGIN_OURS" = 0 ]; then
    while IFS="$TAB" read -r _name _path || [ -n "$_name" ]; do
      [ -n "$_path" ] || continue
      registry_entry_ok "$_path" || continue
      _resolved=$(canon "$(abs_path "$_path")")
      _croot=$(collective_root_for "$_resolved")
      if is_other_root "$_croot"; then
        info "replace: omp plugin from $_croot (undo: omp plugin link \"$_croot/omp-extension\")"
        if [ "$DRY" = 1 ]; then
          printf 'dry-run: omp plugin uninstall %s\n' "$_name"
        elif omp_run "$_omp" plugin uninstall "$_name" >/dev/null 2>&1; then
          note_done "omp plugin uninstall $_name (other checkout $_croot)"
        else
          die "omp plugin uninstall $_name failed; other checkout $_croot is still registered"
        fi
      fi
    done < "$TMPD/plugin-entries"
  fi
  _kept=$TMPD/ext-keep; : > "$_kept"
  _changed=0
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    [ -n "$_raw" ] || continue
    if ! registry_entry_ok "$_raw"; then
      printf '%s\n' "$_raw" >> "$_kept"
      continue
    fi
    _resolved=$(canon "$(abs_path "$_raw")")
    _croot=$(collective_root_for "$_resolved")
    if is_other_root "$_croot"; then
      if [ "$DRY" = 1 ]; then
        info "replace: would remove extensions entry $_raw for $_croot (undo: add it back with omp config set extensions)"
      else
        info "replace: removed extensions entry $_raw for $_croot (undo: add it back with omp config set extensions)"
      fi
      _changed=1
    else
      printf '%s\n' "$_raw" >> "$_kept"
    fi
  done < "$TMPD/ext-entries"
  if [ "$_changed" = 1 ]; then
    config_set_from_file extensions "$_kept" ||
      die "omp config set extensions failed; other checkout registration(s) still present: $OMP_OTHERS"
    cp -- "$_kept" "$TMPD/ext-entries"
  fi
  if [ -n "$AGENT_DIR" ] && [ -d "$AGENT_DIR/extensions" ]; then
    for _entry in "$AGENT_DIR"/extensions/*; do
      [ -L "$_entry" ] || continue
      _croot=$(collective_root_for "$(canon "$_entry")")
      if is_other_root "$_croot"; then
        _old=$(readlink "$_entry" 2>/dev/null || printf '?')
        if [ "$DRY" = 1 ]; then
          info "replace: would remove $_entry pointing to $_croot (undo: ln -s \"$_old\" \"$_entry\")"
        else
          info "replace: removed $_entry pointing to $_croot (undo: ln -s \"$_old\" \"$_entry\")"
        fi
        run_action "remove link $_entry" rm -f -- "$_entry" || die "cannot remove $_entry"
      fi
    done
  fi
}

install_omp_extension() {
  _omp=$(omp_bin)
  if [ "$OMP_EXT_OURS" = 1 ]; then
    info "ok    omp extension already registered from $ROOT"
    return 0
  fi
  # First choice: omp plugin link (proven with omp 19.9.1: the loaded
  # module's real path is this checkout, so ../bin/brain resolves here).
  # In dry-run mode print only this (a successful real run's action);
  # the fallback below would not run.
  if [ "$DRY" = 1 ] && [ -f "$ROOT/omp-extension/package.json" ]; then
    info "dry-run: omp plugin link \"$ROOT/omp-extension\""
    return 0
  fi
  if [ -f "$ROOT/omp-extension/package.json" ]; then
    if omp_run "$_omp" plugin link "$ROOT/omp-extension" >/dev/null 2>&1; then
      note_done "omp plugin link $ROOT/omp-extension"
      probe_omp
      if [ "$OMP_PLUGIN_OURS" = 1 ]; then
        info "ok    omp plugin link $PKG_NAME -> $ROOT/omp-extension"
        return 0
      fi
      warn "omp plugin link reported success but registration was not found; falling back to the extensions setting"
    else
      warn "omp plugin link failed; falling back to the extensions setting"
    fi
  fi
  # Fallback: the extensions: setting, set through omp itself (never by
  # rewriting the user's YAML). Existing entries (queried in the
  # preflight probe) are preserved.
  cp -- "$TMPD/ext-entries" "$TMPD/ext-new"
  _target="$ROOT/omp-extension/second-brain.ts"
  _found=0
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    [ -n "$_raw" ] || continue
    registry_entry_ok "$_raw" || continue
    if [ "$(canon "$(abs_path "$_raw")")" = "$_target" ]; then _found=1; fi
  done < "$TMPD/ext-new"
  if [ "$_found" = 0 ]; then printf '%s\n' "$_target" >> "$TMPD/ext-new"; fi
  config_set_from_file extensions "$TMPD/ext-new" ||
    die "omp config set extensions failed; omp extension not registered (plugin link also failed)"
  if [ "$DRY" = 1 ]; then return 0; fi
  probe_omp
  [ "$OMP_CONF_OURS" = 1 ] || die "omp extension registration failed (plugin link and extensions setting both failed)"
  info "ok    omp extensions setting -> $ROOT/omp-extension/second-brain.ts"
}

install_omp_skill() {
  if [ "$SKILL_OURS" = 1 ]; then
    info "ok    second-brain skill already registered from $ROOT"
    return 0
  fi
  [ -n "$AGENT_DIR" ] || die "cannot find the omp agent directory (omp config path failed; HOME unset?)"
  _dst="$AGENT_DIR/skills/second-brain"
  if [ -e "$_dst" ] || [ -L "$_dst" ]; then
    [ "$REPLACE" = 1 ] || die "skill path $_dst already exists (conflict was reported)"
    if [ -d "$_dst" ] && [ ! -L "$_dst" ]; then
      # A real skill directory must move outside skills/: omp scans
      # skills/*/SKILL.md, so a backup inside skills/ would stay loaded.
      _backup="$AGENT_DIR/second-brain-skill.collective-backup"
      _n=1
      while [ -e "$_backup" ] || [ -L "$_backup" ]; do
        _backup="$AGENT_DIR/second-brain-skill.collective-backup.$_n"
        _n=$((_n + 1))
      done
      if [ "$DRY" = 1 ]; then
        info "replace: would move skill $_dst aside to $_backup (undo: mv \"$_backup\" \"$_dst\")"
      else
        info "replace: moved skill $_dst aside to $_backup (undo: mv \"$_backup\" \"$_dst\")"
      fi
      run_action "move skill $_dst to $_backup" mv -- "$_dst" "$_backup" || die "cannot move $_dst aside"
    else
      replace_foreign_path "$_dst"
    fi
  fi
  run_action "mkdir -p $AGENT_DIR/skills" mkdir -p -- "$AGENT_DIR/skills" || die "cannot create $AGENT_DIR/skills"
  run_action "link skill $_dst -> $ROOT/skills/second-brain" \
    ln -s -- "$ROOT/skills/second-brain" "$_dst" || die "cannot link skill at $_dst"
  [ "$DRY" = 1 ] || info "ok    second-brain skill -> $ROOT/skills/second-brain"
}

install_bins() {
  run_action "mkdir -p $BIN_DIR" mkdir -p -- "$BIN_DIR" || die "cannot create $BIN_DIR"
  for _name in brain unimatrix; do
    _src="$ROOT/bin/$_name"
    _dst="$BIN_DIR/$_name"
    if [ -L "$_dst" ] && [ "$(canon "$_dst")" = "$_src" ]; then
      info "ok    $_dst already linked"
      continue
    fi
    if [ -e "$_dst" ] || [ -L "$_dst" ]; then
      replace_foreign_path "$_dst"
    fi
    run_action "link $_dst -> $_src" ln -s -- "$_src" "$_dst" || die "cannot link $_dst"
    [ "$DRY" = 1 ] || info "ok    $_dst -> $_src"
  done
}

path_hint() {
  case ":$PATH:" in
    *":$BIN_DIR:"*) : ;;
    *)
      warn "bin dir is not on PATH; add this line to your shell profile (this installer does not edit it):"
      warn "  export PATH=\"$BIN_DIR:\$PATH\""
      ;;
  esac
}

do_install() {
  info "install.sh $VERSION"
  refuse_root
  resolve_bin_dir
  read_pkg_name
  preflight
  if [ "$WANT_STANDALONE" = 1 ]; then collect_bin_conflicts; fi
  if [ "$WANT_OMP" = 1 ]; then
    if [ -z "$(omp_bin)" ]; then
      if [ "$MODE" = omp ]; then
        die "omp not found; install omp or use --standalone"
      fi
      warn "omp not found; installing standalone only"
      WANT_OMP=0
    else
      collect_omp_conflicts
    fi
  fi
  if [ -n "$CONFLICTS" ]; then
    if [ "$REPLACE" = 0 ]; then
      printf 'install.sh: refusing to install; conflicts (nothing changed):\n' >&2
      printf '%s' "$CONFLICTS" >&2
      printf 'Re-run with --replace to override, or remove the conflicting item yourself.\n' >&2
      exit 2
    fi
    printf 'install.sh: --replace overrides these conflicts:\n' >&2
    printf '%s' "$CONFLICTS" >&2
  fi
  # Every destination must be writable before the first change.
  check_destinations
  # Bin links first, OMP registration after: the likely failure (an
  # unwritable bin dir) then happens before any registration is touched.
  if [ "$WANT_STANDALONE" = 1 ]; then
    install_bins
    path_hint
  fi
  if [ "$WANT_OMP" = 1 ]; then
    if [ "$REPLACE" = 1 ] && [ -n "$OMP_OTHERS" ]; then cleanup_other_omp; probe_omp; fi
    install_omp_extension
    install_omp_skill
  fi
  if [ "$DRY" = 1 ]; then
    info "dry-run: nothing was changed"
    return 0
  fi
  _check_args="--check --bin-dir \"$BIN_DIR\""
  _want_check_standalone=0
  if [ "$MODE" = standalone ]; then _want_check_standalone=1; fi
  if [ "$MODE" = all ] && [ "$WANT_OMP" = 0 ]; then _want_check_standalone=1; fi
  if [ "$_want_check_standalone" = 1 ]; then
    _check_args="--check --standalone --bin-dir \"$BIN_DIR\""
  elif [ "$MODE" = omp ]; then
    _check_args="--check --omp --bin-dir \"$BIN_DIR\""
  fi
  info "done. Verify with: sh \"$ROOT/install.sh\" $_check_args"
  return 0
}

# --- uninstall -----------------------------------------------------------

# Drop this checkout's entries from config list $1, using the entries
# queried in the preflight probe (file $4). Returns nonzero if omp
# refuses the config set, leaving the entry in place.
remove_config_entry_for() {
  _key=$1; _file=$2; _dir=$3; _cached=$4
  _kept=$TMPD/cfg-keep; : > "$_kept"
  _changed=0
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    [ -n "$_raw" ] || continue
    if registry_entry_ok "$_raw"; then
      _resolved=$(canon "$(abs_path "$_raw")")
      if [ "$_resolved" = "$_file" ] || { [ -n "$_dir" ] && [ "$_resolved" = "$_dir" ]; }; then
        _changed=1
        continue
      fi
    fi
    printf '%s\n' "$_raw" >> "$_kept"
  done < "$_cached"
  [ "$_changed" = 1 ] || return 0
  config_set_from_file "$_key" "$_kept" || return 1
  cp -- "$_kept" "$_cached"
  [ "$DRY" = 1 ] || info "ok    removed entry from omp $_key setting"
  return 0
}

do_uninstall() {
  refuse_root
  resolve_bin_dir
  read_pkg_name
  UNINSTALL_LEFT=
  NO_OMP_UNCHECKED=0
  AGENT_EXISTED=0
  _omp=
  if [ "$WANT_OMP" = 1 ]; then
    _omp=$(omp_bin)
    if [ -n "$_omp" ]; then
      # Query the full OMP registration state before changing anything:
      # a failing omp query aborts here (via die in probe_omp).
      py_ok ||
        die "no usable python3 (set BORG_PYTHON to an absolute path); cannot verify omp registration before uninstalling (nothing changed)"
      probe_omp
    else
      resolve_agent_dir
      NO_OMP_UNCHECKED=1
      if [ -n "$AGENT_DIR" ] && [ -d "$AGENT_DIR" ]; then AGENT_EXISTED=1; fi
      warn "omp not found; OMP registration was not checked (removing only filesystem links from this checkout)"
    fi
  fi
  if [ "$WANT_STANDALONE" = 1 ]; then
    for _name in brain unimatrix; do
      _dst="$BIN_DIR/$_name"
      if [ -L "$_dst" ] && [ "$(canon "$_dst")" = "$ROOT/bin/$_name" ]; then
        run_action "remove link $_dst" rm -f -- "$_dst" || die "cannot remove $_dst"
        [ "$DRY" = 1 ] || info "removed $_dst"
      elif [ -e "$_dst" ] || [ -L "$_dst" ]; then
        warn "leaving $_dst untouched (not this install's link)"
      fi
      if [ -e "$_dst.collective-backup" ] || [ -L "$_dst.collective-backup" ]; then
        info "note: backup $_dst.collective-backup from an earlier --replace was left in place"
      fi
    done
  fi
  if [ "$WANT_OMP" = 1 ] && [ -n "$_omp" ]; then
    if [ "$OMP_PLUGIN_OURS" = 1 ]; then
      if [ "$DRY" = 1 ]; then
        printf 'dry-run: omp plugin uninstall %s\n' "$PKG_NAME"
      elif omp_run "$_omp" plugin uninstall "$PKG_NAME" >/dev/null 2>&1; then
        note_done "omp plugin uninstall $PKG_NAME"
        info "ok    omp plugin $PKG_NAME unlinked"
      else
        warn "omp plugin uninstall $PKG_NAME failed"
        add_left "omp plugin $PKG_NAME still registered (omp plugin uninstall $PKG_NAME failed; retry with: omp plugin uninstall $PKG_NAME)"
      fi
    fi
    # Remove only this checkout's extensions:/skills entries, if the
    # fallbacks were used.
    if [ "$OMP_CONF_OURS" = 1 ]; then
      remove_config_entry_for extensions "$ROOT/omp-extension/second-brain.ts" "$ROOT/omp-extension" "$TMPD/ext-entries" ||
        add_left "extensions entry for $ROOT/omp-extension/second-brain.ts still present (omp config set extensions failed)"
    fi
    if [ "$SKILL_CONF_OURS" = 1 ]; then
      remove_config_entry_for skills.customDirectories "$ROOT/skills/second-brain/SKILL.md" "$ROOT/skills" "$TMPD/skill-entries" ||
        add_left "skills.customDirectories entry for $ROOT/skills still present (omp config set skills.customDirectories failed)"
    fi
  fi
  if [ "$WANT_OMP" = 1 ]; then
    # Filesystem links that are ours, removed also when omp is absent
    # (in which case OMP registration itself stays unchecked, above).
    if [ -z "$_omp" ] && [ -n "${HOME:-}" ]; then
      _plink="$HOME/.omp/plugins/node_modules/$PKG_NAME"
      if [ -L "$_plink" ] && [ "$(canon "$_plink")" = "$ROOT/omp-extension" ]; then
        run_action "remove link $_plink" rm -f -- "$_plink" ||
          add_left "plugin link $_plink still present (cannot remove)"
        [ "$DRY" = 1 ] || info "removed $_plink"
      fi
    fi
    if [ -n "$AGENT_DIR" ] && [ -d "$AGENT_DIR/extensions" ]; then
      for _entry in "$AGENT_DIR"/extensions/*; do
        [ -L "$_entry" ] || continue
        if [ "$(collective_root_for "$(canon "$_entry")")" = "$ROOT" ]; then
          run_action "remove link $_entry" rm -f -- "$_entry" ||
            add_left "extensions link $_entry still present (cannot remove)"
          [ "$DRY" = 1 ] || info "removed $_entry"
        fi
      done
    fi
    if [ -n "$AGENT_DIR" ]; then
      _skill="$AGENT_DIR/skills/second-brain"
      if [ -L "$_skill" ] && [ "$(canon "$_skill")" = "$ROOT/skills/second-brain" ]; then
        run_action "remove link $_skill" rm -f -- "$_skill" || die "cannot remove $_skill"
        [ "$DRY" = 1 ] || info "removed $_skill"
      elif [ -e "$_skill" ] || [ -L "$_skill" ]; then
        warn "leaving $_skill untouched (not this install's link)"
      fi
    fi
  fi
  _rc=0
  if [ -n "$UNINSTALL_LEFT" ]; then
    printf 'install.sh: uninstall incomplete; left in place:\n%s' "$UNINSTALL_LEFT" >&2
    _rc=1
  fi
  if [ "$NO_OMP_UNCHECKED" = 1 ]; then
    printf '%s\n' "install.sh: omp not found; OMP registration was not checked and may still point at $ROOT (check with omp plugin list / omp config get once omp is available)." >&2
    if [ "$MODE" = omp ]; then _rc=1; fi
    if [ "$MODE" = all ] && [ "$AGENT_EXISTED" = 1 ]; then _rc=1; fi
  fi
  if [ "$_rc" = 0 ]; then
    if [ "$DRY" = 1 ]; then
      info "dry-run: nothing was changed"
    else
      info "uninstalled from $ROOT. vault/ and index/ in this checkout were not touched."
    fi
  fi
  return "$_rc"
}

# --- check ---------------------------------------------------------------

compute_expected() {
  _root_raw=${UNIMATRIX_ROOT:-${COLLECTIVE_ROOT:-}}
  _vault_raw=${UNIMATRIX_VAULT:-${COLLECTIVE_VAULT:-}}
  _db_raw=${UNIMATRIX_DB:-${COLLECTIVE_DB:-}}
  if [ -n "$_root_raw" ]; then EFF_ROOT=$(canon "$(abs_path "$_root_raw")"); else EFF_ROOT=$ROOT; fi
  if [ -n "$_vault_raw" ]; then
    EFF_VAULT=$(canon "$(abs_path "$_vault_raw")")
  elif [ -n "$_root_raw" ]; then
    EFF_VAULT="$EFF_ROOT/vault"
  else
    EFF_VAULT="$ROOT/vault"
  fi
  if [ -n "$_db_raw" ]; then
    EFF_DB=$(canon "$(abs_path "$_db_raw")")
  elif [ -n "$_root_raw" ]; then
    EFF_DB="$EFF_ROOT/index/brain.db"
  elif [ -n "$_vault_raw" ]; then
    EFF_DB="$(dirname -- "$EFF_VAULT")/index/brain.db"
  else
    EFF_DB="$ROOT/index/brain.db"
  fi
  if [ -n "${BORG_SWARM_DIR:-}" ]; then
    EFF_SWARM=$(canon "$(abs_path "$BORG_SWARM_DIR")")
  else
    EFF_SWARM="$(dirname -- "$EFF_DB")/swarms"
  fi
}

extension_swarm() {
  # Mirrors omp-extension/second-brain.ts.
  _root_raw=${UNIMATRIX_ROOT:-${COLLECTIVE_ROOT:-}}
  _vault_raw=${UNIMATRIX_VAULT:-${COLLECTIVE_VAULT:-}}
  _db_raw=${UNIMATRIX_DB:-${COLLECTIVE_DB:-}}
  if [ -n "${BORG_SWARM_DIR:-}" ]; then
    canon "$(abs_path "$BORG_SWARM_DIR")"; return 0
  fi
  if [ -n "$_db_raw" ]; then
    printf '%s/swarms' "$(dirname -- "$(canon "$(abs_path "$_db_raw")")")"; return 0
  fi
  if [ -n "$_root_raw" ]; then
    _data=$(canon "$(abs_path "$_root_raw")")
  elif [ -n "$_vault_raw" ]; then
    _data=$(dirname -- "$(canon "$(abs_path "$_vault_raw")")")
  else
    _data=$ROOT
  fi
  printf '%s/index/swarms' "$_data"
}

# Prints root<TAB>vault<TAB>db from "$@" version --json; empty on failure.
version_triple() {
  _out=$("$@" 2>/dev/null) || return 1
  printf '%s' "$_out" | "$PY" -B -c '
import json, sys
try:
    data = json.load(sys.stdin)
    print(data["root"] + "\t" + data["vault"] + "\t" + data["db"])
except Exception:
    sys.exit(1)
' 2>/dev/null || return 1
}

check_triple() {
  _label=$1; _got=$2
  if [ -z "$_got" ]; then
    bad "$_label: could not get version --json (link broken or command failed)"
    return 0
  fi
  _groot=${_got%%"$TAB"*}
  _rest=${_got#*"$TAB"}
  _gvault=${_rest%%"$TAB"*}
  _gdb=${_rest#*"$TAB"}
  [ "$_groot" = "$EFF_ROOT" ] || bad "$_label root mismatch: got $_groot, expected $EFF_ROOT"
  [ "$_gvault" = "$EFF_VAULT" ] || bad "$_label vault mismatch: got $_gvault, expected $EFF_VAULT"
  [ "$_gdb" = "$EFF_DB" ] || bad "$_label db mismatch: got $_gdb, expected $EFF_DB"
  if [ "$_groot" = "$EFF_ROOT" ] && [ "$_gvault" = "$EFF_VAULT" ] && [ "$_gdb" = "$EFF_DB" ]; then
    printf 'ok    %s root=%s vault=%s db=%s\n' "$_label" "$_groot" "$_gvault" "$_gdb"
  fi
}

do_check() {
  info "install.sh $VERSION"
  read_pkg_version
  if [ -z "$PKG_VERSION" ]; then
    bad "omp-extension/package.json: could not read version (expected $VERSION)"
  elif [ "$PKG_VERSION" != "$VERSION" ]; then
    bad "omp-extension/package.json version $PKG_VERSION does not match brain/brain.py VERSION $VERSION"
  else
    printf 'ok    package.json version %s\n' "$PKG_VERSION"
  fi
  resolve_bin_dir
  read_pkg_name
  py_ok || bad "no usable python3 (set BORG_PYTHON to an absolute path to a Python 3.10+ with sqlite3 FTS5; needed to verify brain/unimatrix resolution with the interpreter bin/brain will use)"
  compute_expected
  # Relative (or literal ~) overrides resolve against each process's own
  # working directory in the different interfaces, so they cannot be
  # shown to agree; refuse them outright.
  for _var in UNIMATRIX_ROOT COLLECTIVE_ROOT UNIMATRIX_VAULT COLLECTIVE_VAULT UNIMATRIX_DB COLLECTIVE_DB BORG_SWARM_DIR; do
    _val=$(printenv "$_var" 2>/dev/null || true)
    if [ -n "$_val" ]; then
      case $_val in
        /*) warn "$_var is set ($_val); every interface must use the same override" ;;
        *) bad "$_var is set to the non-absolute value '$_val'; brain/unimatrix and the omp extension resolve relative and ~ paths differently, so they would use different directories; use an absolute path" ;;
      esac
    fi
  done
  _val=$(printenv BRAIN_BIN 2>/dev/null || true)
  if [ -n "$_val" ]; then
    warn "BRAIN_BIN is set ($_val); every interface must use the same override"
  fi
  # Whatever brain/unimatrix `command -v` finds by name must resolve
  # to this checkout; anything else on PATH shadows this install (the
  # bin dir not being on PATH is warned about separately below).
  for _name in brain unimatrix; do
    _found=$(command -v "$_name" 2>/dev/null || true)
    [ -n "$_found" ] || continue
    _resolved=$(canon "$_found")
    if [ "$_resolved" != "$(canon "$ROOT/bin/$_name")" ]; then
      bad "$_name on PATH ($_found) resolves to $_resolved, not this checkout's $ROOT/bin/$_name; it shadows this install"
    fi
  done
  if [ "$WANT_STANDALONE" = 1 ]; then
    for _name in brain unimatrix; do
      _dst="$BIN_DIR/$_name"
      if [ -L "$_dst" ] && [ "$(canon "$_dst")" = "$ROOT/bin/$_name" ]; then
        printf 'ok    %s link -> %s\n' "$_dst" "$ROOT/bin/$_name"
      elif [ -e "$_dst" ] || [ -L "$_dst" ]; then
        bad "$_dst mismatch: resolves to $(canon "$_dst"), expected $ROOT/bin/$_name"
      else
        bad "$_dst missing (run install.sh --bin-dir \"$BIN_DIR\")"
      fi
    done
    if py_ok; then
      warn_path_python
      # Run this checkout's own scripts directly with -B and the
      # interpreter bin/brain resolves (never via bin/brain, whose
      # interpreter ignores PYTHONDONTWRITEBYTECODE): --check writes
      # nothing, not even brain/__pycache__. Never execute whatever
      # $BIN_DIR/unimatrix points at (the link itself is checked above);
      # $ROOT/bin/unimatrix is likewise run with $PY explicitly rather
      # than through its env-python3 shebang.
      check_triple brain "$(version_triple "$PY" -B "$ROOT/brain/brain.py" version --json)"
      check_triple unimatrix "$(version_triple "$PY" -B "$ROOT/bin/unimatrix" brain version --json)"
      # brain and unimatrix both derive the swarm dir from the same db
      # and BORG_SWARM_DIR, so agreeing db + swarm (below) means agreement.
      printf 'ok    swarm dir (derived) %s\n' "$EFF_SWARM"
    fi
    case ":$PATH:" in
      *":$BIN_DIR:"*) : ;;
      *) warn "$BIN_DIR is not on PATH; brain/unimatrix will not be found by name (add export PATH=\"$BIN_DIR:\$PATH\" to your shell profile)" ;;
    esac
  fi
  if [ "$WANT_OMP" = 1 ]; then
    _omp=$(omp_bin)
    if [ -z "$_omp" ]; then
      bad "omp not found (cannot verify extension registration; use --standalone to check links only)"
    elif ! py_ok; then
      bad "no usable python3 (set BORG_PYTHON to an absolute path; cannot verify omp registration)"
    else
      probe_omp
      if [ -n "$OMP_OTHERS" ]; then
        bad "omp extension also registered from another Collective checkout: $OMP_OTHERS"
      fi
      if [ "$OMP_EXT_OURS" = 1 ] && [ -n "$OMP_EXT_FILE" ]; then
        _sibling="$(dirname -- "$(dirname -- "$OMP_EXT_FILE")")/bin/brain"
        if [ "$(canon "$_sibling")" = "$ROOT/bin/brain" ]; then
          printf 'ok    omp extension %s (sibling brain %s)\n' "$OMP_EXT_FILE" "$_sibling"
        else
          bad "omp extension sibling brain mismatch: $OMP_EXT_FILE expects $_sibling, expected $ROOT/bin/brain"
        fi
      else
        bad "omp extension not registered from $ROOT (tried plugin link, extensions setting, extensions directory)"
      fi
      if [ "$SKILL_OURS" = 1 ]; then
        printf 'ok    second-brain skill registered from %s\n' "$ROOT/skills/second-brain"
      else
        bad "second-brain skill not registered from $ROOT (expected a link at $AGENT_DIR/skills/second-brain or skills.customDirectories)"
      fi
      _ext_swarm=$(extension_swarm)
      if [ "$_ext_swarm" = "$EFF_SWARM" ]; then
        printf 'ok    extension swarm dir %s\n' "$_ext_swarm"
      else
        bad "extension swarm dir mismatch: extension derives $_ext_swarm, expected $EFF_SWARM"
      fi
    fi
  fi
  if [ "$CHECK_FAIL" = 0 ]; then
    case $MODE in
      standalone)
        info "check passed: brain and unimatrix links verified for this checkout (omp extension was not checked)" ;;
      omp)
        info "check passed: omp extension and second-brain skill verified for this checkout (brain/unimatrix links were not checked)" ;;
      *)
        info "check passed: brain, unimatrix and the omp extension resolve the same root, vault, db and swarm dir" ;;
    esac
    return 0
  fi
  printf 'check failed (see FAIL lines above)\n' >&2
  return 1
}

# Resolve $PY (the interpreter bin/brain will use) before any action;
# preflight re-resolves and tests it, --check/--uninstall gate on py_ok.
resolve_py || true

case $ACTION in
  install) do_install ;;
  uninstall) do_uninstall; exit $? ;;
  check) do_check; exit $? ;;
esac
