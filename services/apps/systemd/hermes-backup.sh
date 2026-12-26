#!/usr/bin/env bash
# Hermes state backup for smolpanda.
#
# Storage-conscious nightly snapshot of Hermes state. What it takes:
#   - all sqlite DBs at $HERMES_HOME root (state.db, kanban.db, projects.db,
#     verification_evidence.db) and per-profile state.db, via sqlite .backup
#     so live WAL DBs snapshot consistently
#   - config.yaml, .env, auth.json (credential pool, sensitive), SOUL.md,
#     channel_directory.json, gateway_state.json, processes.json, .restart_*
#   - skills/, memories/, cron/, scripts/, sessions/, plugins/, gateway/,
#     state/, platforms/ (dirs, excluding caches)
#   - per-profile skills/ (deduped via hardlinks: all profiles share the same
#     skill tree, so tar stores one copy, same as the ~/.hermes/skills copy)
#   - a consistent pg_dump of the Hindsight Postgres (hindsight/hindsight-<stamp>.dump
#     inside the archive) taken inside the hindsight container
#
# Excluded: logs/, cache/, lsp/, bin/, sandboxes/, pending_messages/,
# profiles-archive/, backups/, models_*_cache*.json, __pycache__.
# Retention: 7 daily snapshots (tar.gz) in $BACKUP_DIR; older snapshots pruned.
# A failed or empty Hindsight dump keeps the archive from being pruned and
# stops the offsite copy for that night, so no good copy is ever deleted
# because of a bad new one. Secrets: backup dir + archives are chmod 700/600.
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-/var/lib/hermes/.hermes}"
BACKUP_DIR="${BACKUP_DIR:-/var/lib/hermes/.hermes/backups}"
KEEP=7
STAMP="$(date +%Y%m%dT%H%M%S)"
TARBALL="${BACKUP_DIR}/hermes-state-${STAMP}.tar.gz"
TMP="$(mktemp -d "${BACKUP_DIR}/.staging.XXXXXX")"
SQLITE_BIN="${SQLITE_BIN:-$(command -v sqlite3 2>/dev/null || { ls -d /nix/store/*sqlite*-bin/bin/sqlite3 2>/dev/null | head -1; })}"
[ -n "$SQLITE_BIN" ] || { echo "sqlite3 not found" >&2; exit 1; }
OFFSITE_SCRIPT="${OFFSITE_SCRIPT:-$(dirname "$0")/hermes-backup-offsite.sh}"
NOTIFY_CHANNEL="${NOTIFY_CHANNEL:-1534949397044138045}"
HERMES_BIN="${HERMES_BIN:-/run/current-system/sw/bin/hermes}"
HINDSIGHT_CONTAINER="${HINDSIGHT_CONTAINER:-hindsight}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
trap 'rm -rf "$TMP" 2>/dev/null || true' EXIT

# One short operator line in Discord. Never fails the backup.
notify() {
  [ "${NOTIFY:-1}" = "1" ] || return 0
  [ -x "$HERMES_BIN" ] || return 0
  HERMES_HOME="$HERMES_HOME" "$HERMES_BIN" send --to "discord:${NOTIFY_CHANNEL}" --quiet "$1" || true
}

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

# 1. Consistent snapshots of live WAL DBs (sqlite .backup), plus a copy of
#    every non-WAL .db at the root and per-profile state.db.
find "$HERMES_HOME" -maxdepth 1 -name '*.db' -print0 | while IFS= read -r -d '' db; do
  base="$(basename "$db")"
  "$SQLITE_BIN" "$db" ".backup '$TMP/$base'"
done
find "$HERMES_HOME"/profiles -maxdepth 2 -name 'state.db' -print0 | while IFS= read -r -d '' db; do
  rel="$(echo "$db" | sed "s|^$HERMES_HOME/||; s|/state.db$||; s|/|_|g")"
  "$SQLITE_BIN" "$db" ".backup '$TMP/state-${rel}.db'"
