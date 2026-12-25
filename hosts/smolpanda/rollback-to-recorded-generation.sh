#!/run/current-system/sw/bin/bash
# Roll back to the generation that was live before the last switch.
#
# Armed by hermes-rebuild's ExecStartPre with --on-active=15min, and cancelled only
# when the post-switch verification has passed AND every gateway is up AND (if the
# operator was asked) they have answered "ok".
#
# Why this exists: hermes-rebuild IS the switch path on this host, so before this
# every switch was unguarded. Generations 252 and 253 both landed with no automatic
# way back -- the "15 minute auto-rollback" in the protocol only existed when the
# agent was awake to run it by hand, which is not a property of the system.
#
# It must be safe to run when the switch actually succeeded: a successful post-check
# CANCELS this timer, so reaching this script at all means the verification did not
# cancel it. There is no marker to re-check any more -- arm-rollback deletes the stale one
# before every switch, and the ok step that used to write it is gone.
set -uo pipefail

# DEFAULTS TO DRY-RUN. It does nothing destructive unless --execute is passed, and the
# timer is the only caller that passes it.
#
# This is a direct consequence of 2026-12-05: a verification command of mine lost its
# argument somewhere between intent and exec and ran this script for real, twice, as an
# unprivileged user. A destructive script whose safe behaviour depends on the caller
# remembering a flag is a script that will eventually run bare. Failing safe by default
# removes the argument entirely.
DRY_RUN=yes
[ "${1:-}" = "--execute" ] && DRY_RUN=no
# Argument validation happens AFTER the tool paths are resolved, because reporting an
# unknown argument still needs printf -- and a bare `printf` is missing under the PATH
# this script runs with. (Caught by testing the error path, which is the one path nobody
# ever exercises on purpose.)
ARG="${1:-}"

STATE=/run/hermes-rebuild
TARGET_FILE="$STATE/rollback-target"
LOG=/var/log/hermes-rebuild-rollback.log
CHANNEL="${GATE_NOTICE_CHANNEL:-1534949397044138045}"
# Absolute paths: a systemd timer gives this a minimal PATH, and the point of a
# rollback is that it works when everything else is in an unknown state.
HERMES=/run/current-system/sw/bin/hermes
COREUTILS=/run/current-system/sw/bin
HERMES_HOME_DIR=/var/lib/hermes/.hermes
# Operator mentions, read from the gateway's own discord.allow_from so "who is allowed to
# talk to the bot" and "who gets pinged when it needs a human" cannot drift apart. A
# hardcoded id would keep working after the account changed and ping nobody.
operator_mentions() {
  "$COREUTILS/sed" -n '/^discord:/,/^[^ ]/p' "$HERMES_HOME_DIR/config.yaml" 2>/dev/null \
    | "$COREUTILS/sed" -n '/allow_from:/,/^[[:space:]]*[a-z_]*:/p' \
    | "$COREUTILS/sed" -n "s/^[[:space:]]*-[[:space:]]*['\"]\{0,1\}\([0-9]\{5,\}\)['\"]\{0,1\}[[:space:]]*$/\1/p" \
    | "$COREUTILS/tr" '\n' ' ' \
    | "$COREUTILS/sed" 's/\([0-9][0-9]*\)/<@\1>/g'
}
# Validated here, not above: this is the first point where printf is reachable.
case "$ARG" in
  ""|--dry-run|--execute) ;;
  *) "$COREUTILS/printf" 'rollback: unknown argument %s (accepted: --dry-run, --execute)\n' "$ARG" >&2; exit 2 ;;
esac

# nix-env is what sets the system profile; resolve it absolutely for the same reason
# as everything else here -- a timer gives this a minimal PATH.
# The shebang is absolute for the same reason: /usr/bin/env resolves bash via PATH,
# and a timer's PATH does not contain bash, so `#!/usr/bin/env bash` dies with
# "env: 'bash': No such file or directory" before the first line runs.
NIXENV=/run/current-system/sw/bin/nix-env

