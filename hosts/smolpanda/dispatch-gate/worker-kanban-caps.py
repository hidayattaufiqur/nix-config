"""Give each worker-gateway profile the kanban concurrency caps.

Why this file exists
--------------------
``kanban.max_in_progress`` is read by whichever gateway process dispatches board
jobs, from that process's own ``config.yaml`` — not from the default profile's.
Verified 2026-11-24: the singleton lock
(``/var/lib/hermes/.hermes/kanban/.dispatcher.lock``) was held by
``hermes-gateway-atlas``, whose config.yaml had no ``kanban:`` block at all. So
setting the caps in the default profile alone was completely inert — config
correct, gateway restarting, board still unbounded. Same failure class as the
2026-11-18 pixel-agents rollout, one layer down.

Since 2026-12-25 the worker gateways do not dispatch (HERMES_KANBAN_DISPATCH_IN_GATEWAY
= 0 in their units), so the default profile's config.yaml is the live one. These
caps stay as a fail-safe: if a worker gateway ever dispatches again its own
config already carries them.

Worker profile config.yaml files are CLI-owned (the flake only generates the
default profile's via services.hermes-agent.settings), so this is a targeted
TEXT edit, not a yaml round-trip: a safe_dump would reorder every key in a file
agents read by hand.

Idempotent: re-running on an already-capped profile reports "already capped",
and the file is only written when something actually changed — config.yaml is a
restartTrigger, so an unconditional write would restart the worker gateway on
every single rebuild.

Only the two worker-gateway profiles are touched (the profiles that could hold
the dispatcher lock). Dispatch-only profiles never run a watcher.
"""

import os
import re
import sys

PROFILES = ("atlas", "dossier")
CAPS = (
    ("max_in_progress", 2),
    ("max_in_progress_per_profile", 1),
)


def ensure_caps(text: str) -> tuple[str, list[str]]:
    """Return (new_text, changed_descriptions). Pure function — easy to test."""
    changed: list[str] = []

    m = re.search(r"^kanban:[ \t]*$", text, re.M)
    if not m:
        # No block yet: append one. A trailing top-level key is always valid
        # YAML and cannot disturb the layout above it.
        body = "".join(f"  {k}: {v}\n" for k, v in CAPS)
        text = text.rstrip("\n") + "\nkanban:\n" + body
        return text, ["kanban block added"]

    # Block ends at the next column-0 non-comment line.
    start = m.end()
    nxt = re.search(r"^[^\s#\n]", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    block = text[start:end]
    new_block = block

    for key, value in CAPS:
        pat = re.compile(rf"^([ \t]+){key}:[ \t]*.*$", re.M)
        if pat.search(new_block):
            want = f"\\1{key}: {value}"
            updated = pat.sub(want, new_block, count=1)
            if updated != new_block:
                changed.append(f"kanban.{key} -> {value}")
            new_block = updated
        else:
            # Insert at the top of the block body, preserving existing keys.
            new_block = f"\n  {key}: {value}" + new_block

    if new_block != block:
        text = text[:start] + new_block + text[end:]
        if not changed:
            changed.append("kanban caps set")
    return text, changed


def main() -> int:
    for prof in PROFILES:
        path = f"/var/lib/hermes/.hermes/profiles/{prof}/config.yaml"
        try:
            with open(path) as fh:
                text = fh.read()
        except OSError as exc:
            print(f"{prof}: SKIP ({exc})")
            continue

        new_text, changed = ensure_caps(text)
        if changed:
            with open(path, "w") as fh:
                fh.write(new_text)
        print(f"{prof}: {', '.join(changed) if changed else 'already capped'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
