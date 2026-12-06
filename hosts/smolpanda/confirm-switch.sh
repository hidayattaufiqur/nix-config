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
# When the post-check posted the "reply ok" prompt. The operator's "ok" has to be NEWER
# than this, or it belongs to a different switch.
PROMPT_FILE="$STATE/ok-prompt-at"
CONFIRM=/home/smolpanda/.hermes/switch-confirmed
LOG=/var/log/hermes-rebuild-confirm.log
COREUTILS=/run/current-system/sw/bin

say() { printf '%s %s\n' "$($COREUTILS/date -Is)" "$*" | tee -a "$LOG" >&2; }

# The request is consumed only on a path that LEAVES the switch decided -- see the
# exit points. Consuming first (as this script used to) destroyed the evidence on every
# refusal, so a second "ok" could not be told apart from a retry of the same one.

if [ ! -s "$TARGET_FILE" ]; then
  say "no rollback was armed — nothing to confirm"
  $COREUTILS/rm -f "$CONFIRM"
  exit 0
fi

TARGET="$($COREUTILS/cat "$TARGET_FILE")"
CURRENT="$($COREUTILS/readlink -f /run/current-system)"

if [ "$TARGET" = "$CURRENT" ]; then
  say "current generation IS the rollback target ($CURRENT) — a switch did not land; not confirming"
  $COREUTILS/rm -f "$CONFIRM"
  exit 1
fi

# The timer must still be armed. If it already fired, there is nothing to cancel and
# confirming would falsely report the new generation as good.
if ! $COREUTILS/systemctl is-active --quiet hermes-rebuild-rollback.timer; then
  say "rollback timer is not active — already fired or never armed; not confirming"
  $COREUTILS/rm -f "$CONFIRM"
  exit 1
fi

# ── LATE-OK GUARD ───────────────────────────────────────────────────────────
# An "ok" is only ever an answer to a question that was already asked. On 2026-12-06 the
# operator said ok at 11:36 for a switch that had rolled back at 11:24; the re-triggered
# switch posted its prompt at 11:38:31, and the confirm landed at 11:37:57 -- 34 seconds
# BEFORE the prompt existed. The old script accepted it, because it only checked that
# *some* switch was armed, never that the ok was answering *this* one.
#
# Both sides are timestamps now: the post-check writes when it posted the prompt, the
# agent writes the Discord message time of the ok it is acting on, and an ok that is not
# strictly newer than the prompt is refused. A rolled-back switch needs a fresh go.
if [ ! -s "$PROMPT_FILE" ]; then
  say "no ok-prompt timestamp recorded ($PROMPT_FILE) — refusing: cannot tell which prompt this ok answers"
  exit 1
fi
PROMPT_AT="$($COREUTILS/cat "$PROMPT_FILE")"
PROMPT_EPOCH="$($COREUTILS/date -d "$PROMPT_AT" +%s 2>/dev/null || echo "")"
if [ -z "$PROMPT_EPOCH" ]; then
  say "ok-prompt timestamp unreadable (\"$PROMPT_AT\") — refusing: fail closed"
  exit 1
fi

OK_AT=""
if [ -s "$CONFIRM" ]; then
  # The agent rewrites switch-confirmed with the Discord timestamp of the message it is
  # acting on. An empty file (the old contract) cannot prove freshness, so it is refused.
  OK_AT="$($COREUTILS/cat "$CONFIRM")"
fi
# Tolerate both ISO ("2026-12-06T11:38:00+07:00") and epoch seconds.
case "$OK_AT" in
  '' ) OK_EPOCH="" ;;
  *[!0-9]* ) OK_EPOCH="$($COREUTILS/date -d "$OK_AT" +%s 2>/dev/null || echo "")" ;;
  * ) OK_EPOCH="$OK_AT" ;;
esac
if [ -z "$OK_EPOCH" ]; then
  $COREUTILS/rm -f "$CONFIRM"
  say "ok timestamp missing or unreadable (\"$OK_AT\") — refusing: cannot prove this ok is newer than the prompt"
  exit 1
fi
# NOTE: an EMPTY switch-confirmed is refused above. That is deliberate: the freshness
# proof is the whole point of this guard, and an empty file cannot carry one. The agent
# must write the Discord message timestamp of the "ok" it is acting on:
#     hermes-gateway  ->  write "2026-12-06T11:44:12+07:00" into ~/.hermes/switch-confirmed
if [ "$OK_EPOCH" -le "$PROMPT_EPOCH" ]; then
  $COREUTILS/rm -f "$CONFIRM"
  say "STALE OK: message time $OK_AT ($OK_EPOCH) is not newer than the prompt at $PROMPT_AT ($PROMPT_EPOCH) — refusing. Ask for a fresh go."
  exit 1
fi

say "operator confirmed $CURRENT (rollback target was $TARGET; ok $OK_AT newer than prompt $PROMPT_AT)"
$COREUTILS/systemctl stop hermes-rebuild-rollback.timer || true
$COREUTILS/systemctl reset-failed hermes-rebuild-rollback.service 2>/dev/null || true
$COREUTILS/mkdir -p "$STATE"
# The marker carries the GENERATION it confirms, not just a timestamp. A bare
# "operator-ok <time>" cannot answer the only question the rollback asks -- "is the
# generation that is live now the one somebody confirmed?" -- so a marker left over from
# an earlier switch silently disarmed the next unconfirmed rollback. Format: two fields,
# generation then timestamp. Anything unreadable is treated as NOT healthy.
printf '%s %s\n' "$CURRENT" "$($COREUTILS/date -Is)" > "$HEALTHY"
$COREUTILS/rm -f "$CONFIRM" "$PROMPT_FILE" /home/smolpanda/.hermes/switch-needs-ok
say "timer cancelled; healthy marker written"
