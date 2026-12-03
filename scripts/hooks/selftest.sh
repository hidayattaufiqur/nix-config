#!/usr/bin/env bash
# Pattern self-check. Kept in the tree so a pattern edit is verified, not assumed.
# Run: bash scripts/hooks/selftest.sh
set -uo pipefail

HOOK="$(dirname "$0")/../../home-manager/git-hooks/commit-msg"
eval "$(grep -E '^CONTENT_RE' "$HOOK")"
eval "$(grep -E '^MSG_RE' "$HOOK")"

fail=0
check() { # $1=regex $2=expect(catch|clean) $3=string
  if printf '%s' "$3" | grep -qEi "$1"; then got=catch; else got=clean; fi
  if [ "$got" = "$2" ]; then
    printf 'ok    %-6s %s\n' "$got" "$3"
  else
    printf 'FAIL  wanted %s got %s : %s\n' "$2" "$got" "$3"; fail=1
  fi
}

echo "== CONTENT_RE: must CATCH real values =="
check "$CONTENT_RE" catch 'base salary 6.6M IDR per month'
check "$CONTENT_RE" catch 'birthday 1998-04-12'
check "$CONTENT_RE" catch 'prescribed sertraline, therapist weekly'
check "$CONTENT_RE" catch 'address: Jalan Kebon'
check "$CONTENT_RE" catch 'k = "hidayattaufiqur@gmail.com"'
check "$CONTENT_RE" catch 'MB-500 expires 2026-12-09'
check "$CONTENT_RE" catch 'ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaa'
check "$CONTENT_RE" catch 'AGE-SECRET-KEY-1QQQQQQQQQQ'

echo "== CONTENT_RE: must stay CLEAN on ordinary engineering prose =="
check "$CONTENT_RE" clean '# installs. Two defects this pins down (diagnosed 2026-11-30):'
check "$CONTENT_RE" clean '# the gate blocks birthdays and salary figures by shape'
check "$CONTENT_RE" clean '# separate message patterns for the therapy of it'
check "$CONTENT_RE" clean 'services.openssh.enable = true;'

echo "== MSG_RE: must CATCH =="
check "$MSG_RE" catch 'chore: base salary 6.6M'
check "$MSG_RE" catch 'chore: birthday 12-04'
check "$MSG_RE" catch 'chore: touch me.yaml'

echo "== MSG_RE: must stay CLEAN (describes mechanism, the house style) =="
check "$MSG_RE" clean 'feat(git): gate commits against personal data and essay messages'
check "$MSG_RE" clean 'docs(soul): record the commit gate in the always-loaded slot'

echo
[ "$fail" -eq 0 ] && echo "ALL PASS" || { echo "FAILURES ABOVE"; exit 1; }
