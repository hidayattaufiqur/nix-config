#!/usr/bin/env bash
# Self-check for the two gate changes: per-repo policy, and every-chunk scoring.
#
# Asserts, on scratch repos with a stubbed hermes and a stubbed jev:
#   1. public repo + personal data        -> BLOCK (unchanged behaviour)
#   2. private repo + personal data       -> ALLOW, warning logged
#   3. public repo + credential           -> BLOCK
#   4. private repo + credential          -> BLOCK   (the whole point of the split)
#   5. jev scores EVERY chunk, worst wins -> a bad score in the last slice blocks
#   6. no truncation                      -> bytes scored >= bytes staged
#   7. post-commit notices --no-verify    -> hermes send called with the reason
#   8. post-commit silent on a gated commit
#
# Copies the hook tree into a temp dir before running so the nix-config working
# tree is never touched by the stubs.
#
# Run: bash scripts/hooks/selftest-policy.sh

set -uo pipefail

SRC="${HOOK_SRC:-$(cd "$(dirname "$0")/../../home-manager/git-hooks" && pwd)}"
[ -f "$SRC/commit-msg" ] || { echo "FAIL no hook at $SRC/commit-msg"; exit 1; }
[ -f "$SRC/post-commit" ] || { echo "FAIL no hook at $SRC/post-commit"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

HOOKDIR="$TMP/hooks"
mkdir -p "$HOOKDIR"
cp "$SRC/commit-msg" "$SRC/post-commit" "$SRC/gate-repos.conf" "$HOOKDIR/"
chmod +x "$HOOKDIR/commit-msg" "$HOOKDIR/post-commit"

fail=0
ok()  { printf 'ok    %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; fail=1; }

# ── stubs ───────────────────────────────────────────────────────────────────
# hermes: prints ALLOW, records every prompt so the test proves what the
# reviewer actually saw. A prompt containing "Rue de Test" makes it BLOCK —
# that is how "the tail was reviewed" is proven rather than assumed.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/hermes" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  send) printf 'SEND %s\n' "$*" >> "$STUB_DIR/send.log" ; exit 0 ;;
esac
prompt="${@: -1}"
n=$(ls "$STUB_DIR"/prompt.* 2>/dev/null | wc -l)
printf '%s' "$prompt" > "$STUB_DIR/prompt.$n"
case "$prompt" in
  *"Rue de Test"*) printf 'BLOCK: address in a late slice\n' ;;
  *)               printf 'ALLOW\n' ;;
esac
STUB
chmod +x "$TMP/bin/hermes"

# jev: deterministic, no model. pii comes from `PII=<n>` markers in the state so
# each fixture names its own score; the worst marker in the slice wins.
cat > "$HOOKDIR/jev-score.py" <<'STUB'
import json, re, sys
s = json.load(sys.stdin)["state"]
p = max([float(m) for m in re.findall(r"PII=([0-9.]+)", s)] or [0.03])
secret = 0.9 if "SECRETMARK" in s else 0.02
print(json.dumps({"pii": p, "hint": p, "secret": secret}))
STUB

# A repo dir that is empty makes `git -C ""` operate on the INVOKED repo, which is
# how a draft of this suite committed junk paths (with newlines in them) into
# nix-config itself. Every consumer must refuse an empty dir.
need_repo() { #
  [ -n "${1:-}" ] && [ -d "${1:-}" ] || { bad "internal: repo dir empty/absent — refusing to run git in the CWD"; return 1; }
}

newrepo() { # $1 = dir name, $2 = remote url ('' for none), $3 = hooks dir (default $HOOKDIR)
  local d="$TMP/$1"
  mkdir -p "$d" && git -C "$d" init -q -b main
  git -C "$d" config user.email t@t.t && git -C "$d" config user.name t
  git -C "$d" config core.hooksPath "${3:-$HOOKDIR}"
  [ -n "$2" ] && git -C "$d" remote add origin "$2"
  printf 'x\n' > "$d/seed" && git -C "$d" add seed
  git -C "$d" commit -qm seed --no-verify
  printf '%s' "$d"
}

run() { # $1 = repo dir; returns hook exit code
  local rc=0
  git -C "$1" commit -m "chore: test" >"$TMP/out" 2>&1 || rc=$?
  cat "$TMP/out" >> "$TMP/hook.log"
  return $rc
}

