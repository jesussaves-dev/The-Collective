#!/bin/sh
# Install The Collective's authorization daemon (docs/security/AUTHORITY.md).
# It is idempotent: running it again updates the installed daemon and keeps
# state.
#
# Never run this file from your checkout as root: the checkout is writable
# by you, so an agent running as you could have changed it (or anything it
# would read). The documented install (docs/security/AUTHORITY.md, "Install")
# is a bootstrap you type yourself: as root, it clones your checkout into a
# root-only directory (git checks every object's hash against the reviewed
# commit id you took from the pull request page; your repository's own code,
# hooks and configuration never run as root), takes THIS file from that
# commit, and runs it with
#
#   --repo DIR --commit ID --operator USER [--level2] [--dry-run]
#       DIR: the root-owned clone the bootstrap made; ID: the full commit id.
#       Every file installed is read from that commit (git show ID:path),
#       never from a working tree, and staged in a root-only directory.
#   [--expect-sha256 HEX] [--expect-openrc-sha256 HEX]
#       optional: also compare the staged copies with these sha256.
#   --print-hashes --repo DIR --commit ID    sha256 of the files in that commit
#   --uninstall [--purge]                    (sudo; reads nothing from a checkout)
#
# Nothing installed runs as root: the one check of the installed daemon
# runs as collective-auth, `python3 -I`, from /.
#
# Then enroll the one-time-code seed, from a terminal no agent can reach (a
# separate login or virtual console, with OMP, the web UI and agents stopped):
#   sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py enroll
#
# What it creates:
#   user/group collective-auth (system, no login, no home)
#   /usr/local/lib/collective-authority/authority.py   root:root 0755 (agents cannot alter it)
#   /var/lib/collective-auth                           collective-auth 0700 (state, seed, audit log)
#   /run/collective-auth                               collective-auth 0755 (the socket, the limits snapshot)
#   /etc/tmpfiles.d/collective-authority.conf          remakes /run/collective-auth at boot (tmpfiles)
#   /etc/collective/authority.json                     root:root 0644 (its presence turns enforcement on)
#   /etc/collective/setup-created                      users/groups this script made (uninstall removes them)
#   /etc/init.d/collective-authority                   when OpenRC is present
#   /var/lib/collective-stops                          root:root 1777 (stop queue: each uid writes only its own file)
# --level2 also: user collective-agent (own home), group collective-work, and the uids in the config.
set -eu

AUTH_USER=collective-auth
AGENT_USER=collective-agent
WORK_GROUP=collective-work
LIB=/usr/local/lib/collective-authority
STATE=/var/lib/collective-auth
RUN=/run/collective-auth
CONF_DIR=/etc/collective
CONF=$CONF_DIR/authority.json
CREATED=$CONF_DIR/setup-created
TMPFILES=/etc/tmpfiles.d/collective-authority.conf
QUEUE=/var/lib/collective-stops
PY=/usr/bin/python3

operator=""
level2=0
uninstall=0
purge=0
dry=0
print_hashes=0
want_auth=""
want_rc=""
repo=""
commit=""
while [ $# -gt 0 ]; do
	case "$1" in
		--repo) repo=$2; shift 2 ;;
		--commit) commit=$2; shift 2 ;;
		--operator) operator=$2; shift 2 ;;
		--level2) level2=1; shift ;;
		--uninstall) uninstall=1; shift ;;
		--purge) purge=1; shift ;;
		--dry-run) dry=1; shift ;;
		--expect-sha256) want_auth=$2; shift 2 ;;
		--expect-openrc-sha256) want_rc=$2; shift 2 ;;
		--print-hashes) print_hashes=1; shift ;;
		-h|--help) sed -n '2,45p' "$0"; exit 0 ;;
		*) echo "unknown option: $1" >&2; exit 2 ;;
	esac
done

have() { command -v "$1" >/dev/null 2>&1; }
# Every change goes through run: --dry-run prints it instead.
run() {
	if [ "$dry" -eq 1 ]; then
		echo "would run: $*"
	else
		"$@"
	fi
}
sha() { sha256sum "$1" | cut -d' ' -f1; }
# git on the root-owned clone only, with no system or global configuration.
g() { GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$repo" "$@"; }

if [ "$(id -u)" -ne 0 ] && [ "$dry" -eq 0 ] && [ "$print_hashes" -eq 0 ]; then
	echo "setup.sh: run as root (sudo), or with --dry-run. Nothing was changed." >&2
	exit 1
fi

# The files come from one commit of a clone nobody but root can write.
check_source() {
	case "$commit" in
		*[!0-9a-f]*|"") echo "setup.sh: --commit ID (the reviewed commit's full id, 40 or 64 hex digits) is required; this script never installs from a checkout (docs/security/AUTHORITY.md)" >&2; exit 2 ;;
	esac
	if [ "${#commit}" -ne 40 ] && [ "${#commit}" -ne 64 ]; then
		echo "setup.sh: --commit must be the full commit id (40 or 64 hex digits), not a name or a prefix" >&2; exit 2
	fi
	if [ -z "$repo" ] || [ ! -d "$repo" ] || [ -L "$repo" ]; then
		echo "setup.sh: --repo DIR (the root-owned clone the documented bootstrap makes) is required" >&2; exit 2
	fi
	if [ "$(id -u)" -eq 0 ]; then
		for p in "$repo" "$repo/objects" "$repo/config"; do
			if [ -L "$p" ] || [ "$(stat -c %u "$p")" != 0 ] || [ -n "$(find "$p" -maxdepth 0 -perm /022)" ]; then
				echo "setup.sh: $p is not owned by root or is writable by others: use the documented bootstrap; nothing was changed" >&2
				exit 3
			fi
		done
	fi
	if ! g cat-file -e "$commit^{commit}" 2>/dev/null; then
		echo "setup.sh: commit $commit is not in $repo; nothing was changed" >&2; exit 3
	fi
}

