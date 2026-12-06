#!/usr/bin/env bash
# Pattern self-check. Kept in the tree so a pattern edit is verified, not assumed.
# Run: bash scripts/hooks/selftest.sh
#
# The hook splits its patterns four ways on purpose:
#
#   CRED_RE / MSG_CRED_RE         a secret — BLOCKS in every repo, private or not
#   PERSONAL_RE / MSG_PERSONAL_RE personal data — blocks under `public`, warns
#                                 under `private` (see gate-repos.conf)
#
# So "catches a credential" and "catches personal data" are separate assertions:
# if they collapse into one regex again, the private policy would have to let
# secrets through to let the harness repo commit, and that is a real leak.
set -uo pipefail

HOOK="$(dirname "$0")/../../home-manager/git-hooks/commit-msg"
for v in CRED_RE PERSONAL_RE MSG_CRED_RE MSG_PERSONAL_RE; do
  lines="$(grep -E "^$v\+?=" "$HOOK")"
  [ -n "$lines" ] || { echo "FAIL no $v in $HOOK"; exit 1; }
  eval "$lines"
done

fail=0
check() { # $1=regex $2=expect(catch|clean) $3=string
  if printf '%s' "$3" | grep -qEi "$1"; then got=catch; else got=clean; fi
  if [ "$got" = "$2" ]; then
    printf 'ok    %-6s %s\n' "$got" "$3"
  else
    printf 'FAIL  wanted %s got %s : %s\n' "$2" "$got" "$3"; fail=1
  fi
}

echo "== CRED_RE: must CATCH every secret shape =="
check "$CRED_RE" catch 'ghp_16CharsAndMoreABCDEFGHIJ0123456789'
check "$CRED_RE" catch 'AGE-SECRET-KEY-1QQQQQQQQQQ'
check "$CRED_RE" catch '-----BEGIN OPENSSH PRIVATE KEY-----'
check "$CRED_RE" catch 'sk-abcdefghijklmnopqrstuvwx'

echo "== CRED_RE: must NOT claim personal data (it blocks in private repos) =="
check "$CRED_RE" clean 'base salary 6.6M IDR per month'
check "$CRED_RE" clean 'MB-500 expires 2026-12-09'

echo "== PERSONAL_RE: must CATCH real values =="
check "$PERSONAL_RE" catch 'base salary 6.6M IDR per month'
check "$PERSONAL_RE" catch 'birthday 1998-04-12'
check "$PERSONAL_RE" catch 'prescribed sertraline, therapist weekly'
check "$PERSONAL_RE" catch 'address: Jalan Kebon'
check "$PERSONAL_RE" catch 'k = "hidayattaufiqur@gmail.com"'
check "$PERSONAL_RE" catch 'MB-500 expires 2026-12-09'

echo "== PERSONAL_RE: must stay CLEAN on ordinary engineering prose =="
check "$PERSONAL_RE" clean '# installs. Two defects this pins down (diagnosed 2026-11-30):'
check "$PERSONAL_RE" clean '# the gate blocks birthdays and salary figures by shape'
check "$PERSONAL_RE" clean '# separate message patterns for the therapy of it'
check "$PERSONAL_RE" clean 'services.openssh.enable = true;'

echo "== MSG_CRED_RE: must CATCH =="
check "$MSG_CRED_RE" catch 'chore: rotate ghp_16CharsAndMoreABCDEFGHIJ0123456789'

echo "== MSG_PERSONAL_RE: must CATCH =="
check "$MSG_PERSONAL_RE" catch 'chore: base salary 6.6M'
check "$MSG_PERSONAL_RE" catch 'chore: birthday 12-04'
check "$MSG_PERSONAL_RE" catch 'chore: touch me.yaml'

echo "== MSG_PERSONAL_RE: must stay CLEAN (describes mechanism, the house style) =="
check "$MSG_PERSONAL_RE" clean 'feat(git): gate commits against personal data and essay messages'
check "$MSG_PERSONAL_RE" clean 'docs(soul): record the commit gate in the always-loaded slot'

# ── the life-narrative class ────────────────────────────────────────────────
# These patterns name events in the operator's own life, so they are NOT in this
# repo: the pattern would be the disclosure. They are appended to PERSONAL_RE at
# runtime from $HERMES_HOME/context/gate-patterns.txt.
#
# Two assertions, both necessary:
#   1. the phrases are ABSENT from the tracked hook sources (or the repo is
#      publishing them again and the whole exercise was pointless);
#   2. with the runtime file present, the composed pattern still CATCHES them —
#      a gate that stopped enforcing them while reporting a clean review is
#      worse than no gate, because it is trusted.
echo "== life patterns: absent from the repo, enforced from runtime =="
for _p in 'career setback' 'a silent period'; do
  if grep -rqF "$_p" "$(dirname "$HOOK")" "$(dirname "$0")/pre-commit" 2>/dev/null; then
    printf 'FAIL  "%s" is still in the tracked hook sources\n' "$_p"; fail=1
  else
    printf 'ok    absent from repo  %s\n' "$_p"
  fi
done

LIFE_RE_FILE="${HERMES_HOME:-/var/lib/hermes/.hermes}/context/gate-patterns.txt"
if [ -r "$LIFE_RE_FILE" ]; then
  COMPOSED="$PERSONAL_RE"
  while IFS= read -r _frag; do
    case "$_frag" in ''|'#'*) continue ;; esac
    COMPOSED+="|$_frag"
  done < "$LIFE_RE_FILE"
  check "$COMPOSED" catch 'career setback my job'
  check "$COMPOSED" catch 'a silent period for weeks'
  check "$COMPOSED" clean 'ordinary prose about jobs and dark mode'
else
  printf 'ok    (skip) %s absent — loader warns at commit time\n' "$LIFE_RE_FILE"
fi

echo
[ "$fail" -eq 0 ] && echo "ALL PASS" || { echo "FAILURES ABOVE"; exit 1; }
