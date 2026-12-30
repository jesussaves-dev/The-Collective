#!/bin/sh
# Seed an isolated dev vault: copy Markdown only from a source vault into
# <target>/vault, plus an empty <target>/index. Never writes to the source.
# Usage: seed_dev_vault.sh <target-root>
# Source is always $HOME/collective/vault (read-only; no override).
#
# Isolation contract (ALL checks run BEFORE any mkdir/write):
#   - source must be exactly $HOME/collective/vault (physically resolved);
#   - target must not be the production root, inside it, the source vault,
#     inside it, or an ancestor of the source vault;
#   - target must contain no symlink components (physical resolution +
#     explicit rejection), so copies cannot be redirected into production.
# Copy failures abort (set -e, for-loop, no pipeline subshell masking).
set -eu

target=${1:?usage: seed_dev_vault.sh <target-root>}
source="$HOME/collective/vault"
prod="$HOME/collective"

# Physical resolution without creating anything (GNU realpath -m).
canon() { realpath -m -- "$1"; }
src_abs=$(canon "$source")
prod_abs=$(canon "$prod")
prod_vault="$prod_abs/vault"

case "$src_abs" in
  "$prod_vault") : ;;
  *) echo "refusing: source is not the known production vault: $src_abs" >&2; exit 2 ;;
esac
if [ ! -d "$src_abs" ]; then
  echo "refusing: source vault does not exist: $src_abs" >&2; exit 2
fi

# Reject any symlink component in the target argument as given.
chk=$target
case "$chk" in
  /*) : ;;
  *) chk="$(pwd)/$chk" ;;
esac
while [ "$chk" != "/" ]; do
  if [ -L "$chk" ]; then
    echo "refusing: target contains a symlink component: $chk" >&2; exit 2
  fi
  chk=$(dirname "$chk")
done

tgt_abs=$(canon "$target")
case "$tgt_abs" in
  "$prod_abs"|"$prod_abs"/*)
    echo "refusing: target inside production repo: $tgt_abs" >&2; exit 2 ;;
esac
case "$tgt_abs" in
  "$src_abs"|"$src_abs"/*)
    echo "refusing: target inside source vault: $tgt_abs" >&2; exit 2 ;;
esac
case "$src_abs" in
  "$tgt_abs"/*)
    echo "refusing: target is an ancestor of source vault: $tgt_abs" >&2; exit 2 ;;
esac

list_file=$(mktemp)
trap 'rm -f "$list_file"' EXIT
find "$src_abs" -name '*.md' -not -path '*/.*' | sort > "$list_file"
if [ ! -s "$list_file" ]; then
  echo "refusing: source vault contains no Markdown notes: $src_abs" >&2; exit 2
fi
mkdir -p "$tgt_abs/vault" "$tgt_abs/index"
count=0
while IFS= read -r f; do
  rel=${f#"$src_abs"/}
  mkdir -p "$tgt_abs/vault/$(dirname "$rel")"
  # Refuse to follow a pre-existing symlink at the destination.
  if [ -L "$tgt_abs/vault/$rel" ]; then
    echo "refusing: destination is a symlink: $tgt_abs/vault/$rel" >&2; exit 2
  fi
  cp "$f" "$tgt_abs/vault/$rel"
  count=$((count + 1))
done < "$list_file"
echo "seeded $count notes -> $tgt_abs/vault (source untouched: $src_abs)"