if [ "$print_hashes" -eq 1 ]; then
	check_source
	echo "sha256 of the files in commit $commit:"
	echo "  authority/authority.py              $(g show "$commit:authority/authority.py" | sha256sum | cut -d' ' -f1)"
	echo "  contrib/openrc/collective-authority $(g show "$commit:contrib/openrc/collective-authority" | sha256sum | cut -d' ' -f1)"
	exit 0
fi

# Run a command as the daemon user, from /, never as root.
as_auth() {
	if have runuser; then
		run sh -c "cd / && exec runuser -u $AUTH_USER -- $*"
	else
		run sh -c "cd / && exec setpriv --reuid=$AUTH_USER --regid=$AUTH_USER --clear-groups -- $*"
	fi
}

if [ "$uninstall" -eq 1 ]; then
	if have rc-service && [ -x /etc/init.d/collective-authority ]; then
		run rc-service collective-authority stop || true
		run rc-update del collective-authority default 2>/dev/null || true
		run rm -f /etc/init.d/collective-authority
	fi
	# Removing the configuration returns every client to level 0 (not enforced).
	run rm -f "$CONF" "$TMPFILES"
	run rm -rf "$LIB" "$RUN" "$QUEUE"
	if [ "$purge" -eq 1 ]; then
		run rm -rf "$STATE"
	elif [ -d "$STATE" ]; then
		# Kept, but owned by root: no uid left behind may own it.
		run chown -R root:root "$STATE"
		run chmod 0700 "$STATE"
		echo "kept $STATE (audit log, seed; now root-owned); --purge removes it"
	fi
	if [ -f "$CREATED" ]; then
		while read -r what name extra; do
			case "$what" in
				user) run userdel "$name" 2>/dev/null || true ;;
				group) run groupdel "$name" 2>/dev/null || true ;;
				member) run gpasswd -d "$extra" "$name" >/dev/null 2>&1 || true ;;
			esac
		done <"$CREATED"
		run rm -f "$CREATED"
	fi
	run rmdir "$CONF_DIR" 2>/dev/null || true
	echo "authorization is no longer enforced (level 0)"
	exit 0
fi

if [ -z "$operator" ]; then
	echo "setup.sh: --operator USER names the person who decides (their uid goes in the config at level 2)" >&2
	exit 2
fi
for h in "$want_auth" "$want_rc"; do
	case "$h" in
		"") ;;
		*[!0-9a-f]*) echo "setup.sh: a sha256 is 64 lower-case hex digits" >&2; exit 2 ;;
		*) [ "${#h}" -eq 64 ] || { echo "setup.sh: a sha256 is 64 lower-case hex digits" >&2; exit 2; } ;;
	esac
done
check_source
operator_uid=$(id -u "$operator")
openrc=0
have rc-update && openrc=1

