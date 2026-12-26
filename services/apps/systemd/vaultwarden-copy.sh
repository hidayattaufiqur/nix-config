#!/usr/bin/env bash
# vaultwarden-copy.sh <data folder> <target folder>: writes vault.tar, or keeps the old one and fails.
set -euo pipefail
data=$1 target=$2
new=$(mktemp -d "$target/.new.XXXXXX")
trap 'rm -rf "$new"' EXIT
mkdir "$new/vault"
sqlite3 "$data/db.sqlite3" ".backup '$new/vault/db.sqlite3'"
[ "$(sqlite3 "$new/vault/db.sqlite3" 'pragma integrity_check')" = ok ]
for f in "$data"/rsa_key* "$data/attachments" "$data/sends"; do
  if [ -e "$f" ]; then cp -r "$f" "$new/vault/"; fi
done
ls "$new"/vault/rsa_key* >/dev/null
tar -C "$new" -cf "$new/vault.tar" vault
mv "$new/vault.tar" "$target/vault.tar"