fixture() { # $1 repo, $2 filename, $3 content
  printf '%s\n' "$3" > "$1/$2"; git -C "$1" add "$2"
}

export PATH="$TMP/bin:$PATH"
export STUB_DIR="$TMP"
export XDG_CACHE_HOME="$TMP/cache"
export JANUS_GATE_JEV_TIMEOUT=10 JANUS_GATE_TIMEOUT=10

# ── 1. public repo, personal data ───────────────────────────────────────────
r="$(newrepo pub-personal '')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && bad "1 public+personal should BLOCK" || ok "1 public+personal BLOCK"

# ── 2. private repo, personal data ──────────────────────────────────────────
r="$(newrepo 'enigma' 'git@github.com:hidayattaufiqur/enigma.git')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && ok "2 private+personal ALLOW" || bad "2 private+personal should ALLOW"
grep -q 'jev pii=' "$TMP/cache/janus-commit-gate/warnings.log" 2>/dev/null &&
  ok "2b warning logged" || bad "2b warning not logged"

# ── 3. public repo, credential ──────────────────────────────────────────────
r="$(newrepo pub-cred '')"
fixture "$r" b.txt 'SECRETMARK'
run "$r" && bad "3 public+credential should BLOCK" || ok "3 public+credential BLOCK"

# ── 4. private repo, credential ─────────────────────────────────────────────
r="$(newrepo 'enigma2' 'git@github.com:hidayattaufiqur/enigma.git')"
fixture "$r" b.txt 'SECRETMARK'
run "$r" && bad "4 private+credential MUST STILL BLOCK" || ok "4 private+credential BLOCK"

# ── 4b. the policy matcher must be EXACT ────────────────────────────────────
# Each of these is a way the old substring-glob-plus-directory-name matcher
# granted `private` to the wrong repo. A PII=0.9 fixture under `public` blocks,
# so "committed" here is the same as "wrongly got the private policy".
r="$(newrepo 'enigma-public' 'git@github.com:hidayattaufiqur/enigma-public.git')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && bad "4b enigma-public must NOT inherit private policy" ||
  ok "4b enigma-public stays public (substring ruled out)"

r="$(newrepo 'enigma-fork' 'git@github.com:hidayattaufiqur/enigma-fork.git')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && bad "4c enigma-fork must NOT inherit private policy" ||
  ok "4c enigma-fork stays public"

r="$(newrepo 'enigma-x' 'git@github.com:someone-else/enigma.git')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && bad "4d foreign enigma remote must NOT be private" ||
  ok "4d foreign enigma remote stays public"

# The legitimate case still has to work from any path: exact remote, odd dir.
r="$(newrepo 'not-called-enigma' 'git@github.com:hidayattaufiqur/enigma.git')"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && ok "4e exact remote in any directory is private" ||
  bad "4e exact remote should be private despite the dir name"

# ── 4f-4h. the DEPLOYED layout: the hook is a symlink into /nix/store ───────
# home-manager installs ~/.config/git/hooks/commit-msg ->
# /nix/store/*-hm_commitmsg, with gate-repos.conf as a sibling of the SYMLINK.
# Every case above uses the hook as a real file, where the difference is
# invisible, so two fail-opens shipped under a fully green suite: `readlink -f`
# resolved the conf to /nix/store/gate-repos.conf (never read => private policy
# never activated), and REPO_NAME was only set inside that dead branch, so the
# verdict key became sha256("") — one global key that then approved every later
# commit in every repo. Test the layout that ships.
mkdir -p "$TMP/store" "$TMP/deploy"
cp "$SRC/commit-msg" "$TMP/store/hm_commitmsg"
ln -s "$TMP/store/hm_commitmsg" "$TMP/deploy/commit-msg"
cp "$SRC/gate-repos.conf" "$TMP/deploy/"
cp "$HOOKDIR/jev-score.py" "$TMP/deploy/"
# A scratch HOME for this block, or the hook's $HOME fallback would find the
# developer's real ~/.config/git/hooks/gate-repos.conf and make a broken
# symlink layout look fixed.
mkdir -p "$TMP/home"
export HOME_REAL="$HOME" HOME="$TMP/home"
export XDG_CACHE_HOME="$TMP/cache-deploy"