# 1. Read the files from the commit into a fresh staging directory only this
# user can open (a fixed place; no environment variable moves it).
stage=$(mktemp -d /var/tmp/collective-authority-stage.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT INT TERM
if [ ! -d "$stage" ] || [ -L "$stage" ] || [ "$(stat -c %u "$stage")" != "$(id -u)" ]; then
	echo "setup.sh: the staging directory $stage is not this user's own directory; nothing was installed" >&2
	exit 3
fi
chmod 0700 "$stage"
g show "$commit:authority/authority.py" >"$stage/authority.py"
g show "$commit:contrib/openrc/collective-authority" >"$stage/collective-authority"
chmod 0644 "$stage/authority.py" "$stage/collective-authority"
got=$(sha "$stage/authority.py")
if [ -n "$want_auth" ] && [ "$got" != "$want_auth" ]; then
	echo "setup.sh: authority.py does not match the sha256 you gave (got $got); nothing was installed" >&2
	exit 3
fi
got_rc=$(sha "$stage/collective-authority")
if [ -n "$want_rc" ] && [ "$got_rc" != "$want_rc" ]; then
	echo "setup.sh: the OpenRC script does not match the sha256 you gave (got $got_rc); nothing was installed" >&2
	exit 3
fi
echo "verified: the files come from commit $commit (authority.py sha256 $got, OpenRC script sha256 $got_rc)"

# 2. Users and directories.
record() { if [ "$dry" -eq 1 ]; then echo "would record: $*"; else echo "$*" >>"$CREATED"; fi; }
run install -d -o root -g root -m 0755 "$CONF_DIR"
if ! id "$AUTH_USER" >/dev/null 2>&1; then
	run useradd --system --user-group --no-create-home --home-dir "$STATE" --shell /usr/sbin/nologin "$AUTH_USER"
	record "user $AUTH_USER"
	record "group $AUTH_USER"
fi
run install -d -o root -g root -m 0755 "$LIB"
run install -o root -g root -m 0755 "$stage/authority.py" "$LIB/authority.py"
run install -d -o "$AUTH_USER" -g "$AUTH_USER" -m 0700 "$STATE"
run install -d -o "$AUTH_USER" -g "$AUTH_USER" -m 0755 "$RUN"
# The stop queue: a stop a person gives while the daemon cannot record it
# goes into that person's own file here; the daemon records it when it can.
# Sticky, so only a file's owner can change or remove it.
run install -d -o root -g root -m 1777 "$QUEUE"
# /run is a tmpfs: without OpenRC's start_pre, tmpfiles remakes the socket
# directory at boot (systemd-tmpfiles or opentmpfiles). Without either,
# remake it by hand before starting the daemon (docs/security/AUTHORITY.md).
run install -d -o root -g root -m 0755 /etc/tmpfiles.d
if [ "$dry" -eq 1 ]; then
	echo "would write $TMPFILES: d $RUN 0755 $AUTH_USER $AUTH_USER -"
else
	echo "d $RUN 0755 $AUTH_USER $AUTH_USER -" >"$TMPFILES"
	chmod 0644 "$TMPFILES"
fi

humans="[]"
agents="[]"
if [ "$level2" -eq 1 ]; then
	if ! getent group "$WORK_GROUP" >/dev/null; then
		run groupadd --system "$WORK_GROUP"
		record "group $WORK_GROUP"
	fi
	if ! id "$AGENT_USER" >/dev/null 2>&1; then
		run useradd --system --create-home --shell /bin/sh --gid "$WORK_GROUP" "$AGENT_USER"
		record "user $AGENT_USER"
	fi
	if ! id -nG "$operator" | tr ' ' '\n' | grep -qx "$WORK_GROUP"; then
		run usermod -a -G "$WORK_GROUP" "$operator"
		record "member $WORK_GROUP $operator"
	fi
	humans="[$operator_uid]"
	if [ "$dry" -eq 1 ] && ! id "$AGENT_USER" >/dev/null 2>&1; then
		agents="[AGENT_UID]"
	else
		agents="[$(id -u "$AGENT_USER")]"
	fi
fi

# 3. The installed copy runs (as collective-auth, isolated, from /), then the
# configuration turns enforcement on.
as_auth "$PY -I $LIB/authority.py --help >/dev/null"
conf_text="{\"socket\": \"$RUN/authority.sock\", \"daemonUser\": \"$AUTH_USER\", \"stateDir\": \"$STATE\", \"stopQueue\": \"$QUEUE\", \"humanUids\": $humans, \"agentUids\": $agents}"
if [ "$dry" -eq 1 ]; then
	echo "would write $CONF (root:root 0644): $conf_text"
else
	tmp=$(mktemp "$CONF_DIR/.authority.XXXXXX")
	echo "$conf_text" >"$tmp"
	chown root:root "$tmp"
	chmod 0644 "$tmp"
	mv -f "$tmp" "$CONF"
fi

if [ "$openrc" -eq 1 ]; then
	run install -o root -g root -m 0755 "$stage/collective-authority" /etc/init.d/collective-authority
	run rc-update add collective-authority default
	run rc-service collective-authority restart
	echo "service collective-authority started (OpenRC)"
else
	echo "no OpenRC here: start the daemon with your init system, or in the foreground:"
	echo "  sudo install -d -o $AUTH_USER -g $AUTH_USER -m 0755 $RUN   # after every boot, if tmpfiles does not run"
	echo "  cd / && sudo -u $AUTH_USER $PY -I $LIB/authority.py serve"
fi
[ -f "$STATE/totp.seed" ] || {
	echo "next: enroll the one-time-code seed (from a terminal no agent can reach):"
	echo "  sudo -u $AUTH_USER $PY -I $LIB/authority.py enroll"
}
[ "$dry" -eq 0 ] || echo "dry run: nothing was changed"
echo "authorization enforced (level $([ "$level2" -eq 1 ] && echo 2 || echo 1)); docs/security/AUTHORITY.md"
