#!/usr/bin/env python3
"""Pin a profile's plugins.enabled to an exact list, and refuse if it cannot.

Why this exists: janus is the reviewer inside the commit gate, and it had the
`ponytail` ruleset injector enabled. Ponytail writes "PONYTAIL MODE ACTIVE" into the
system prompt, so every gate call carried an extra ruleset on top of a prompt that
already asks for a one-line verdict — visible in the transcript, and a ruleset injector
reading attacker-controlled diffs is the wrong shape besides. Disabling it by hand in
config.yaml is not durable: worker profile config.yaml files are CLI-owned, so the next
rewrite of that file puts ponytail back.

Targeted TEXT edit, not a yaml round-trip. A round-trip reorders every key and produces
an unreviewable diff; more practically, pkgs.python3 on this host has no PyYAML, so a
round-trip is not even available inside the activation script. The `plugins:` block is a
flat two-key mapping of string lists, which this parses exactly.

Idempotent: if the block already matches, the file is not rewritten.

Exit codes: 0 = pinned or already correct. 1 = could not pin (block absent, or shaped in
a way this does not understand). Non-zero is deliberate: the activation script runs it
with `|| true` semantics ONLY where the failure is harmless. Here a silent failure would
leave the injector enabled, which is the thing being fixed, so the caller must see it.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


def render(enabled: list[str], disabled: list[str]) -> str:
    """Render the block in the CLI's own style (two-space mapping, `- item` lists)."""
    out = ["plugins:", "  enabled:"]
    if enabled:
        out += [f"  - {name}" for name in enabled]
    else:
        out[-1] = "  enabled: []"
    if disabled:
        out.append("  disabled:")
        out += [f"  - {name}" for name in disabled]
    else:
        out.append("  disabled: []")
    return "\n".join(out) + "\n"


def parse_block(lines: list[str], start: int) -> tuple[list[str], list[str], int] | None:
    """Parse the plugins block beginning at `start`. Returns (enabled, disabled, end)."""
    enabled: list[str] = []
    disabled: list[str] = []
    current: list[str] | None = None
    i = start + 1
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        # A new TOP-LEVEL key ends the block.
        if not raw.startswith((" ", "\t")):
            break
        if stripped.startswith("enabled:"):
            current = enabled
            inline = stripped.split(":", 1)[1].strip()
            if inline.startswith("["):
                enabled.extend(
                    x.strip().strip("'\"") for x in inline.strip("[]").split(",") if x.strip()
                )
                current = None
        elif stripped.startswith("disabled:"):
            current = disabled
            inline = stripped.split(":", 1)[1].strip()
            if inline.startswith("["):
                disabled.extend(
                    x.strip().strip("'\"") for x in inline.strip("[]").split(",") if x.strip()
                )
                current = None
        elif stripped.startswith("- ") and current is not None:
            current.append(stripped[2:].strip().strip("'\""))
        else:
            # Unexpected key inside plugins: bail rather than mangle the file.
            return None
        i += 1
    return enabled, disabled, i


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: pin-plugins.py <config.yaml> <profile> [--enable a,b] [--disable c,d]",
              file=sys.stderr)
        return 2
    path = Path(argv[1])
    profile = argv[2]
    want_enabled: list[str] = []
    want_disabled: list[str] = []
    args = argv[3:]
    for i, a in enumerate(args):
        if a == "--enable" and i + 1 < len(args):
            want_enabled = [x.strip() for x in args[i + 1].split(",") if x.strip()]
        if a == "--disable" and i + 1 < len(args):
            want_disabled = [x.strip() for x in args[i + 1].split(",") if x.strip()]

    if not path.exists():
        print(f"pin-plugins: {path} missing — cannot pin {profile}", file=sys.stderr)
        return 1

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    start = next((i for i, l in enumerate(lines) if l.rstrip() == "plugins:"), None)
    if start is None:
        print(f"pin-plugins: no top-level `plugins:` block in {path} — refusing to append one "
              f"blind, since the CLI may own this section", file=sys.stderr)
        return 1

    parsed = parse_block(lines, start)
    if parsed is None:
        print(f"pin-plugins: {path} plugins block is not in the expected shape — refusing",
              file=sys.stderr)
        return 1
    have_enabled, have_disabled, end = parsed

    if have_enabled == want_enabled and have_disabled == want_disabled:
        print(f"pin-plugins: {profile} already pinned (enabled={want_enabled}, "
              f"disabled={want_disabled}) — unchanged")
        return 0

    new_block = render(want_enabled, want_disabled).rstrip("\n").splitlines()
    # `plugins:` line itself is replaced along with its body.
    updated = lines[:start] + new_block + lines[end:]
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    # Read the file back and prove the pin landed, rather than trusting the write.
    check = parse_block(path.read_text(encoding="utf-8").splitlines(),
                        next(i for i, l in enumerate(path.read_text(encoding="utf-8").splitlines())
                             if l.rstrip() == "plugins:"))
    if check is None or check[0] != want_enabled or check[1] != want_disabled:
        print(f"pin-plugins: wrote {path} but the read-back does not match — FAILED",
              file=sys.stderr)
        return 1

    print(f"pin-plugins: {profile} pinned (enabled={want_enabled}, disabled={want_disabled}); "
          f"was enabled={have_enabled}, disabled={have_disabled}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