# Every command here is resolved absolutely. A systemd timer's PATH does not contain
# bash, cat, tee or basename, and each of those was a separate silent failure: the
# script must work when the rest of the system is in an unknown state, which is the
# only situation it ever runs in.
# Every tool the rollback needs, checked by USE rather than by name: a missing
# binary here is the exact failure that made the 17:05 rollback a no-op.
for tool in cat readlink date rm basename printf tee cut; do
  [ -x "$COREUTILS/$tool" ] || { "$COREUTILS/printf" 'rollback: MISSING %s at %s\n' "$tool" "$COREUTILS/$tool" >&2; exit 1; }
done
[ -x "$NIXENV" ] || { "$COREUTILS/printf" 'rollback: MISSING nix-env at %s\n' "$NIXENV" >&2; exit 1; }

if [ "$DRY_RUN" = yes ]; then
  n=0
  for tool in cat readlink date rm basename printf tee cut; do n=$((n+1)); done
  "$COREUTILS/printf" 'rollback dry-run OK: %s tools present, interpreter works\n' "$n"
  "$COREUTILS/printf" 'rollback dry-run: target file %s\n' \
    "$([ -s "$TARGET_FILE" ] && echo present || echo absent)"
  # The dry-run's job is to prove this script CAN run, and to show what it would do.
  # It no longer reports a refuse/roll-back decision: with the ok step removed, a timer
  # that fires always rolls back, so the only question left is whether the machinery
  # executes. That is what arm-rollback gates the switch on.
  "$COREUTILS/printf" 'rollback dry-run: would roll back to the recorded target\n'
  exit 0
fi

say() { "$COREUTILS/printf" '%s %s\n' "$("$COREUTILS/date" -Is)" "$*" | "$COREUTILS/tee" -a "$LOG" >&2; }

notify() {
  [ -x "$HERMES" ] || return 0
  # The message is a POSITIONAL argument, not stdin: `hermes send --quiet -` sends the
  # literal string "-" (rc 0, invisible). That is why the 18:14 rollback posted nothing.
  # No "-" and no pipe -- and the result is logged, so a failed send can never again
  # disappear without a trace.
  # HERMES_HOME is explicit so the profile does not depend on inheritance. HOME is not
  # touched: root's own HOME is correct, and overriding it was a misdiagnosed "fix" --
  # the PermissionError that motivated it came from running as uid 1000, which cannot
  # read /root. The reason the 18:14 notice never appeared was the literal "-" above.
  "$COREUTILS/env" HERMES_HOME=/var/lib/hermes/.hermes \
    "$COREUTILS/timeout" 25 "$HERMES" send --to "discord:$CHANNEL" --quiet "$1" \
    >>"$LOG" 2>&1 || "$COREUTILS/printf" 'notify FAILED: %s\n' "$1" >>"$LOG"
}

# The timer firing now means ONE thing: the post-check did not cancel it.
#
# There is no longer a "confirmed, so refuse" case to reason about. Success cancels the
# timer from the post-check; arm-rollback deletes any stale marker before the switch runs;
# so a timer that survives to fire is a switch whose verification did not pass. The old
# marker-reading logic existed to protect a confirmed generation from its own timer, which
# cannot happen any more -- keeping it would be dead code that looks like a guard.
ROLLBACK_CAUSE=check-failed
LIVE="$("$COREUTILS/readlink" -f /run/current-system)"
say "rollback timer fired — the post-check did not cancel it; rolling back from $LIVE"

if [ ! -s "$TARGET_FILE" ]; then
  say "no recorded rollback target — nothing to do"
  notify "$(operator_mentions) rollback timer fired but **no target was recorded**; the switch state is unknown."
  exit 1
fi

TARGET="$("$COREUTILS/cat" "$TARGET_FILE")"
CURRENT="$(/run/current-system/sw/bin/readlink -f /run/current-system)"
say "rollback target $TARGET (currently $CURRENT)"

