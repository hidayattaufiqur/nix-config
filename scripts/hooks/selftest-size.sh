#!/usr/bin/env bash
# Size self-check for the commit gate. The defect this pins down: a staged diff
# large enough to exceed MAX_ARG_STRLEN used to reach the classifier via argv/env
# and die with "Argument list too long", which read as a janus failure. Truncating
# the payload "fixed" the crash by exempting the tail from review.
#
# Asserts, on a scratch repo with a 500 KB staged diff:
#   1. no "Argument list too long" anywhere in the run
#   2. a verdict is produced (ALLOW when nothing is wrong)
#   3. every chunk reaches the reviewer — the count matches the diff size
#   4. a known-bad fixture in the LAST chunk still blocks
#
# Run: bash scripts/hooks/selftest-size.sh
set -uo pipefail

HOOK="$(cd "$(dirname "$0")" && pwd)/../../home-manager/git-hooks/commit-msg"
[ -f "$HOOK" ] || { echo "FAIL no hook at $HOOK"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Stub hermes: records the prompt it was given and answers ALLOW unless the
# prompt actually contains the bad fixture. That makes "blocked" proof the tail
# of the diff reached a reviewer, not just that a stub was told to say BLOCK.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/hermes" <<'STUB'
#!/usr/bin/env bash
prompt="${@: -1}"
n=$(ls "$STUB_DIR"/prompt.* 2>/dev/null | wc -l)
printf '%s' "$prompt" > "$STUB_DIR/prompt.$n"
case "$prompt" in
  *"Rue de Test"*) printf 'BLOCK: home address in a late diff slice\n' ;;
  *)               printf 'ALLOW\n' ;;
esac
STUB
chmod +x "$TMP/bin/hermes"
export STUB_DIR="$TMP"

fail=0
ok()   { printf 'ok    %s\n' "$1"; }
bad()  { printf 'FAIL  %s\n' "$1"; fail=1; }

mk_repo() { # $1 = dir, $2 = bytes of junk to stage
  mkdir -p "$1" && cd "$1" || exit 1
  git init -q .
  git config core.hooksPath "$(dirname "$HOOK")"
  git config user.email t@example.invalid
  git config user.name t
  printf 'seed\n' > seed.txt
  git add seed.txt && git commit -q --no-verify -m "seed: repo"
  # Filler must not accidentally match a credential shape, or the regex tier
  # blocks first and the size path never runs. Words only. ~1 KB per file.
  local n=$(( $2 / 1000 )) i
  for i in $(seq 1 "$n"); do
    { printf 'file %s\n' "$i"
      for _ in $(seq 1 20); do printf 'ordinary filler line for the bulk import fixture %s\n' "$i"; done
    } > "f$i.txt"
  done
  git add .
  n_last=$(( $2 / 1000 ))
}

run_commit() { # $1 = msg
  # FORCE agent review. The real jev classifier scores these fixtures clean and
  # would exit before janus — and janus is the tier with the argv ceiling. An
  # escalate-low of 0 with block thresholds above 1 keeps jev "undecided" so the
  # size path actually runs, while jev still supplies real scores to the prompt.
  PATH="$TMP/bin:$PATH" XDG_CACHE_HOME="$TMP/cache" \
    JANUS_GATE_ESCALATE_LOW=0 \
    JANUS_GATE_PII_THRESHOLD=2 JANUS_GATE_SECRET_THRESHOLD=2 \
    JANUS_GATE_JEV_TIMEOUT=20 JANUS_GATE_TIMEOUT=20 \
    git commit -m "$1" 2>&1
}

echo "== 500 KB diff: must review, not die on argument size =="
mk_repo "$TMP/clean" 500000
size=$(git diff --cached --no-color | wc -c)
out=$(run_commit "chore: bulk fixture import")
[ "$size" -gt 450000 ] && ok "staged diff is ${size} bytes" || bad "diff too small to test: $size"

if printf '%s' "$out" | grep -q 'Argument list too long'; then
  bad "'Argument list too long' appeared"
  printf '%s\n' "$out" | sed 's/^/      /'
else
  ok "no 'Argument list too long'"
fi

printf '%s' "$out" | grep -q '^\[master' && ok "commit allowed" \
  || { bad "commit not allowed"; printf '%s\n' "$out" | tail -5 | sed 's/^/      /'; }

n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
# $size was captured BEFORE the commit; re-reading it here returns 0 because the
# index is empty by now. The `-ge 7` this replaced was hardcoded partly because
# of that, and a hardcoded floor passes just as happily when half the diff was
# dropped. Derive from the hook's own CHUNK_BYTES: expect within one slice.
chunk="$(grep -oE 'JANUS_GATE_CHUNK_BYTES:-[0-9]+' "$HOOK" | grep -oE '[0-9]+$')"; chunk="${chunk:-48000}"
want=$(( size / chunk ))
[ "$n" -ge $(( want > 1 ? want - 1 : 1 )) ] && ok "reviewed in $n agent calls for ${size}B at ${chunk}B/slice (expect ~$want)" \
  || bad "only $n reviewer calls for ${size}B at ${chunk}B/slice (expect ~$want) — tail is unreviewed"

