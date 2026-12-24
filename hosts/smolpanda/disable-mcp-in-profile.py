#!/usr/bin/env python3
"""Turn the old `d365fo` MCP server off in a CLI-owned profile config.

The default profile gets this from Nix (settings.mcp_servers.d365fo.enabled),
but atlas' config.yaml is written by the CLI: Nix keys are deep-merged ONTO it,
and configMergeScript.nix never deletes a key. Removing `mcp_servers.d365fo`
from the nix tree therefore leaves atlas' own entry in place and the gateway
would keep spawning a d365fo-mcp child. Setting `enabled: false` in the profile's
own file is what actually stops it.

Targeted TEXT edit, not a yaml round-trip: a round-trip reorders every key and
produces a diff nobody can review (same reason as retire-copilot.py and
pin-plugins.py). The block is a flat mapping of scalars under one key, which
this parses exactly.

Idempotent. Exit 0 when the server is off or already off; 1 when the block is
missing or shaped in a way this does not understand (so a silent no-op cannot
masquerade as a successful disable).
"""
from __future__ import annotations

import sys
from pathlib import Path

SERVER = "d365fo"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def find_server(lines: list[str]) -> tuple[int, int] | None:
    """Return (start, end) line indices of the `  d365fo:` block, end exclusive."""
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == f"  {SERVER}:":
            start = i
            break
    if start is None:
        return None
    i = start + 1
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if indent_of(raw) <= indent_of(lines[start]):
            break
        i += 1
    return start, i


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(f"usage: {argv[0]} <config.yaml>", file=sys.stderr)
        return 2
    path = Path(argv[1])
    if not path.exists():
        print(f"ariadne-disable-mcp: {path} missing — cannot disable {SERVER}", file=sys.stderr)
        return 1

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    span = find_server(lines)
    if span is None:
        print(f"ariadne-disable-mcp: no `  {SERVER}:` block in {path} — nothing to disable")
        return 0
    start, end = span

    block = lines[start:end]
    existing = [l for l in block if l.strip().startswith("enabled:")]
    if existing and existing[0].strip() == "enabled: false":
        print(f"ariadne-disable-mcp: {path} already disabled — unchanged")
        return 0

    # Replace `enabled: true` in place, else add it as the last child key.
    new_block = list(block)
    replaced = False
    for j, line in enumerate(new_block):
        if line.strip().startswith("enabled:"):
            pad = " " * indent_of(line)
            new_block[j] = f"{pad}enabled: false"
            replaced = True
            break
    if not replaced:
        child_indent = " " * (indent_of(lines[start]) + 2)
        new_block.append(f"{child_indent}enabled: false")

    updated = lines[:start] + new_block + lines[end:]
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    # Read back and prove the flag landed rather than trusting the write.
    check_lines = path.read_text(encoding="utf-8").splitlines()
    span2 = find_server(check_lines)
    if span2 is None:
        print(f"ariadne-disable-mcp: wrote {path} but the block is gone — FAILED", file=sys.stderr)
        return 1
    block2 = check_lines[span2[0]:span2[1]]
    if not any(l.strip() == "enabled: false" for l in block2):
        print(f"ariadne-disable-mcp: wrote {path} but `enabled: false` is absent — FAILED",
              file=sys.stderr)
        return 1
    print(f"ariadne-disable-mcp: {SERVER} disabled in {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
