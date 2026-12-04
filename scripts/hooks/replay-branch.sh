#!/usr/bin/env bash
# Replay every commit on a branch through the real commit-msg gate.
#
# Rebase would rewrite history; this stages each commit's tree into a scratch
# clone whose HEAD is the real parent, so the hook sees exactly what it would
# have seen: real baseline, real diff, real message, real remote (so the private
# policy resolves). Each commit gets a fresh cache dir, or a cached approval from
# an earlier commit with a similar diff would be reported as this commit's verdict.
#
# Run: bash scripts/hooks/replay-branch.sh <repo> <base> <branch> [outdir]
set -uo pipefail

REPO="$(cd "$1" && pwd)"; BASE="$2"; BRANCH="$3"
OUT="${4:-$(mktemp -d)}"
mkdir -p "$OUT"
CLONE="$OUT/clone"

git clone -q --no-local --no-checkout "$REPO" "$CLONE" 2>/dev/null || exit 1
cd "$CLONE" || exit 1
# Same remote identity as the real repo, so gate-repos.conf resolves the policy
# it would resolve for a real commit. --no-local above drops origin.
git remote set-url origin "$(git -C "$REPO" config --get remote.origin.url)"
git fetch -q origin "$BRANCH" 2>/dev/null || true
# Reproduce the DEPLOYED layout, not the repo's: home-manager installs the hook
# as a symlink into /nix/store with gate-repos.conf beside the symlink. Running
# the repo's own directory instead hides a `readlink -f` bug that silently sends
# every repo to the public policy — the one thing this report must not do.
SRC="${HOOK_SRC:-$HOME/nix-config/home-manager/git-hooks}"
mkdir -p "$OUT/store" "$OUT/deploy"
cp "$SRC/commit-msg" "$OUT/store/hm_commitmsg"
cp "$SRC/post-commit" "$SRC/jev-score.py" "$OUT/deploy/" 2>/dev/null
cp "$SRC/gate-repos.conf" "$OUT/deploy/"
ln -sf "$OUT/store/hm_commitmsg" "$OUT/deploy/commit-msg"
chmod +x "$OUT/store/hm_commitmsg"
git config core.hooksPath "$OUT/deploy"

: > "$OUT/report.txt"
for c in $(git rev-list --reverse "$BASE".."$BRANCH"); do
  sha="$(git rev-parse --short "$c")"
  subject="$(git log -1 --format=%s "$c")"
  parent="$(git rev-parse "$c^" 2>/dev/null)" || parent=""
  if [ -z "$parent" ]; then
    printf '%s\tROOT\t%s\n' "$sha" "$subject" >> "$OUT/report.txt"; continue
  fi
  git checkout -q -f "$parent" 2>/dev/null
  git read-tree -u --reset "$c^{tree}" 2>/dev/null
  git log -1 --format=%B "$c" > "$OUT/msg"
  # A per-commit cache dir, never shared: the approval cache is keyed by diff
  # hash, and a warning log left over from the previous commit would be read as
  # this one's. ALLOW under the private policy can mean "clean" OR "personal
  # data found, downgraded to a warning" — collapsed into one word they read
  # identically, which is the one thing this report must not do.
  rm -rf "$OUT/cache.$sha"; cd_cache="$OUT/cache.$sha"
  start=$(date +%s)
  if XDG_CACHE_HOME="$cd_cache" git commit -q -F "$OUT/msg" >"$OUT/out.$sha" 2>&1; then
    verdict=ALLOW
    if [ -s "$cd_cache/janus-commit-gate/warnings.log" ]; then
      verdict="ALLOW(warn: $(cut -f3 "$cd_cache/janus-commit-gate/warnings.log" | sort -u | tr '\n' ';' | sed 's/; */; /g;s/; $//'))"
    fi
  else
    verdict="BLOCK: $(grep -A2 '^BLOCKED' "$OUT/out.$sha" | head -2 | tr '\n' ' ' | sed 's/  */ /g')"
  fi
  elapsed=$(( $(date +%s) - start ))
  printf '%s\t%s\t%s\t%s\n' "$sha" "$verdict" "${elapsed}s" "$subject" >> "$OUT/report.txt"
  printf '%-9s %-8s %-30s %s\n' "$sha" "${verdict:0:8}" "${subject:0:28}" "${elapsed}s" >&2
  git reset -q --hard "$parent"
done

echo "report: $OUT/report.txt"