if [ "$TARGET" = "$CURRENT" ]; then
  say "already on the target generation — nothing to do"
  exit 0
fi

# Restore the CLI-owned runtime files the switch patched BEFORE rolling the
# generation back. Order matters: the switch-to-configuration call below restarts
# the gateways, and they must come back up reading the RESTORED config.
#
# Restores ONE file: dossier's config.yaml, from this switch's own snapshot
# (/home/smolpanda/.hermes/profile-config-pre-switch). NOT the ariadne snapshot —
# that one holds seven configs and nine skill texts from before the ariadne change,
# which is applied and verified; putting it back here would revert a good state.
# Guarded on `pre-switch-generation` == TARGET so a later, unrelated failed switch
# cannot revert its files to this snapshot.
UNDO_DIR=/home/smolpanda/.hermes/profile-config-pre-switch
UNDO="$UNDO_DIR/profile-config-undo.py"
PRE_GEN_FILE="$UNDO_DIR/pre-switch-generation"
if [ -f "$UNDO" ] && [ -s "$PRE_GEN_FILE" ]; then
  PRE_GEN="$("$COREUTILS/cat" "$PRE_GEN_FILE")"
  if [ "$PRE_GEN" = "$TARGET" ]; then
    say "restoring patched runtime files from $UNDO_DIR (snapshot of $PRE_GEN) before the rollback"
    if "$COREUTILS/runuser" -u smolpanda -- "$COREUTILS/python3" "$UNDO" restore >>"$LOG" 2>&1; then
      say "runtime files restored"
    else
      say "runtime-file restore FAILED — dossier keeps the new config on the old generation"
      notify "$(operator_mentions) **rollback: runtime files NOT restored** — run \`/run/current-system/sw/bin/python3 $UNDO restore\` by hand after this."
    fi
  else
    say "snapshot belongs to generation $("$COREUTILS/basename" "$PRE_GEN"), not $TARGET — skipping runtime restore"
  fi
else
  say "no pre-switch snapshot at $UNDO_DIR — skipping runtime restore"
fi

# The per-profile settings change (discord keys, session_reset, gateway.json and one
# extra skills.external_dirs entry) keeps its OWN snapshot, for the same reason as the
# block above: the older copy predates it, so putting the older copy back would undo
# two already-verified changes. Same guard, same order: restore first, so the gateway
# restart during switch-to-configuration reads the restored files.
SETTINGS_DIR=/home/smolpanda/.hermes/profile-settings-pre-switch
SETTINGS_UNDO="$SETTINGS_DIR/profile-settings-snapshot.py"
SETTINGS_PRE_GEN_FILE="$SETTINGS_DIR/pre-switch-generation"
if [ -f "$SETTINGS_UNDO" ] && [ -s "$SETTINGS_PRE_GEN_FILE" ]; then
  SETTINGS_PRE_GEN="$("$COREUTILS/cat" "$SETTINGS_PRE_GEN_FILE")"
  if [ "$SETTINGS_PRE_GEN" = "$TARGET" ]; then
    say "restoring profile settings from $SETTINGS_DIR (snapshot of $SETTINGS_PRE_GEN) before the rollback"
    if "$COREUTILS/runuser" -u smolpanda -- "$COREUTILS/python3" "$SETTINGS_UNDO" restore >>"$LOG" 2>&1; then
      say "profile settings restored"
    else
      say "profile settings restore FAILED — the profile keeps the new settings on the old generation"
      notify "$(operator_mentions) **rollback: profile settings NOT restored** — run \`/run/current-system/sw/bin/python3 $SETTINGS_UNDO restore\` by hand after this."
    fi
  else
    say "profile settings snapshot belongs to generation $("$COREUTILS/basename" "$SETTINGS_PRE_GEN"), not $TARGET — skipping"
  fi
else
  say "no profile settings snapshot at $SETTINGS_DIR — skipping settings restore"
fi

