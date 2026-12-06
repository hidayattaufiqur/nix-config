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
# It must be safe to run when the switch actually succeeded and nobody cancelled:
# rolling back a healthy system is worse than not rolling back, so it re-checks the
# health marker first and refuses if the post-check has since written success.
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
HEALTHY="$STATE/healthy"
OK_PROMPT_FILE="$STATE/ok-prompt-at"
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
  "$COREUTILS/printf" 'rollback dry-run: target file %s, healthy marker %s\n' \
    "$([ -s "$TARGET_FILE" ] && echo present || echo absent)" \
    "$([ -e "$HEALTHY" ] && echo present || echo absent)"
  # Report the decision the guard WILL make, without acting on it. This is what makes
  # the dry-run worth running: it answers "would silence roll back?" before the timer
  # has to find out.
  LIVE_DRY="$("$COREUTILS/readlink" -f /run/current-system)"
  if [ -e "$HEALTHY" ]; then
    STAMP_DRY="$("$COREUTILS/cut" -d' ' -f1 "$HEALTHY" 2>/dev/null || true)"
    case "$STAMP_DRY" in
      /nix/store/*) [ "$STAMP_DRY" = "$LIVE_DRY" ] \
        && "$COREUTILS/printf" 'rollback dry-run: healthy names the LIVE generation -> would REFUSE\n' \
        || "$COREUTILS/printf" 'rollback dry-run: healthy names %s, live is %s -> would ROLL BACK\n' "$STAMP_DRY" "$LIVE_DRY" ;;
      *) "$COREUTILS/printf" 'rollback dry-run: healthy not in generation format ("%s") -> would ROLL BACK\n' "${STAMP_DRY:-empty}" ;;
    esac
  else
    "$COREUTILS/printf" 'rollback dry-run: no healthy marker -> would ROLL BACK\n'
  fi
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

# Refuse ONLY if the marker names the generation that is live right now. Every other
# case fails TOWARD rolling back:
#   missing            -> nothing confirmed this generation
#   old format         -> "operator-ok <time>", no generation, so it confirms nothing
#   unreadable/garbled -> cannot establish that this generation was confirmed
# The previous version refused on mere existence, so a marker left over from an earlier
# switch disarmed the next unconfirmed rollback -- an unverified generation could become
# permanent by inaction, which is the exact failure this whole mechanism exists to stop.
LIVE="$("$COREUTILS/readlink" -f /run/current-system)"
if [ -e "$HEALTHY" ]; then
  STAMP="$("$COREUTILS/cut" -d' ' -f1 "$HEALTHY" 2>/dev/null || true)"
  case "$STAMP" in
    /nix/store/*)
      if [ "$STAMP" = "$LIVE" ]; then
        say "healthy marker names the live generation ($STAMP) — this switch was confirmed; refusing to roll back"
        exit 0
      fi
      say "healthy marker names $STAMP but live is $LIVE — a DIFFERENT switch was confirmed; rolling back"
      ROLLBACK_CAUSE=unconfirmed
      ;;
    *)
      say "healthy marker is not in generation format (\"${STAMP:-empty}\") — treating as NOT confirmed; rolling back"
      ROLLBACK_CAUSE=unconfirmed
      ;;
  esac
else
  say "no healthy marker — nothing confirmed this generation; rolling back"
  # Distinguish "nobody said ok" from "the check failed". The post-check writes the prompt
  # timestamp exactly when it is asking for an ok; if that file exists, the switch passed
  # and only the go is missing. If it does not, the verification itself failed.
  if [ -s "$OK_PROMPT_FILE" ]; then
    ROLLBACK_CAUSE=unconfirmed
  else
    ROLLBACK_CAUSE=check-failed
  fi
fi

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
# "failed switch" was wrong for both causes and the operator called it out: the switch
# usually LANDED and it was the confirmation that did not arrive, or the verification
# itself failed. Say which, because they need different responses.
case "$ROLLBACK_CAUSE" in
  unconfirmed)
    notify "$(operator_mentions) **rolled back** — the switch was not confirmed within 15 min, so \`$(/run/current-system/sw/bin/basename "$CURRENT")\` → \`$(/run/current-system/sw/bin/basename "$NOW")\`. Nothing is broken; it was never approved. The same commit can be switched again." ;;
  *)
    notify "$(operator_mentions) **rolled back** — the post-check failed, so \`$(/run/current-system/sw/bin/basename "$CURRENT")\` → \`$(/run/current-system/sw/bin/basename "$NOW")\`. The generation itself is suspect; read \`journalctl -u hermes-rebuild\` before retrying." ;;
esac

# Leave a trace the next run can see, and disarm the health marker so a later timer
# cannot read a stale success from before this rollback.
/run/current-system/sw/bin/rm -f "$HEALTHY"
exit 0
