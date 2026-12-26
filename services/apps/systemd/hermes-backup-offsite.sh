#!/usr/bin/env bash
# Offsite copy of the nightly Hermes backup to Google Drive, encrypted.
#
# Order matters:
#   1. the target must be an rclone `crypt` remote (fail closed, before any
#      credential is even used, so nothing can ever be uploaded unencrypted)
#   2. the archive must carry a Hindsight dump
#   3. login and quota are checked (>= OFFSITE_MIN_FREE_GB free, else skip)
#   4. upload, bandwidth-limited so the bots stay responsive
#   5. verify the stored object with `rclone cryptcheck`
#   6. only then delete the oldest uploads, keeping exactly OFFSITE_KEEP nights
#
# Silent when all is well; one short Discord line on any failure.
#
# Only files matching `hermes-state-<stamp>.tar.gz` at the root of
# OFFSITE_REMOTE are ever deletion candidates, and never the file just
# uploaded. Deletion is permanent (`--drive-use-trash=false`) because the
# Drive trash counts as quota.
#
# The rclone config is seeded from a read-only sops-rendered secret and copied
# to a WRITABLE path first: rclone rewrites its OAuth token into that file on
# refresh, which a rendered /run/secrets file cannot hold. A marker in the
# config dir records which seed was installed, so a rotated seed replaces the
# live copy once and an unchanged seed never clobbers a refreshed token.
set -euo pipefail

ARCHIVE="${1:?usage: hermes-backup-offsite.sh <archive.tar.gz>}"
OFFSITE_RCLONE_BIN="${OFFSITE_RCLONE_BIN:-rclone}"
OFFSITE_RCLONE_CONFIG="${OFFSITE_RCLONE_CONFIG:-/home/smolpanda/.config/rclone-backup/rclone.conf}"
OFFSITE_RCLONE_SEED="${OFFSITE_RCLONE_SEED:-/run/secrets/rclone-backup-config}"
OFFSITE_REMOTE="${OFFSITE_REMOTE:-backup-crypt:}"
OFFSITE_KEEP="${OFFSITE_KEEP:-3}"
OFFSITE_MIN_FREE_GB="${OFFSITE_MIN_FREE_GB:-5}"
OFFSITE_BWLIMIT="${OFFSITE_BWLIMIT:-8M}"
NOTIFY_CHANNEL="${NOTIFY_CHANNEL:-1534949397044138045}"
HERMES_BIN="${HERMES_BIN:-/run/current-system/sw/bin/hermes}"
HERMES_HOME="${HERMES_HOME:-/var/lib/hermes/.hermes}"
NOTIFY="${NOTIFY:-1}"
NAME_RE='^hermes-state-[0-9]{8}T[0-9]{6}\.tar\.gz$'

fail() {
  echo "offsite: $1" >&2
  if [ "$NOTIFY" = "1" ] && [ -x "$HERMES_BIN" ]; then
    HERMES_HOME="$HERMES_HOME" "$HERMES_BIN" send --to "discord:${NOTIFY_CHANNEL}" --quiet \
      "**Offsite backup FAILED**: $1" || true
  fi
  exit 1
}

[ -f "$ARCHIVE" ] || fail "archive not found: $(basename "$ARCHIVE")"
base="$(basename "$ARCHIVE")"
printf '%s' "$base" | grep -Eq "$NAME_RE" || fail "archive name '$base' does not match hermes-state-<stamp>.tar.gz"

# --- seed the writable rclone config -----------------------------------------
cfgdir="$(dirname "$OFFSITE_RCLONE_CONFIG")"
if [ -r "$OFFSITE_RCLONE_SEED" ]; then
  seedsum="$(sha256sum <"$OFFSITE_RCLONE_SEED" | cut -d' ' -f1)"
  mark="$cfgdir/.seed.sha256"
  oldsum="$(cat "$mark" 2>/dev/null || true)"
  if [ ! -e "$OFFSITE_RCLONE_CONFIG" ] || [ "$seedsum" != "$oldsum" ]; then
    mkdir -p "$cfgdir"
    chmod 700 "$cfgdir"
    ( umask 077; cp "$OFFSITE_RCLONE_SEED" "$OFFSITE_RCLONE_CONFIG.tmp" && mv "$OFFSITE_RCLONE_CONFIG.tmp" "$OFFSITE_RCLONE_CONFIG" )
    printf '%s\n' "$seedsum" > "$mark"
  fi
fi
[ -r "$OFFSITE_RCLONE_CONFIG" ] || fail "no readable rclone config at $OFFSITE_RCLONE_CONFIG"

rc() { "$OFFSITE_RCLONE_BIN" --config "$OFFSITE_RCLONE_CONFIG" "$@"; }

# --- 1. target must be a crypt remote ----------------------------------------
remote_name="${OFFSITE_REMOTE%%:*}"
remote_type="$(rc config dump 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
try:
    d = json.load(sys.stdin)