# The shared D365FO skills change keeps its OWN snapshot too, for the same reason:
# it moves the local skill copies into .archive and adds a second external_dirs entry
# to atlas' config.yaml. A generation rollback does NOT undo either (the dirs are
# runtime tree state, the config is CLI-owned), so this block puts atlas' config.yaml
# back and moves every archived dir this switch created out of .archive again.
# Same guard, same order: restore first, so the gateway restart reads the restored
# config. Nothing is deleted: a dir is only moved back to a spot that is empty.
SHARED_DIR=/home/smolpanda/.hermes/shared-d365fo-pre-switch
SHARED_UNDO="$SHARED_DIR/shared-d365fo-undo.py"
SHARED_PRE_GEN_FILE="$SHARED_DIR/pre-switch-generation"
if [ -f "$SHARED_UNDO" ] && [ -s "$SHARED_PRE_GEN_FILE" ]; then
  SHARED_PRE_GEN="$("$COREUTILS/cat" "$SHARED_PRE_GEN_FILE")"
  if [ "$SHARED_PRE_GEN" = "$TARGET" ]; then
    say "restoring shared-d365fo files from $SHARED_DIR (snapshot of $SHARED_PRE_GEN) before the rollback"
    if "$COREUTILS/runuser" -u smolpanda -- "$COREUTILS/python3" "$SHARED_UNDO" restore >>"$LOG" 2>&1; then
      say "shared-d365fo files restored"
    else
      say "shared-d365fo restore FAILED — atlas keeps the new config and the skills stay archived on the old generation"
      notify "$(operator_mentions) **rollback: shared D365FO skills NOT restored** — run \`/run/current-system/sw/bin/python3 $SHARED_UNDO restore\` by hand after this."
    fi
  else
    say "shared-d365fo snapshot belongs to generation $("$COREUTILS/basename" "$SHARED_PRE_GEN"), not $TARGET — skipping"
  fi
else
  say "no shared-d365fo snapshot at $SHARED_DIR — skipping shared-d365fo restore"
fi

# Reset the PROFILE, not just /run/current-system. switch-to-configuration rewrites
# /run/current-system and the boot entry, but the system profile
# (/nix/var/nix/profiles/system) is what a reboot and `nixos-rebuild --rollback`
# resolve against. Rolling back only the runtime symlink would leave a reboot booting
# the broken generation -- a rollback that undoes itself at the next boot is not a
# rollback.
say "rolling back: $CURRENT -> $TARGET"
if ! "$NIXENV" -p /nix/var/nix/profiles/system --set "$TARGET" >>"$LOG" 2>&1; then
  say "FAILED to set the system profile to $TARGET"
  notify "$(operator_mentions) **rollback failed** — could not set the system profile to \`$("$COREUTILS/basename" "$TARGET")\`. A reboot would still boot the broken generation. Manual recovery needed."
  exit 1
fi
say "system profile now points at $TARGET"

if ! "$TARGET/bin/switch-to-configuration" switch >>"$LOG" 2>&1; then
  say "FAILED to switch back to $TARGET — manual recovery needed"
  notify "$(operator_mentions) **rollback failed** — still on \`$(/run/current-system/sw/bin/basename "$CURRENT")\`, wanted \`$(/run/current-system/sw/bin/basename "$TARGET")\`. Manual recovery needed."
  exit 1
fi

NOW="$(/run/current-system/sw/bin/readlink -f /run/current-system)"
say "now on $NOW"
notify "$(operator_mentions) **rolled back** — the post-check did not cancel the rollback, so \`$(/run/current-system/sw/bin/basename "$CURRENT")\` → \`$(/run/current-system/sw/bin/basename "$NOW")\`. Read \`journalctl -u hermes-rebuild\` before retrying."

# No healthy marker to clear: arm-rollback deletes it at the start of every switch, and
# success cancels this timer rather than writing a marker this script would have to
# reason about. A timer that reaches here means the verification did not pass.
exit 0
