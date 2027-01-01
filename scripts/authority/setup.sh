#!/bin/sh
# Install The Collective's authorization daemon (docs/security/AUTHORITY.md).
# Run as root by the owner, on the owner's machine, after reading it. It is
# idempotent: running it again updates the installed daemon and keeps state.
#
#   sudo sh scripts/authority/setup.sh --operator USER            # level 1
#   sudo sh scripts/authority/setup.sh --operator USER --level2   # also a separate agent user
#   sudo sh scripts/authority/setup.sh --uninstall [--purge]
#
# Then enroll the one-time-code seed, from a terminal no agent can read (a
# fresh login or the console, with OMP, the web UI and agents stopped):
#   sudo -u collective-auth python3 -I /usr/local/lib/collective-authority/authority.py enroll
#
# What it creates:
#   user/group collective-auth (system, no login, no home)
#   /usr/local/lib/collective-authority/authority.py   root:root 0755 (agents cannot alter it)
#   /var/lib/collective-auth                           collective-auth 0700 (state, seed, audit log)
#   /run/collective-auth                               collective-auth 0755 (the socket)
#   /etc/collective/authority.json                     root:root 0644 (its presence turns enforcement on)
#   /etc/init.d/collective-authority                   when OpenRC is present
# --level2 also: user collective-agent, group collective-work, and the uids in the config.
set -eu

AUTH_USER=collective-auth
AGENT_USER=collective-agent
WORK_GROUP=collective-work
LIB=/usr/local/lib/collective-authority
STATE=/var/lib/collective-auth
RUN=/run/collective-auth
CONF_DIR=/etc/collective
CONF=$CONF_DIR/authority.json
HERE=$(cd "$(dirname "$0")/../.." && pwd)

operator=""
level2=0
uninstall=0
purge=0
while [ $# -gt 0 ]; do
	case "$1" in
		--operator) operator=$2; shift 2 ;;
		--level2) level2=1; shift ;;
		--uninstall) uninstall=1; shift ;;
		--purge) purge=1; shift ;;
		-h|--help) sed -n '2,25p' "$0"; exit 0 ;;
		*) echo "unknown option: $1" >&2; exit 2 ;;
	esac
done

if [ "$(id -u)" -ne 0 ]; then
	echo "setup.sh: run as root (sudo). Nothing was changed." >&2
	exit 1
fi

have() { command -v "$1" >/dev/null 2>&1; }

if [ "$uninstall" -eq 1 ]; then
	if have rc-service && [ -x /etc/init.d/collective-authority ]; then
		rc-service collective-authority stop || true
		rc-update del collective-authority default 2>/dev/null || true
		rm -f /etc/init.d/collective-authority
	fi
	# Removing the configuration returns every client to level 0 (not enforced).
	rm -f "$CONF"
	rmdir "$CONF_DIR" 2>/dev/null || true
	rm -rf "$LIB" "$RUN"
	if [ "$purge" -eq 1 ]; then
		rm -rf "$STATE"
		userdel "$AUTH_USER" 2>/dev/null || true
	else
		echo "kept $STATE (audit log, seed); --purge removes it and the user"
	fi
	echo "authorization is no longer enforced (level 0)"
	exit 0
fi

if [ -z "$operator" ]; then
	echo "setup.sh: --operator USER names the person who decides (their uid goes in the config at level 2)" >&2
	exit 2
fi
operator_uid=$(id -u "$operator")

if ! id "$AUTH_USER" >/dev/null 2>&1; then
	useradd --system --user-group --no-create-home --home-dir "$STATE" --shell /usr/sbin/nologin "$AUTH_USER"
fi
install -d -o root -g root -m 0755 "$LIB"
install -o root -g root -m 0755 "$HERE/authority/authority.py" "$LIB/authority.py"
install -d -o "$AUTH_USER" -g "$AUTH_USER" -m 0700 "$STATE"
install -d -o "$AUTH_USER" -g "$AUTH_USER" -m 0755 "$RUN"
install -d -o root -g root -m 0755 "$CONF_DIR"

humans="[]"
agents="[]"
if [ "$level2" -eq 1 ]; then
	getent group "$WORK_GROUP" >/dev/null || groupadd --system "$WORK_GROUP"
	if ! id "$AGENT_USER" >/dev/null 2>&1; then
		useradd --system --create-home --shell /bin/sh --gid "$WORK_GROUP" "$AGENT_USER"
	fi
	usermod -a -G "$WORK_GROUP" "$operator"
	humans="[$operator_uid]"
	agents="[$(id -u "$AGENT_USER")]"
fi
tmp=$(mktemp "$CONF_DIR/.authority.XXXXXX")
cat >"$tmp" <<JSON
{"socket": "$RUN/authority.sock", "daemonUser": "$AUTH_USER", "stateDir": "$STATE",
 "humanUids": $humans, "agentUids": $agents}
JSON
chown root:root "$tmp"
chmod 0644 "$tmp"
python3 -I "$LIB/authority.py" --help >/dev/null   # the installed copy runs
mv -f "$tmp" "$CONF"

if have rc-update; then
	install -o root -g root -m 0755 "$HERE/contrib/openrc/collective-authority" /etc/init.d/collective-authority
	rc-update add collective-authority default
	rc-service collective-authority restart
	echo "service collective-authority started (OpenRC)"
else
	echo "no OpenRC here: start the daemon with your init system, or in the foreground:"
	echo "  sudo -u $AUTH_USER python3 -I $LIB/authority.py serve"
fi
[ -f "$STATE/totp.seed" ] || {
	echo "next: enroll the one-time-code seed (from a terminal no agent can read):"
	echo "  sudo -u $AUTH_USER python3 -I $LIB/authority.py enroll"
}
echo "authorization enforced (level $([ "$level2" -eq 1 ] && echo 2 || echo 1)); docs/security/AUTHORITY.md"