except Exception:
    print(""); raise SystemExit(0)
print((d.get(name) or {}).get("type", ""))
' "$remote_name")" || fail "cannot read rclone config"
[ "$remote_type" = "crypt" ] || fail "target '$remote_name' is type '${remote_type:-unknown}', not an encrypted crypt remote — refusing to upload secrets unencrypted"

# --- 2. archive must carry a Hindsight dump ---------------------------------
# One tar listing, reused below by the post-upload check.
listing="$(tar -tzf "$ARCHIVE" 2>/dev/null)" || fail "cannot read $base as a tar.gz archive"
printf '%s\n' "$listing" | grep -Eq '^\./hindsight/hindsight-[0-9]{8}T[0-9]{6}\.dump$' \
  || fail "$base has no Hindsight dump — nothing uploaded, nothing deleted"

# --- 3. login and free space -------------------------------------------------
if ! about="$(rc about "$OFFSITE_REMOTE" --json 2>&1)"; then
  fail "Drive login or quota check failed: $(printf '%s' "$about" | tr '\n' ' ' | cut -c1-140)"
fi
free_gb="$(printf '%s' "$about" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    print(int(d.get("free", 0)) // (1024**3))
except Exception:
    print(-1)
')"
[ "$free_gb" -ge "$OFFSITE_MIN_FREE_GB" ] || fail "only ${free_gb} GB free on Drive (needs ${OFFSITE_MIN_FREE_GB} GB) — upload skipped"

# --- 4. upload ---------------------------------------------------------------
uploaded=0
verified=0
cleanup() {
  # If the upload landed but never verified, the remote copy is junk: it would
  # count against the quota and look like a good night to the retention pass.
  # Remove it — it is the file this run uploaded, nothing else.
  if [ "$uploaded" = "1" ] && [ "$verified" != "1" ]; then
    rc deletefile --drive-use-trash=false "$OFFSITE_REMOTE$base" >/dev/null 2>&1 || true
  fi
  [ -n "${checkdir:-}" ] && rm -rf "$checkdir" 2>/dev/null || true
}
trap cleanup EXIT
rc copyto --bwlimit "$OFFSITE_BWLIMIT" --stats 0 "$ARCHIVE" "$OFFSITE_REMOTE$base" >/dev/null 2>&1 \
  || fail "upload of $base failed"
uploaded=1

# --- 5. verify the stored copy -----------------------------------------------
# cryptcheck compares a plaintext tree against the encrypted remote. Point it
# at ONE file via --include so it checks the archive just uploaded, not older
# nights; a hardlink in a scratch dir avoids copying 1 GB.
checkdir="$(mktemp -d "${TMPDIR:-/tmp}/offsite-check.XXXXXX")"
ln "$ARCHIVE" "$checkdir/$base" 2>/dev/null || cp "$ARCHIVE" "$checkdir/$base"
if ! rc cryptcheck --one-way --include "$base" "$checkdir" "$OFFSITE_REMOTE" >"$checkdir/cryptcheck.log" 2>&1; then
  fail "cryptcheck of $base failed: $(tr '\n' ' ' <"$checkdir/cryptcheck.log" | cut -c1-160)"
fi
grep -q "matching files" "$checkdir/cryptcheck.log" || fail "cryptcheck of $base matched nothing on the remote"
verified=1

# --- 6. retention: exactly OFFSITE_KEEP nights, newest kept -----------------
rc lsf --files-only --max-depth 1 "$OFFSITE_REMOTE" 2>/dev/null | grep -E "$NAME_RE" | sort > "$checkdir/remote.txt" \
  || fail "cannot list the remote for retention"
grep -qx "$base" "$checkdir/remote.txt" || fail "$base is not listed on the remote after upload"
total="$(grep -c . "$checkdir/remote.txt")"
# Delete the oldest entries that are NOT the upload just made, until exactly
# OFFSITE_KEEP remain. Iterating instead of a single head keeps the count right
# even if an out-of-order (older) archive was uploaded, and the just-uploaded
# name is never a candidate — the script never deletes what it did not upload
# and never deletes the copy it just verified.
while [ "$total" -gt "$OFFSITE_KEEP" ]; do
  victim="$(grep -vxF "$base" "$checkdir/remote.txt" | head -n 1 || true)"
  [ -n "$victim" ] || break
  rc deletefile --drive-use-trash=false "$OFFSITE_REMOTE$victim" >/dev/null 2>&1 \
    || fail "could not delete old upload $victim (new upload $base is kept)"
  grep -vxF "$victim" "$checkdir/remote.txt" > "$checkdir/remote.tmp" || true
  mv "$checkdir/remote.tmp" "$checkdir/remote.txt"
  total=$(( total - 1 ))
done

echo "offsite ok: $base ($total nights)"