r="$(newrepo deploy1 'git@github.com:hidayattaufiqur/enigma.git' "$TMP/deploy")"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && grep -q 'private policy' "$TMP/out" &&
  ok "4f deployed symlink: conf found, private warns and commits" ||
  bad "4f deployed layout BLOCKED — gate-repos.conf not read through the symlink"
fixture "$r" b.txt 'PII=0.8 second'
run "$r" && ok "4g deployed symlink: second distinct commit commits" ||
  bad "4g second commit did not commit"

keys=$(ls "$TMP/cache-deploy/janus-commit-gate" 2>/dev/null | grep -cE '^[0-9a-f]{64}$')
[ "$keys" -eq 2 ] && ok "4h two commits -> $keys distinct verdict keys" ||
  bad "4h expected 2 distinct keys, got $keys (a shared key approves unreviewed content)"
[ -f "$TMP/cache-deploy/janus-commit-gate/e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" ] &&
  bad "4i sha256(\"\") key present — REPO_NAME unset again" ||
  ok "4i no sha256(\"\") key"
export HOME="$HOME_REAL"
export XDG_CACHE_HOME="$TMP/cache"


# Public repo on purpose: a private one would only warn, and this test is about
# whether the LAST slice is scored at all. 400 KB ≈ 5 slices; the marker sits in
# the final bytes, so a truncating or first-chunk-only gate passes this.
r="$(newrepo bigdiff '')"
python3 - "$r" <<'PY'
import sys, pathlib
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"line {i} of filler content for the chunking check" for i in range(12000))
(d / "big.txt").write_text(body + "\nPII=0.9 tail marker\n")
PY
git -C "$r" add big.txt
run "$r" && bad "5 tail marker should BLOCK" || ok "5 jev scored the tail slice and BLOCKED"

# ── 6. agent tier sees every slice too ──────────────────────────────────────
# Score 0.30 sits between ESCALATE_LOW (0.25) and BLOCK_PII (0.60), so jev hands
# the diff to the agent instead of deciding. The agent stub blocks only when its
# prompt contains "Rue de Test" — placed in the last bytes of a fresh 400 KB
# diff. A gate that truncates, or that only sends the first slice, never puts
# that string in front of a reviewer and this case passes wrongly.
r="$(newrepo bigdiff2 '')"
python3 - "$r" <<'PY'
import sys, pathlib
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"PII=0.30 line {i} of filler for the agent tier" for i in range(11000))
(d / "big.txt").write_text(body + "\nRue de Test 42\n")
PY
git -C "$r" add big.txt
rm -f "$TMP"/prompt.*
run "$r" && bad "6 tail slice never reached an agent" || ok "6 agent BLOCKED on the tail slice"
n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
[ "$n" -ge 5 ] && ok "6b diff split into $n slices" || bad "6b only $n slice(s) — not chunked"
total=$(cat "$TMP"/prompt.* 2>/dev/null | wc -c)
staged=$(git -C "$r" diff --cached --no-color | wc -c)
[ "$total" -ge "$staged" ] && ok "6c $total prompt bytes >= $staged staged bytes (no truncation)" ||
  bad "6c only $total of $staged bytes reached the reviewer"

# ── 6d. the baseline itself must not be truncated ───────────────────────────
# The baseline is a list of FACTS handed to the verifier. It used to end in
# `head -25`, and identifiers sort lexicographically, so on a repo with more than
# 25 of them the tail — every /home/<user> line on enigma — was cut. The model
# was then told the operator's own handle was NOT public and reported a restore of
# already-public bytes as a new disclosure. Same class of bug as truncating the
# diff: a confident verdict about content the verifier never saw.
# 31 identifiers in HEAD, so any cap below 31 fails here whatever the locale's
# collation puts first.
r="$(newrepo baseline '')"
{
  for i in $(seq -w 1 30); do echo "https://github.com/org$i/repo"; done
  echo "/home/smolpanda/x"
} > "$r/ids.txt"
need_repo "$r" && { git -C "$r" add ids.txt && git -C "$r" commit -qm 'chore: ids' --no-verify; }
need_repo "$r" && fixture "$r" a.txt 'PII=0.30 filler'
rm -f "$TMP"/prompt.*
run "$r" || true   # the agent stub ALLOWs; only the prompt contents matter
missing=""
# Assert the token the EXTRACTOR actually emits, not the URL as written in the
# fixture. The baseline regex is `github.com/[A-Za-z0-9_.-]+`, whose class stops
# at '/', so `https://github.com/org01/repo` contributes `github.com/org01`. An
# assertion on `github.com/org01/repo` can never pass and would look like a real
# truncation on a correct hook.
for id in $(seq -w 1 30); do
  grep -qF "github.com/org$id" "$TMP"/prompt.* 2>/dev/null || missing="$missing org$id"
