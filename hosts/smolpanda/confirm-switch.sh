#!/run/current-system/sw/bin/bash
# Confirm the generation that was just switched to, and cancel its rollback timer.
#
# Triggered by a root .path unit watching for /home/smolpanda/.hermes/switch-confirmed.
# The agent writes that file ONLY when the operator says "ok" in Discord, and logs the
# exchange. This is the same mechanism as the rebuild trigger: no sudo exists on this
# host, so a root oneshot watching for a file the unprivileged user can create is the
# only way for an unprivileged "yes" to reach a privileged decision.
#
# It refuses to confirm a generation that is not the one the timer would roll back
# FROM, so a stale "ok" cannot bless a system nobody verified.
set -uo pipefail

STATE=/run/hermes-rebuild
TARGET_FILE="$STATE/rollback-target"
HEALTHY="$STATE/healthy"
CONFIRM=/home/smolpanda/.hermes/switch-confirmed
LOG=/var/log/hermes-rebuild-confirm.log
COREUTILS=/run/current-system/sw/bin

say() { printf '%s %s\n' "$($COREUTILS/date -Is)" "$*" | tee -a "$LOG" >&2; }

# Consume the request first: each "ok" fires exactly one confirmation, the same
# contract as the rebuild trigger. If anything below fails, re-arm deliberately.
$COREUTILS/rm -f "$CONFIRM"

if [ ! -s "$TARGET_FILE" ]; then
  say "no rollback was armed — nothing to confirm"
  exit 0
fi

TARGET="$($COREUTILS/cat "$TARGET_FILE")"
CURRENT="$($COREUTILS/readlink -f /run/current-system)"

if [ "$TARGET" = "$CURRENT" ]; then
  say "current generation IS the rollback target ($CURRENT) — a switch did not land; not confirming"
  exit 1
fi

# The timer must still be armed. If it already fired, there is nothing to cancel and
# confirming would falsely report the new generation as good.
if ! $COREUTILS/systemctl is-active --quiet hermes-rebuild-rollback.timer; then
  say "rollback timer is not active — already fired or never armed; not confirming"
  exit 1
fi

say "operator confirmed $CURRENT (rollback target was $TARGET)"
$COREUTILS/systemctl stop hermes-rebuild-rollback.timer || true
$COREUTILS/systemctl reset-failed hermes-rebuild-rollback.service 2>/dev/null || true
$COREUTILS/mkdir -p "$STATE"
# The marker carries the GENERATION it confirms, not just a timestamp. A bare
# "operator-ok <time>" cannot answer the only question the rollback asks -- "is the
# generation that is live now the one somebody confirmed?" -- so a marker left over from
# an earlier switch silently disarmed the next unconfirmed rollback. Format: two fields,
# generation then timestamp. Anything unreadable is treated as NOT healthy.
printf '%s %s\n' "$CURRENT" "$($COREUTILS/date -Is)" > "$HEALTHY"
$COREUTILS/rm -f /home/smolpanda/.hermes/switch-needs-ok
say "timer cancelled; healthy marker written"