# The tail of the diff must actually reach a reviewer, not just the head. The
# highest-numbered fixture only appears at the end of git's diff order, so if it
# reaches a prompt the whole diff was covered.
max_seen="$(cat "$TMP"/prompt.* 2>/dev/null | grep -oE 'f[0-9]+\.txt' | tr -dc '0-9\n' | sort -n | tail -1)"
[ "${max_seen:-0}" -ge "$n_last" ] && ok "diff reviewed to the end (saw f$max_seen)" \
  || bad "only reached f${max_seen:-none} of f$n_last — tail is unreviewed"

echo "== 500 KB diff with a bad fixture at the END: must block =="
rm -f "$TMP"/prompt.*
mk_repo "$TMP/bad" 500000
last="$(ls -1 f*.txt | sort -V | tail -1)"
printf 'contact line\nhome address 12 Rue de Test\n' >> "$last"
git add "$last"
out=$(run_commit "chore: bulk fixture import")
printf '%s' "$out" | grep -q 'janus blocked this commit' && ok "blocked the oversize bad fixture" \
  || { bad "did not block"; printf '%s\n' "$out" | tail -5 | sed 's/^/      /'; }
printf '%s' "$out" | grep -q 'Argument list too long' && bad "'Argument list too long' appeared"

echo "== a single 200 KB line: still reviewed, not rejected on size =="
rm -f "$TMP"/prompt.*
mk_repo "$TMP/oneline" 0
head -c 200000 /dev/zero | tr '\0' 'x' > huge.txt
git add huge.txt
out=$(run_commit "chore: one huge line")
printf '%s' "$out" | grep -q 'Argument list too long' && bad "'Argument list too long' appeared on a long line"
printf '%s' "$out" | grep -q '^\[master' && ok "reviewed a 200 KB single line" \
  || { bad "did not review a 200 KB single line"; printf '%s\n' "$out" | tail -5 | sed 's/^/      /'; }

echo "== 500 KB diff with 1500 long paths: the file list cannot blow argv =="
# The file list is unbounded too. Appending it to every slice put a 190 KB path
# list in the same argv value as a 90 KB slice — still E2BIG, and the earlier
# selftest never staged enough paths to see it.
rm -f "$TMP"/prompt.*
rm -rf "$TMP/paths"
mkdir -p "$TMP/paths" && cd "$TMP/paths" || exit 1
git init -q . && git config user.email t@example.invalid && git config user.name t
git config core.hooksPath "$(dirname "$HOOK")"
printf 'seed\n' > seed.txt && git add seed.txt && git commit -q --no-verify -m "seed: repo"
deep="skills/very/deeply/nested/directory/structure/for/testing"
mkdir -p "$deep"
# Empty files on purpose: the fixture needs a big NAME list, not a big diff, and
# the slice budget below the cap must still cover it.
for i in $(seq 1 1500); do
  : > "$deep/skill-file-with-a-long-descriptive-name-$i.md"
done
git add .
names_bytes=$(git diff --cached --name-only | wc -c)
# Capture LAST before committing: after a successful commit the index is empty.
last_path="$(git diff --cached --name-only | tail -1)"
out=$(run_commit "chore: bulk fixture import")
[ "$names_bytes" -gt 131072 ] && ok "file list alone is ${names_bytes} bytes" \
  || bad "file list too small to test: $names_bytes"
printf '%s' "$out" | grep -q 'Argument list too long' && bad "'Argument list too long' appeared on a big file list"
# here-string, not a pipe: `printf ... | grep -q` under pipefail dies of SIGPIPE
# (rc=141) as soon as the output outgrows the pipe buffer, so `&& ok` never runs
# and a PASSING hook reads as a failure. Bit this test once already.
grep -q '^\[master' <<<"$out" && ok "allowed with a ${names_bytes}-byte file list" \
  || { bad "did not allow a big-file-list commit"; printf '%s\n' "$out" | tail -6 | sed 's/^/      /'; }
# And the list must still be reviewed somewhere, not silently dropped. The last
# entry of `--name-only` is NOT the highest fixture number: git sorts paths
# lexicographically, so name-999.md outranks name-1500.md. Assert on the actual
# final path rather than a number, or this passes for the wrong reason.
# Same pipefail trap as above: `cat ... | grep -q` SIGPIPEs on a big list. grep
# takes the file list directly, so there is no pipe to break.
if [ -z "$last_path" ] || ! grep -qF -- "$last_path" "$TMP"/prompt.* 2>/dev/null; then
  bad "file list never reached a reviewer (last path: ${last_path:-none})"
else
  ok "the last path in the list reached a reviewer"
fi

echo
[ "$fail" -eq 0 ] && echo "ALL OK" || echo "FAILURES ABOVE"
exit "$fail"
