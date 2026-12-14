#!/usr/bin/env bash
# Re-root every flake input source in the Nix store, so a midnight nix-gc cannot
# delete the very inputs the next switch needs.
#
# Why this exists: nix has no setting that roots flake *source* inputs.
# `keep-outputs`/`keep-derivations` only cover build outputs and derivations, and
# auto-optimise-store is unrelated. The only mechanism is a GC root, and a GC
# root points at a store path — which moves when flake.lock moves. So the roots
# must be RE-DERIVED from the flake on every run; a one-time `--add-root` of
# today's paths is unrooted again by the next input bump.
#
# `nix flake archive --json` is exactly that derivation: it fetches and reports
# every input's store path, transitively, for the flake as it currently stands.
#
# Must run as the repo OWNER (smolpanda), not as root: it has to open the
# git+file:// clones in $HOME, and the unit that calls this is root. Root only
# gets away with those clones because Part 1 of this fix adds a scoped
# /etc/gitconfig — and /etc/gitconfig is written by the very switch this script
# runs in front of, so relying on it here would fail the first time.
#
# Failure is not fatal: if rooting fails the switch is no worse off than before
# (it just depends on the input already being in the store), so the caller
# tolerates a non-zero exit.
set -uo pipefail

flake="${1:?usage: root-flake-inputs <flake-path> [root-dir]}"
dest="${2:-$HOME/.hermes/flake-input-roots}"

mkdir -p "$dest"

# A store path per input, transitively, de-duplicated. Written to be readable:
# the JSON shape is {"path": ..., "inputs": {"<name>": {...}}}, nested.
paths="$(
  nix flake archive --json "$flake" | python3 -c '
import json, sys

def walk(node):
    yield node["path"]
    for child in node.get("inputs", {}).values():
        yield from walk(child)

print("\n".join(sorted(set(walk(json.load(sys.stdin))))))
'
)" || { echo "root-flake-inputs: cannot archive $flake; leaving roots as they are" >&2; exit 1; }

ok=0
failed=0
while IFS= read -r path; do
  [ -n "$path" ] || continue
  if nix-store --add-root "$dest/$(basename "$path")" --indirect -r "$path" >/dev/null; then
    ok=$((ok + 1))
  else
    failed=$((failed + 1))
    echo "root-flake-inputs: could not root $path" >&2
  fi
done <<< "$paths"

# Drop roots for revisions the lock no longer names, or a bumped input leaves its
# predecessor alive in the store forever. The keep-list is the same set just
# written, so an aborted run keeps everything it did root.
pruned=0
for link in "$dest"/*-source; do
  [ -L "$link" ] || continue
  if ! grep -qxF "/nix/store/$(basename "$link")" <<< "$paths"; then
    rm -f "$link" && pruned=$((pruned + 1))
  fi
done

echo "root-flake-inputs: rooted $ok input sources in $dest (${failed} failed, $pruned stale pruned)"
[ "$failed" -eq 0 ]
