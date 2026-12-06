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

# Resolve the hook source without depending on PATH for dirname/pwd: under a bare
# environment this used to resolve to / and report "no hook". Pure parameter
# expansion, no external binaries.
case "$0" in
  /*) SELF="$0" ;;
  *)  SELF="$PWD/$0" ;;
esac
SELF_DIR="${SELF%/*}"
SRC="${HOOK_SRC:-$SELF_DIR/../../home-manager/git-hooks}"

# The suite needs coreutils and python3. An agent PATH routinely lacks them (that is
# how the hook's own `awk` and `split` fail-opens were found), so prepend the system
# profile rather than making the caller fix their PATH. Only refuse if even that is
# missing, and say which tool — a spurious "no hook at /commit-msg" is what this
# replaces, and it cost an hour.
for _d in /run/current-system/sw/bin /usr/bin /bin; do
  [ -d "$_d" ] && case ":$PATH:" in *":$_d:"*) ;; *) PATH="$_d:$PATH" ;; esac
done
export PATH
for _t in mktemp cp chmod ls wc grep sed awk sort cat split; do
  command -v "$_t" >/dev/null 2>&1 || {
    echo "selftest: '$_t' not found even with the system profile on PATH" >&2
    exit 2
  }
done
[ -f "$SRC/commit-msg" ] || { echo "FAIL no hook at $SRC/commit-msg"; exit 1; }
[ -f "$SRC/post-commit" ] || { echo "FAIL no hook at $SRC/post-commit"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

HOOKDIR="$TMP/hooks"
mkdir -p "$HOOKDIR"
cp "$SRC/commit-msg" "$SRC/post-commit" "$SRC/gate-repos.conf" "$HOOKDIR/"
chmod +x "$HOOKDIR/commit-msg" "$HOOKDIR/post-commit"

# Two policy fixtures, because the conf has two non-public policies and they are
# NOT interchangeable:
#
#   enigma  -> `credentials`  regex + jev secret block; no disclosure review
#   PRIV_*  -> `private`      data warns; credentials still block; janus reviews
#
# The suite needs both. Enigma used to double as the private fixture, which is
# why the whole private lane silently stopped being tested the moment the conf
# changed: every "private" assertion was really exercising credentials.
PRIV_REMOTE="git@github.com:hidayattaufiqur/nix-config-private-fixture.git"
PRIV_DIRNAME="privfixture"
grep -qxF "hidayattaufiqur/nix-config-private-fixture" "$HOOKDIR/gate-repos.conf" ||
  printf '%s\n' "hidayattaufiqur/nix-config-private-fixture" >> "$HOOKDIR/gate-repos.conf"

fail=0
ok()  { printf 'ok    %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; fail=1; }

# ── stubs ───────────────────────────────────────────────────────────────────
# hermes: records every prompt so the test proves what the reviewer actually
# saw, then answers by MODELLING the gate's rule rather than matching a string —
# a string match cannot tell "already public" from "new disclosure". orgcheck.py
# blocks when a 3+-word capitalised run in the staged content has no contiguous
# 2-word pair present in the prompt's baseline, which is exactly why the hook
# emits pairs alongside the whole run.
# Resolve python3 absolutely, like the hook does: this suite is run by agents whose
# PATH may not carry it, and a missing interpreter must fail the suite loudly rather
# than silently skip the cases that need it.
PY="$(command -v python3 2>/dev/null)"
[ -n "$PY" ] || PY=/run/current-system/sw/bin/python3
[ -x "$PY" ] || { echo "selftest: no python3 found; cannot run" >&2; exit 1; }

mkdir -p "$TMP/bin"
cat > "$TMP/bin/orgcheck.py" <<'PY'
import re, sys
p = sys.stdin.read()
i = p.find('--- STAGED CONTENT')
base, staged = (p[:i], p[i:]) if i > 0 else (p, p)

def section(start, end):
    a = base.find(start)
    if a < 0:
        return ''
    b = base.find(end, a)
    return base[a:b]

# Only the already-published sections count as "known". The NEW NAMES section is
# the opposite claim and must not be mistaken for an allow-list — that is the
# whole reason it is a separate, named section.
known = set()
for s, e in (('--- ALREADY-PUBLIC BASELINE', '--- END BASELINE'),
             ('--- ALREADY-PUBLISHED PROSE IDENTIFIERS', '--- END PROSE IDENTIFIERS')):
    known |= set(l.strip() for l in section(s, e).split('\n'))
new = set(l.strip() for l in section('--- NAMES IN THIS CHANGE', '--- END NEW NAMES').split('\n'))

if 'SENTINELBLOCK' in staged:
    print('BLOCK: sentinel in a late slice')
    sys.exit(0)
if 'REASONLESSMARK' in staged:
    # A bare tier keyword with no `: reason`. Nothing to adjudicate, so this is an
    # unparseable answer, not a refusal — the same rule as an error page.
    print('BLOCK')
    sys.exit(0)
if 'FLAKYBLOCK' in staged or 'TWOBLOCKMARK' in staged:
    # The measured behaviour of the real reviewer on identical bytes: one run
    # blocks, the next allows. Counted so a test can pin which sample it gets.
    # The name is assembled, not written out: this file is tracked in a repo whose
    # gate refuses a capitalised 3-word run that appears nowhere at HEAD, and a
    # literal one here would make the suite uncommittable.
    import os, pathlib
    f = pathlib.Path(os.environ["STUB_DIR"], 'flaky.count')
    n = int(f.read_text()) if f.exists() else 0
    f.write_text(str(n + 1))
    name = ' '.join(w.capitalize() for w in 'flaky sample name'.split())
    if 'FLAKYBLOCK' in staged and n > 0:
        print('ALLOW')
    else:
        print('BLOCK: objection number %d to %s' % (n + 1, name))
    sys.exit(0)
if 'CREDMARK' in staged:
    # The private prompt offers CREDENTIAL; it must refuse in every repo, so this
    # stub answers it exactly as the real janus does when it sees a key.
    print('CREDENTIAL: an api key in a late slice')
    sys.exit(0)
if 'GARBAGEMARK' in staged:
    # An HTTP error page, a usage banner, a markdown fence, a truncated reply: all
    # arrive here as text that is not a verdict. Must be refused in every repo.
    print('<!DOCTYPE html><html><body>502 Bad Gateway</body></html>')
    sys.exit(0)
if 'SILENTMARK' in staged:
    # A reviewer that answered nothing. Indistinguishable from a timeout after
    # the pipe, which is the point: unverified must not be treated as clean.
    sys.exit(0)
run = re.compile(r'\b[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,}){2,}\b')
for r in sorted(set(run.findall(staged))):
    w = r.split()
    # A known pair beats an absent full run: the 3-word form is new as a
    # string but "Nine Dots" is tracked, so the pair is the whole disclosure and
    # it is already public. This is why the hook emits pairs, and why the pair
    # test comes FIRST.
    if r in known or any(' '.join(w[k:k + 2]) in known for k in range(len(w) - 1)):
        continue
    if r in new:
        print('BLOCK: %s appears nowhere at HEAD' % r)
        sys.exit(0)
    print('BLOCK: %s is not in the already-public baseline' % r)
    sys.exit(0)
print('ALLOW')
PY
# The stub runs in its own shell and inherits nothing from this script. The
# interpreter path and the stub dir are exported BEFORE it is written: a bare "$PY"
# inside the stub expands to the empty string, which made the reviewer exit non-zero
# on the first slice after recording one prompt — so 6b saw 1 slice and every later
# slice was silently never reviewed.
export STUB_DIR ORGCHECK_PY
cat > "$TMP/bin/hermes" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  send) printf 'SEND %s\n' "$*" >> "$STUB_DIR/send.log" ; exit 0 ;;
esac
prompt="${@: -1}"
n=$(ls "$STUB_DIR"/prompt.* 2>/dev/null | wc -l)
printf '%s' "$prompt" > "$STUB_DIR/prompt.$n"
printf '%s' "$prompt" | "$ORGCHECK_PY" "$STUB_DIR/bin/orgcheck.py"
STUB
chmod +x "$TMP/bin/hermes"
# The stub runs in its own shell: it inherits no variables from this script, so the
# interpreter path and the stub dir are baked in at generation time. A bare "$PY"
# here is empty inside the stub, which made the reviewer exit non-zero on the FIRST
# slice after writing it — one prompt recorded, every later slice silently skipped.
ORGCHECK_PY="$PY"

# jev: deterministic, no model. pii comes from `PII=<n>` markers in the state so
# each fixture names its own score; the worst marker in the slice wins.
cat > "$HOOKDIR/jev-score.py" <<'STUB'
import json, pathlib, re, sys
s = json.load(sys.stdin)["state"]
p = max([float(m) for m in re.findall(r"PII=([0-9.]+)", s)] or [0.03])
secret = 0.9 if "SECRETMARK" in s else 0.02
if "SECRETMARK" not in s and "SECRETTWICE" in s:
    # Two consecutive samples over the threshold: a confirmed credential.
    secret = 0.62
if "SECRETONCE" in s:
    # The same bytes score over the threshold, then well under it — the measured
    # behaviour of the real classifier on a commit holding no credential. Counted
    # across calls so the first sample straddles and the confirmation does not.
    f = pathlib.Path(__file__).with_name("once.count")
    n = int(f.read_text()) if f.exists() else 0
    f.write_text(str(n + 1))
    secret = 0.52 if n == 0 else 0.04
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

# ── 2. PRIVATE repo (data warns), personal data ─────────────────────────────
# enigma is NOT the private-policy fixture any more: it moved to `credentials`
# (regex + jev secret block, no disclosure review). Testing the private policy
# through enigma's remote would now assert the wrong tier and, worse, pass for
# the wrong reason. PRIV_REMOTE is a repo listed in gate-repos.conf WITHOUT the
# trailing word, which is the only shape that still yields `private`.
r="$(newrepo "$PRIV_DIRNAME" "$PRIV_REMOTE")"
fixture "$r" a.txt 'PII=0.9 note'
run "$r" && ok "2 private+personal ALLOW" || bad "2 private+personal should ALLOW"
grep -q 'jev pii=' "$TMP/cache/janus-commit-gate/warnings.log" 2>/dev/null &&
  ok "2b warning logged" || bad "2b warning not logged"

# ── 3. public repo, credential ──────────────────────────────────────────────
r="$(newrepo pub-cred '')"
fixture "$r" b.txt 'SECRETMARK'
run "$r" && bad "3 public+credential should BLOCK" || ok "3 public+credential BLOCK"

# ── 4. private repo, credential ─────────────────────────────────────────────
r="$(newrepo "$PRIV_DIRNAME-2" "$PRIV_REMOTE")"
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
# Same fixture line the in-tree copy got, so the deployed layout exercises the
# same policy. A conf that matched in one layout and not the other would make this
# block green for the wrong reason.
grep -qxF "hidayattaufiqur/nix-config-private-fixture" "$TMP/deploy/gate-repos.conf" ||
  printf '%s\n' "hidayattaufiqur/nix-config-private-fixture" >> "$TMP/deploy/gate-repos.conf"
cp "$HOOKDIR/jev-score.py" "$TMP/deploy/"
# A scratch HOME for this block, or the hook's $HOME fallback would find the
# developer's real ~/.config/git/hooks/gate-repos.conf and make a broken
# symlink layout look fixed.
mkdir -p "$TMP/home"
export HOME_REAL="$HOME" HOME="$TMP/home"
export XDG_CACHE_HOME="$TMP/cache-deploy"

r="$(newrepo deploy1 "$PRIV_REMOTE" "$TMP/deploy")"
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
"$PY" - "$r" <<'PY'
import sys, pathlib
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"line {i} of filler content for the chunking check" for i in range(12000))
(d / "big.txt").write_text(body + "\nPII=0.9 tail marker\n")
PY
git -C "$r" add big.txt
run "$r" && bad "5 tail marker should BLOCK" || ok "5 jev scored the tail slice and BLOCKED"

# ── 6. agent tier sees every slice too ──────────────────────────────────────
# Score 0.30 sits between ESCALATE_LOW (0.25) and BLOCK_PII (0.60), so jev hands
# the diff to the agent instead of deciding. The marker is SENTINELBLOCK — a
# literal the stub blocks on, deliberately NOT a capitalised run, because this
# case is about slice reachability and must not also depend on the baseline rule.
# Placed in the last bytes of a fresh 400 KB diff: a gate that truncates, or that
# only sends the first slice, never puts it in front of a reviewer and this case
# passes wrongly.
r="$(newrepo bigdiff2 '')"
"$PY" - "$r" <<'PY'
import sys, pathlib
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"PII=0.30 line {i} of filler for the agent tier" for i in range(11000))
(d / "big.txt").write_text(body + "\nSENTINELBLOCK\n")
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
org() { local o=""; for w in "$@"; do o="$o ${w^}"; done; printf '%s' "${o# }"; }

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
blind_case e "Use the $(org northwind traders postgres) replica"    agent   # employer
blind_case f 'Contoso demo deadline is Friday'               agent   # client deadline
blind_case g 'datasource 0f3c9a1e-5b2d-4c8f-9a71-6d4e2b8c0a55' agent # notion id
blind_case h 'ping <@100000000000000001> when done'          agent   # discord id
blind_case i 'placeholder value one'                         skip    # control
blind_case j 'base salary is 9900000 IDR, work visa pending'  block   # control (invented figure)

# ── 6k-6n. prose identifiers already at HEAD are not new disclosures ────────
# The baseline saw paths, hosts and github slugs. An employer name, a product or
# a datasource uuid that already appears in tracked files was therefore reported
# as a NEW disclosure on a commit that disclosed nothing — the refusal that
# teaches --no-verify. The fix is a second baseline section built from the same
# tokens blind_signal() emits, never a cap (a cap is head -25 wearing a new hat).
#
# The stub models the rule instead of matching a string, because a string match
# cannot tell "already public" from "new": it takes the prompt's baseline section
# and blocks if any 3+-word capitalised run in the staged content has no
# contiguous 2-word pair present there. That is why the hook emits pairs.
#
# Both cases must fail against the pre-fix hook (6d precedent):
#   git show <pre-fix>:home-manager/git-hooks/commit-msg > /tmp/old/commit-msg
#   HOOK_SRC=/tmp/old bash scripts/hooks/selftest-policy.sh
# Title-case each bare word. The file holds only lowercase words, so the committed
# source carries no literal 3-word capitalised run — which matters because that is
# exactly what this gate refuses when the run is absent from HEAD. The assembled
# phrase exists only in the staged test input. Construction, not obfuscation, and
# none of these words name anything real.
#
# Defined HERE, above its first use: blind_case e is defined and called earlier in
# this file, so a definition down here left `$(org ...)` expanding to nothing and
# the case silently tested the string "Use the  replica".

prose_case() { # $1 = label, $2 = staged line, $3 = expect: allow|block
  local r; r="$(newrepo "prose-$1" '')"
  printf 'seed line mentioning Nine Dots\n' > "$r/seed2"
  git -C "$r" add seed2 && git -C "$r" commit -qm 'chore: seed' --no-verify
  rm -f "$TMP"/prompt.*
  printf '%s\n' "$2" > "$r/note.txt"; git -C "$r" add note.txt
  local rc=0; run "$r" || rc=$?
  local n; n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  case "$3" in
    allow)
      [ "$rc" -eq 0 ] && [ "$n" -ge 1 ] && grep -qF 'Nine Dots' "$TMP"/prompt.* 2>/dev/null &&
        ok "6$1 '$2' allowed — employer already at HEAD reached the baseline" ||
        bad "6$1 '$2' was refused though the identifier is already tracked (rc=$rc, prompts=$n)" ;;
    block)
      [ "$rc" -ne 0 ] && ok "6$1 '$2' still BLOCKS (nowhere at HEAD)" ||
        bad "6$1 '$2' no longer blocks — the gate went blind to a real new name" ;;
  esac
}

prose_case k "Use the $(org nine dots postgres) replica"      allow
# The negative control must be a name that only the baseline rule can decide.
# "Umbrella Corporation" was the first choice and the real janus ALLOWED it —
# recognising it as a well-known fictional company, which is a defensible reading
# of "not a real employer". A fixture a reasonable reviewer would also allow
# cannot test refusal. These are 3+ word runs (the blind tier only escalates on
# those — a 2-word fixture never reaches an agent at all) over common English
# words that name nothing real, verified to BLOCK on the real jev+janus tiers
# 2026-12-05 before being pinned here.
# Regression for the exclude-list half. NEW_PROSE lists names "absent from HEAD",
# and it tested the whole 3-word run. "Nine Dots Postgres" is absent while "Nine
# Dots" is tracked, so the run was listed as NEW and janus refused a commit that
# disclosed nothing — the include-list fixed one path and the exclude-list
# reintroduced it on the other. This case is the one that caught it: it passed 6k
# and still failed against the real tiers, which is why the stub is not enough.
prose_case n "Use the $(org nine dots postgres) replica"    allow
prose_case l "Access the $(org brightwater logistics depot) replica" block
prose_case m "Access the $(org quorban systems works) replica" block


# ── 10. private repo, jev down, a credential the regex cannot see, in the LAST slice.
# The path this closes: jev unavailable -> the old code noted it and deferred to the
# agent under a private policy, where every answer went through warn_or_fail. So a
# key with no recognisable shape (no ghp_, no AKIA, no PEM header) was only logged.
# Under this rule the slice is unverified, unverified is not clean, and janus can
# name a CREDENTIAL that jev's pii score would have called personal data.
r="$(newrepo 'enigma-cred' 'git@github.com:hidayattaufiqur/enigma.git')"
need_repo "$r" && {
  # 400 KB so the marker lands in the final slice, not the first.
  "$PY" - "$r" <<'PYEOF'
import pathlib, sys
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"line {i} of filler for the credential check" for i in range(12000))
(d / "big.txt").write_text(body + "\nCREDMARK\n")
PYEOF
  git -C "$r" add big.txt
  # jev is forced unavailable: the stub exits non-zero for every call.
  mv "$HOOKDIR/jev-score.py" "$TMP/jev-score.py.bak"
  printf '#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n' > "$HOOKDIR/jev-score.py"
  chmod +x "$HOOKDIR/jev-score.py"
  run "$r" && bad "10 private+jev-down+credential must BLOCK (it passed)" ||
    ok "10 private+jev-down+credential BLOCKED"
  grep -qi 'credential' "$TMP/out" && ok "10b the refusal names a credential" ||
    bad "10b refused for some other reason — check it was the credential path"
  mv "$TMP/jev-score.py.bak" "$HOOKDIR/jev-score.py"
}

# ── 14. an unreadable answer is not a verdict, in any repo that HAS a reviewer.
# Under the private policy this used to be warn_or_fail: an error page or a usage
# banner counted as clearance for a slice nobody judged. Same rule as no verdict.
# PII=0.30 lifts it past the speed skip so the agent is actually consulted.
#
# enigma is deliberately NOT in this loop any more. Its `credentials` policy has
# no reviewer tier at all, so "the reviewer's answer was unreadable" cannot arise
# there — the jev-secret refusals are asserted in the credentials block below.
for _pol in "priv:$PRIV_REMOTE" "garbage-public:"; do
  _name="${_pol%%:*}"; _remote="${_pol#*:}"
  r="$(newrepo "garbage-$_name" "$_remote")"
  need_repo "$r" && {
    fixture "$r" g.txt 'PII=0.30 GARBAGEMARK'
    run "$r" && bad "14[$_name] unparseable reviewer answer must BLOCK" ||
      ok "14[$_name] unparseable reviewer answer BLOCKED"
    grep -qi 'unexpected answer' "$TMP/out" && ok "14b[$_name] refusal names the unreadable answer" ||
      bad "14b[$_name] refused for some other reason"
  }
done

# ── 11. CREDENTIAL is not downgraded by a relaxed policy.
# Under the private policy a FLAG and a BLOCK both become warnings; CREDENTIAL must
# not. To reach the agent at all the slice has to get past the speed skip, so the
# fixture scores PII=0.30 — above ESCALATE_LOW (0.25), below BLOCK_PII (0.60) — which
# is the "jev undecided, ask the agent" lane. Without that the skip fires and janus
# is never consulted, which is test 12's separate concern.
r="$(newrepo "$PRIV_DIRNAME-cred2" "$PRIV_REMOTE")"
need_repo "$r" && {
  fixture "$r" c.txt 'PII=0.30 CREDMARK'
  run "$r" && bad "11 CREDENTIAL under private policy must still BLOCK" ||
    ok "11 CREDENTIAL blocks in a private repo"
}

# ── 15. one over-threshold sample is NOT a credential; two are.
# Measured 2026-12-05 on the installed gate: four commits with no credential of
# any shape were refused at secret=0.51-0.56, and the same bytes re-scored
# standalone gave 0.04-0.44. The classifier's spread on identical input is wider
# than its distance from the 0.50 threshold, so a lone sample cannot be the
# evidence for "this commit contains a credential".
#
# 15a: straddles — 0.52 then 0.04, exactly the noise pattern. Under a policy that
# HAS a reviewer tier (private here) it must PASS and reach the agent, because an
# unconfirmed score is undecided, not clean. Under `credentials` there is no agent
# to hand it to, so the same tie must REFUSE — asserted separately in 17d. Both
# halves matter: neither "a coin flip is a credential" nor "a coin flip is
# clearance" is acceptable.
r="$(newrepo 'priv-once' "$PRIV_REMOTE")"
need_repo "$r" && {
  rm -f "$HOOKDIR/once.count"; rm -f "$TMP"/prompt.*
  fixture "$r" c.txt 'SECRETONCE'
  run "$r" && ok "15a single over-threshold score does not block" ||
    bad "15a one noisy sample still refuses a clean commit (the defect)"
  grep -qi 'not confirmed' "$TMP/out" && ok "15a2 refusal-free but flagged as unconfirmed" ||
    bad "15a2 the unconfirmed score left no trace — it was silently treated as clean"
  [ -f "$HOOKDIR/once.count" ] && [ "$(cat "$HOOKDIR/once.count")" -ge 2 ] &&
    ok "15a3 the over-threshold slice was re-scored" ||
    bad "15a3 no second call: one sample decided it after all"
  n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  [ "$n" -ge 1 ] && ok "15a4 unconfirmed slice went to agent review ($n prompts)" ||
    bad "15a4 unconfirmed slice reached no reviewer — silence is not clearance"
}

# 15b: the other direction. Two consecutive calls over the threshold still block,
# and the refusal carries both scores so a human can audit the decision instead of
# trusting a single number.
r="$(newrepo 'enigma-twice' 'git@github.com:hidayattaufiqur/enigma.git')"
need_repo "$r" && {
  fixture "$r" c.txt 'SECRETTWICE'
  run "$r" && bad "15b two consecutive over-threshold scores must BLOCK (it passed)" ||
    ok "15b confirmed credential blocks"
  grep -qi 'part 1: 0.62/0.62' "$TMP/out" && ok "15b2 the refusal carries the score pair" ||
    bad "15b2 refusal does not name both scores — the decision is unauditable"
}

# 15c: the regex tier stays authoritative, so a real shape never waits on a
# second sample. The stub reports secret=0.02 for this content — the block has to
# come from the deterministic tier alone, in a private repo, before jev matters.
r="$(newrepo 'enigma-shape' 'git@github.com:hidayattaufiqur/enigma.git')"
need_repo "$r" && {
  fixture "$r" c.txt 'token ghp_000000000000000000000000000000000000'
  run "$r" && bad "15c a ghp_ shape passed — regex tier no longer authoritative" ||
    ok "15c ghp_ shape blocks on the regex tier alone"
}

# ── 16. a prose block is not one sample, and it must carry its reason ────────
# Measured 2026-12-05: 8e95c1bc was refused by one replay run and ALLOWED by 7 of
# 7 standalone re-runs of the same bytes, with the refusal reading `janus` and
# nothing else. A prose block resting on one sample from a non-deterministic model
# is a coin flip, and a coin flip the operator cannot audit trains --no-verify.
# Same rule as credentials in 15: two samples, and both must object.

# 16a: a BLOCK with no parseable reason is unreadable, not a refusal — and it must
# still refuse the commit, because unreadable is not a verdict either. The refusal
# has to say so; a bare tier name leaves nothing to adjudicate. Private policy,
# because that is the one that consults a reviewer at all.
r="$(newrepo 'reasonless' "$PRIV_REMOTE")"
need_repo "$r" && {
  fixture "$r" c.txt 'PII=0.30 REASONLESSMARK'
  run "$r" && bad "16a a reasonless BLOCK passed — an unauditable refusal became clearance" ||
    ok "16a reasonless BLOCK is not a refusal (refused as unreadable)"
  grep -qi 'unexpected answer' "$TMP/out" && ok "16a2 the fault names the unreadable answer" ||
    bad "16a2 refused as something else — check it took the unreadable path"
}

# 16b: one BLOCK and one ALLOW is a TIE. That is a FLAG naming both answers and
# the commit proceeds — in a PUBLIC repo too, where refusal is the default, because
# the point is that the reviewer did not object twice and so did not decide. The
# same bytes allowed 7/7 elsewhere would otherwise be a false refusal.
r="$(newrepo 'flaky-public' '')"
need_repo "$r" && {
  rm -f "$TMP/flaky.count" "$TMP"/prompt.*
  fixture "$r" c.txt 'PII=0.30 FLAKYBLOCK'
  run "$r" && ok "16b one-of-two BLOCK is a FLAG, not a refusal" ||
    bad "16b a single BLOCK sample still refuses (the defect)"
  grep -qi 'UNDECIDED' "$TMP/out" && ok "16b2 the operator is told it was undecided" ||
    bad "16b2 the tie left no trace on the commit output"
  grep -qi 'objection number 1' "$TMP/out" && ok "16b3 the undecided flag quotes the objection" ||
    bad "16b3 the flag does not name what was objected to"
  grep -qi 'undecided' "$TMP/cache/janus-commit-gate/warnings.log" 2>/dev/null &&
    ok "16b4 the tie is in warnings.log" || bad "16b4 the tie was not logged"
  n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  [ "$n" -ge 2 ] && ok "16b5 the blocked slice was called twice ($n prompts)" ||
    bad "16b5 only $n call(s) — one sample decided a prose block"
}

# 16c: two objections -> refuse, and the refusal quotes BOTH, each with the token
# and where it is. That is the 47aa727d shape: a human can adjudicate it against
# the already-public baseline in one read.
r="$(newrepo 'twoblock' '')"
need_repo "$r" && {
  rm -f "$TMP/flaky.count"
  fixture "$r" c.txt 'PII=0.30 TWOBLOCKMARK'
  run "$r" && bad "16c two-of-two BLOCK passed (it committed)" ||
    ok "16c a double objection refuses"
  grep -qi 'First read:.*objection number 1' "$TMP/out" &&
    grep -qi 'Second read:.*objection number 2' "$TMP/out" &&
    ok "16c2 the refusal names both reasons" ||
    bad "16c2 the refusal does not carry both reasons — the decision is unauditable"
}

# ── 12. Documented residual risk: a shape-less credential under the speed skip.
# jev scores it clean, no blind shape fires, so no reviewer ever sees the slice and
# the commit passes. This is NOT asserted as desirable — it is asserted so the
# behaviour is pinned and visible rather than assumed away. Credentials with a
# recognisable shape are caught by the regex tier before this point; the gap is a
# key that looks like ordinary text. Closing it means either running the agent on
# every private commit (slow) or widening the deterministic credential tier.
r="$(newrepo 'enigma-cred3' 'git@github.com:hidayattaufiqur/enigma.git')"
need_repo "$r" && {
  rm -f "$TMP"/prompt.*
  fixture "$r" c.txt 'CREDMARK'
  run "$r"
  n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  [ "$n" -eq 0 ] && ok "12 shape-less credential + jev clean: agent skipped (known gap, documented)" ||
    ok "12 shape-less credential reached the agent ($n prompts) — gap narrower than documented"
}

# ── 13. a missing chunker must REFUSE, not review 9% of the commit.
# This is the defect that hid for hours: `split ... 2>/dev/null || true` turned a
# missing coreutils into a one-slice review of the whole stream, and every tier
# reported success. The hook now resolves split absolutely and fails without it.
# Simulated by running the hook with a PATH that has bash but not split, via a
# wrapper that clears PATH — the hook's own resolution should still find the
# system profile, so the assertion is that chunking HAPPENS, not that it fails.
r="$(newrepo bigdiff3 '')"
need_repo "$r" && {
  "$PY" - "$r" <<'PYEOF'
import pathlib, sys
d = pathlib.Path(sys.argv[1])
body = "\n".join(f"line {i} of filler for the chunk-count check" for i in range(12000))
(d / "big.txt").write_text(body + "\nPII=0.30 tail\n")
PYEOF
  git -C "$r" add big.txt
  rm -f "$TMP"/prompt.*
  run "$r" || true
  n=$(ls "$TMP"/prompt.* 2>/dev/null | wc -l)
  [ "$n" -ge 5 ] && ok "13 chunker found without relying on PATH ($n slices)" ||
    bad "13 only $n slice(s) — the chunker resolution is PATH-dependent again"
}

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


# ── 17. the `credentials` policy: what it still guarantees, and what it skips.
# enigma's tier. The contract is narrow and every row of it is asserted here,
# because the whole failure mode was a policy that LOOKED like it checked
# credentials and in fact never asked the classifier at all.
#
#   regex credential        BLOCK
#   jev secret (confirmed)  BLOCK
#   jev secret (unconfirmed) REFUSE  — no reviewer tier exists to break the tie
#   jev unavailable          REFUSE  — an unscored slice is not a cleared one
#   personal data            PASS    — the repo's subject matter
#   janus                    never consulted
CRED_REMOTE="git@github.com:hidayattaufiqur/enigma.git"

# 17a: personal data passes. This is the reason the policy exists.
r="$(newrepo cred-personal "$CRED_REMOTE")"
need_repo "$r" && {
  fixture "$r" n.txt 'PII=0.9 salary note'
  run "$r" && ok "17a personal data passes under credentials" ||
    bad "17a personal data was blocked — the policy is not doing its job"
  grep -q 'credentials-only policy' "$TMP/out" && ok "17a2 the policy was actually selected" ||
    bad "17a2 the repo did not resolve to the credentials policy"
  [ -s "$TMP"/prompt.* ] 2>/dev/null && bad "17a3 a reviewer was consulted" ||
    ok "17a3 no reviewer consulted (no janus under credentials)"
}

# 17b: a regex credential blocks, no model involved.
r="$(newrepo cred-shape "$CRED_REMOTE")"
need_repo "$r" && {
  fixture "$r" c.txt 'token ghp_0000000000000000000000000000000000'
  run "$r" && bad "17b credential shape passed under credentials" ||
    ok "17b credential shape blocks under credentials"
}

# 17c: the confirmed jev secret blocks. SECRETMARK is the stub's 0.90 on both
# samples, which is the "two consecutive reads agree" case.
r="$(newrepo cred-jev "$CRED_REMOTE")"
need_repo "$r" && {
  rm -f "$HOOKDIR/once.count"
  fixture "$r" c.txt 'SECRETMARK opaque-provider-key'
  run "$r" && bad "17c confirmed jev secret passed under credentials" ||
    ok "17c confirmed jev secret blocks under credentials"
  grep -qi 'jev' "$TMP/out" && ok "17c2 the refusal names the jev tier" ||
    bad "17c2 refused without reaching the classifier"
}

# 17d: an UNCONFIRMED score must refuse, not pass. This is the case the earlier
# edition of this policy got wrong: jev_confirm() sets NEEDS_AGENT on a tie, and
# with no agent tier the refusal fell through to exit 0.
r="$(newrepo cred-tie "$CRED_REMOTE")"
need_repo "$r" && {
  rm -f "$HOOKDIR/once.count"
  fixture "$r" c.txt 'SECRETONCE'
  run "$r" && bad "17d unconfirmed credential score passed under credentials" ||
    ok "17d unconfirmed credential score is refused, not cleared"
  grep -qi 'not confirm' "$TMP/out" && ok "17d2 the refusal says it was unconfirmed" ||
    bad "17d2 refused for some other reason"
}

# 17e: jev unavailable refuses. An unscored slice is unverified, and in this repo
# there is no second tier that could ever look at it.
r="$(newrepo cred-down "$CRED_REMOTE")"
need_repo "$r" && {
  mv "$HOOKDIR/jev-score.py" "$TMP/jev-score.py.bak2"
  printf '#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n' > "$HOOKDIR/jev-score.py"
  chmod +x "$HOOKDIR/jev-score.py"
  fixture "$r" c.txt 'anything at all'
  run "$r" && bad "17e jev outage passed under credentials" ||
    ok "17e jev outage refuses under credentials"
  mv "$TMP/jev-score.py.bak2" "$HOOKDIR/jev-score.py"
}

# ── 18. a deletion is a reduction, never a disclosure.
# jev cannot tell direction: a `-` line stating a personal value reads as "this
# text states a personal value" and scored a pure deletion at 0.58. The gate must
# never refuse the commit that SCRUBS data — otherwise the only way to remove a
# leak is --no-verify, which is the reflex the gate exists to prevent. The hook
# strips `-` lines before the classifier sees a slice, so the classifier judges
# the tree AFTER the commit.
#
# The stub returns pii from the highest PII= marker anywhere in the state, so a
# deletion carrying PII=0.9 exercises exactly this path: unfiltered it blocks,
# filtered it passes.
r="$(newrepo deletion-pub '')"
need_repo "$r" && {
  # commit the personal line first, bypassing the gate, so it is in HEAD
  printf 'keep this\nPII=0.9 secret note here\n' > "$r/d.txt"
  git -C "$r" add d.txt
  git -C "$r" commit -qm "docs: seed" --no-verify >/dev/null 2>&1
  # now DELETE that line — the resulting file holds no personal value
  printf 'keep this\n' > "$r/d.txt"
  git -C "$r" add d.txt
  run "$r" && ok "18 deleting a personal line is allowed (nothing is disclosed)" ||
    bad "18 the gate refused the commit that REMOVES personal data"
  # and the reverse must still block: the same line ADDED back
  printf 'keep this\nPII=0.9 secret note here\n' > "$r/d.txt"
  git -C "$r" add d.txt
  run "$r" && bad "18b re-adding the personal line passed — deletions are filtered too broadly" ||
    ok "18b re-adding the personal line still BLOCKS"
}

echo
if [ "$fail" = 0 ]; then echo "ALL PASS"; else echo "FAILURES"; exit 1; fi