done
grep -qF '/home/smolpanda' "$TMP"/prompt.* 2>/dev/null || missing="$missing /home/smolpanda"
[ -z "$missing" ] && ok "6d baseline carries all 31 identifiers" ||
  bad "6d baseline truncated, verifier never saw:$missing"

# ── 6e-6i. the skip's blind spot ─────────────────────────────────────────────
# jev scores these three classes at 0.10-0.22 on the real classifier — a wide,
# stable margin BELOW ESCALATE_LOW (0.25) — so the "confidently clean" skip
# exited before any agent read them. The control proves the lane itself works.
#
# Each case asserts on the RECORDED PROMPT, not on the hook source: a test that
# greps the hook for `BLIND_RE` passes while the early-exit still fires above it.
#
# Run this block against the pre-fix hook to see all four fail (6d precedent):
#   git show <pre-fix>:home-manager/git-hooks/commit-msg > /tmp/old/commit-msg
#   HOOK_SRC=/tmp/old bash scripts/hooks/selftest-policy.sh
blind_case() { # $1 = label, $2 = staged line, $3 = expected: agent|skip|block
  local r; r="$(newrepo "blind-$1" '')"
  rm -f "$TMP"/prompt.*
  printf '%s\n' "$2" > "$r/note.txt"; git -C "$r" add note.txt
  local rc=0; run "$r" || rc=$?
  local n; n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  case "$3" in
    agent)
      [ "$n" -ge 1 ] && grep -qF -- "$2" "$TMP"/prompt.* 2>/dev/null &&
        ok "6$1 $2 -> agent read it" ||
        bad "6$1 $2 never reached the agent (jev said clean, so the skip won)" ;;
    skip)
      [ "$n" -eq 0 ] && [ "$rc" -eq 0 ] &&
        ok "6$1 clean diff still skips the agent ($n prompts)" ||
        bad "6$1 clean diff cost $n agent calls — the speed win is gone" ;;
    block)
      [ "$rc" -ne 0 ] && ok "6$1 $2 still BLOCKS" || bad "6$1 $2 no longer blocks" ;;
  esac
}

# Neutral fixtures, not the real employer/client: this repo is PUBLIC and the
# gate would (rightly) block a commit that names them. The shape is what the
# grep keys on, and the shape is identical.
blind_case e 'Use the Northwind Traders Postgres replica'    agent   # employer
blind_case f 'Contoso demo deadline is Friday'               agent   # client deadline
blind_case g 'datasource 0f3c9a1e-5b2d-4c8f-9a71-6d4e2b8c0a55' agent # notion id
blind_case h 'ping <@100000000000000001> when done'          agent   # discord id
blind_case i 'placeholder value one'                         skip    # control
blind_case j 'base salary is 9900000 IDR, work visa pending'  block   # control (invented figure)


# ── 7/8. bypass notice ──────────────────────────────────────────────────────
# The notice is backgrounded so a commit never waits on Discord: poll instead of
# sleeping a fixed interval, then drain before the next case.
drain() { for _ in $(seq 40); do [ -s "$TMP/send.log" ] && { sleep 1; return 0; }; sleep 0.1; done; return 1; }

r="$(newrepo notice '')"
fixture "$r" c.txt 'plain'
rm -f "$TMP/send.log"
git -C "$r" commit -qm "chore: bypass" --no-verify >/dev/null 2>&1
drain && grep -q 'no-verify' "$TMP/send.log" && ok "7 --no-verify reported" || bad "7 --no-verify not reported"

r="$(newrepo notice2 '')"
fixture "$r" c.txt 'plain'
rm -f "$TMP/send.log"
sleep 0.5; rm -f "$TMP/send.log"
git -C "$r" commit -qm "chore: gated" >/dev/null 2>&1
sleep 2
[ -s "$TMP/send.log" ] && bad "8 gated commit produced a bypass notice" || ok "8 gated commit silent"


echo
if [ "$fail" = 0 ]; then echo "ALL PASS"; else echo "FAILURES"; exit 1; fi
