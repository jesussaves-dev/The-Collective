#!/bin/sh
# Host qualification for The Collective: runs on any Linux (Artix/OpenRC,
# runit, s6, dinit, systemd), macOS for the non-sandbox parts, and needs no
# init system, service manager, D-Bus or logind. POSIX sh only.
#
#   sh scripts/qualify_host.sh            # report; exit 1 if a required piece is missing
#   sh scripts/qualify_host.sh --tests    # also run the synthetic test suites
#
# Required: python3 >= 3.10 with sqlite3 FTS5, git, bash.
# For the drone shell: bubblewrap, or util-linux unshare with unprivileged
# user namespaces (Artix/Arch kernels allow them by default).
# Optional: node >= 22 (OMP extension tests), omp (OMP interface).
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
fail=0
ok() { printf 'ok    %s\n' "$1"; }
warn() { printf 'warn  %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; fail=1; }

if command -v python3 >/dev/null 2>&1; then
  if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    ok "python3 $(python3 -c 'import platform; print(platform.python_version())')"
  else
    bad "python3 is older than 3.10"
  fi
  if python3 -c 'import sqlite3; c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE t USING fts5(x)")' 2>/dev/null; then
    ok "sqlite3 with FTS5"
  else
    bad "python3's sqlite3 lacks FTS5 (needed by the brain index)"
  fi
else
  bad "python3 not found"
fi
for tool in git bash; do
  if command -v "$tool" >/dev/null 2>&1; then ok "$tool"; else bad "$tool not found"; fi
done

# Probe the host, not the caller's opt-out: an ambient BORG_SANDBOX=off would
# otherwise make the probe report "off -" and misreport a capable host.
probe=$(BORG_SANDBOX= sh "$here/bin/borg-sandbox" --probe 2>/dev/null)
case "$probe" in
  "sandbox bwrap") ok "drone sandbox: bubblewrap" ;;
  "sandbox unshare") ok "drone sandbox: unprivileged user namespaces (unshare)" ;;
  *) warn "no drone sandbox backend: install bubblewrap, or enable unprivileged user namespaces (sysctl kernel.unprivileged_userns_clone=1 on kernels that have it); until then unimatrix drones get no shell" ;;
esac

if command -v node >/dev/null 2>&1; then
  major=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
  if [ "$major" -ge 22 ] 2>/dev/null; then ok "node $(node --version)"; else warn "node $(node --version) is older than 22 (OMP extension tests need 22+)"; fi
else
  warn "node not found (only needed for the OMP extension)"
fi
if command -v omp >/dev/null 2>&1; then ok "omp $(omp --version 2>/dev/null | head -n 1)"; else warn "omp not found (only needed for the OMP interface)"; fi

pid1=$(cat /proc/1/comm 2>/dev/null || echo unknown)
ok "init system: $pid1 (none is required; nothing here talks to systemd, logind or D-Bus)"

if [ "${1:-}" = "--tests" ]; then
  (cd "$here" && python3 -m pytest -q tests) || bad "python test suite"
  if command -v node >/dev/null 2>&1; then
    (cd "$here" && node --test tests/*.mjs) || bad "node test suite"
  fi
fi

[ "$fail" -eq 0 ] && echo "host qualified" || echo "host NOT qualified"
exit "$fail"