done
# cron has live sqlite dbs too — snapshot them consistently
for db in "$HERMES_HOME"/cron/*.db; do
  [ -f "$db" ] && "$SQLITE_BIN" "$db" ".backup '$TMP/cron-$(basename "$db")'"
done
# Non-WAL dbs have no -wal/-shm next to them; copy the -wal/-shm sidecars of
# the live ones we snapshotted into the tarball as well (small, harmless).

# 2. Hindsight Postgres dump. The container runs an embedded pg0 on 127.0.0.1:5433
#    with the password in instance.json — read and used INSIDE the container
#    (pgpass file, umask 077), so it never reaches this host's command line,
#    environment or logs. Custom format (-Fc) keeps pg_restore able to do a
#    selective restore; -Z6 compresses it. Low priority: the nightly job must
#    not starve the agents that are answering on the same host.
#
#    `docker exec -i bash -s` gets the script on stdin: no password, no quoting
#    games, and nothing in argv on either side.
HINDSIGHT_DUMP_OK=1
HINDSIGHT_DUMP_NOTE=""
dump_hindsight() {
  local out="$1" log="$2"
  "$DOCKER_BIN" exec -i "$HINDSIGHT_CONTAINER" bash -s >"$out" 2>"$log" <<'EOS'
set -euo pipefail
PGBIN=/home/hindsight/.pg0/installation/18.1.0/bin
INST=/home/hindsight/.pg0/instances/hindsight/instance.json
umask 077
PGPASS=$(mktemp /tmp/pgpass.XXXXXX)
trap 'rm -f "$PGPASS"' EXIT
python3 - "$INST" "$PGPASS" <<'PY'
import json, sys
cfg = json.load(open(sys.argv[1]))
with open(sys.argv[2], "w") as f:
    f.write("127.0.0.1:%s:%s:%s:%s\n" % (cfg["port"], cfg["database"], cfg["username"], cfg["password"]))
PY
export PGPASSFILE="$PGPASS"
PGPORT=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["port"])' "$INST")
exec ionice -c3 nice -n 19 "$PGBIN/pg_dump" -h 127.0.0.1 -p "$PGPORT" -U hindsight -d hindsight -Fc -Z6
EOS
}
mkdir -p "$TMP/hindsight"
HDUMP="$TMP/hindsight/hindsight-${STAMP}.dump"
if dump_hindsight "$HDUMP" "$TMP/hindsight-dump.log"; then
  # A dump we cannot read back is not a backup: check the PGDMP magic and
  # that pg_restore can list it. `-l` to /dev/null, not `| head`: SIGPIPE on
  # head would look like a failure.
  if [ ! -s "$HDUMP" ] || [ "$(head -c 5 "$HDUMP")" != "PGDMP" ]; then
    HINDSIGHT_DUMP_OK=0
    HINDSIGHT_DUMP_NOTE="empty or not a pg_dump archive ($(stat -c%s "$HDUMP" 2>/dev/null || echo 0) bytes)"
  elif ! "$DOCKER_BIN" exec -i "$HINDSIGHT_CONTAINER" /home/hindsight/.pg0/installation/18.1.0/bin/pg_restore -l >/dev/null 2>"$TMP/pg_restore_list.err" <"$HDUMP"; then
    HINDSIGHT_DUMP_OK=0
    HINDSIGHT_DUMP_NOTE="pg_restore -l rejected the dump: $(tr '\n' ' ' <"$TMP/pg_restore_list.err" | cut -c1-200)"
  fi
else
  HINDSIGHT_DUMP_OK=0
  HINDSIGHT_DUMP_NOTE="$(tr '\n' ' ' <"$TMP/hindsight-dump.log" | cut -c1-200)"
fi
if [ "$HINDSIGHT_DUMP_OK" != "1" ]; then
  echo "hindsight dump FAILED: $HINDSIGHT_DUMP_NOTE" >&2
  # Do not upload an archive with junk in it and do not keep it as the newest.
  rm -f "$HDUMP"
  rmdir "$TMP/hindsight" 2>/dev/null || true
  notify "**Hermes backup: Hindsight dump failed** ($HINDSIGHT_DUMP_NOTE). The Hermes state archive is still written; old snapshots are not pruned and nothing is uploaded tonight. journalctl -u hermes-backup -n 50"
fi

# 2b. The password manager's own nightly copy (its data folder is closed to this user).
#     A missing or old copy is reported, but doesn't hold back the rest of the backup.
VAULT_COPY="${VAULT_COPY:-/var/backup/vaultwarden/vault.tar}"
if [ -d "$(dirname "$VAULT_COPY")" ]; then
  if [ -z "$(find "$VAULT_COPY" -mmin -1560 2>/dev/null)" ] || ! install -m 0600 -D "$VAULT_COPY" "$TMP/vaultwarden/vault.tar"; then
    echo "vault copy missing, old or unreadable" >&2
    notify "**Hermes backup: the password vault is missing from tonight's backup** (its copy is missing, older than 26 hours or unreadable). journalctl -u vaultwarden-copy -n 30"
  fi
fi

# 3. Hardlink-copy the root skills dir (per-profile skills/ are the same tree,
#    so one copy in the tarball covers all profiles — no duplication), plus a
#    per-profile skill-metadata marker. Then tar everything.
cp -al "$HERMES_HOME"/skills "$TMP/skills"
for p in "$HERMES_HOME"/profiles/*; do
  [ -d "$p/skills" ] && echo "$(basename "$p")" >> "$TMP/profile-skills.txt"
done
cp -a "$HERMES_HOME"/config.yaml "$HERMES_HOME"/.env "$HERMES_HOME"/auth.json \
      "$HERMES_HOME"/SOUL.md "$HERMES_HOME"/channel_directory.json \
      "$HERMES_HOME"/gateway_state.json "$HERMES_HOME"/processes.json \
      "$HERMES_HOME"/.restart_last_processed.json "$TMP/" 2>/dev/null || true
for d in memories cron scripts sessions plugins gateway state platforms; do
  [ -d "$HERMES_HOME/$d" ] && cp -a "$HERMES_HOME/$d" "$TMP/$d"
done
# The staging dir holds the Hindsight dump in plain text plus every secret the
# tarball carries; keep it 0700 for the minute it exists.
chmod 700 "$TMP" 2>/dev/null || true

# 4. Tar + gzip (best compression; the payload is a few hundred MB pre-compress,
#    mostly text/JSON, so it compresses hard).
# NOTE: profile skills live in the single ~/.hermes/skills copy, so the archive
# carries one skills tree, not 7 duplicates. Each profile keeps its own state.db
# snapshot and config; a full profile restore = restore state.db + skills + root.
tar -C "$TMP" -czf "$TARBALL" --exclude='__pycache__' --exclude='hindsight-dump.log' --exclude='pg_restore_list.err' . || {
  rm -f "$TARBALL"
  notify "**Hermes backup FAILED**: tar of Hermes state did not finish. No snapshot was kept and nothing was pruned."
  exit 1
}

# 5. Cleanup the staging dir (tarball is sealed; the only files rm can't drop
#    are the 555 read-only skill dirs copied in, which is fine).
chmod -R u+w "$TMP" 2>/dev/null
rm -rf "$TMP" 2>/dev/null || true

# 6. Tighten perms on the archive (secrets inside).
chmod 600 "$TARBALL"

# 7. Retention: keep the KEEP most recent snapshots, prune the rest — but ONLY
#    after a night whose dump was good. A missing dump makes this night's
#    archive the newest one; pruning then would delete a good older copy and
#    count the bad one as a keeper. Skipped entirely when the dump failed.
if [ "$HINDSIGHT_DUMP_OK" = "1" ]; then
  ls -1t "$BACKUP_DIR"/hermes-state-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f
else
  echo "retention skipped: newest archive has no Hindsight dump" >&2
fi

echo "backup ok: $TARBALL ($(du -h "$TARBALL" | cut -f1)) hindsight_dump=$HINDSIGHT_DUMP_OK"

# 8. Offsite copy (encrypted, Google Drive) — only after a complete archive.
#    The offsite script is silent when all is well and sends one Discord line
#    on any failure. Without a Hindsight dump there is nothing worth shipping.
if [ "$HINDSIGHT_DUMP_OK" = "1" ] && [ -x "$OFFSITE_SCRIPT" ]; then
  BACKUP_DIR="$BACKUP_DIR" "$OFFSITE_SCRIPT" "$TARBALL" || exit 1
fi

[ "$HINDSIGHT_DUMP_OK" = "1" ] || exit 1
