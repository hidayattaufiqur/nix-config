#!/usr/bin/env python3
"""Point a profile's skills.external_dirs at the Nix-built read-only skills tree.

The shared skills (now just `ariadne`) live in enigma, and this host installs them
as a Nix-built directory under `${enigma}/hermes/`; the agent's own skills directory
stays the one Hermes writes to. That split is what the prompt asks for: one
read-only copy from the enigma flake input, for all profiles, that an input bump
updates without anybody copying files by hand.

Worker profile config.yaml files are CLI-owned, so this is a targeted TEXT edit, not
a yaml round-trip (same reason as retire-copilot.py, pin-plugins.py,
disable-mcp-in-profile.py: a round-trip reorders every key and produces a diff
nobody can review). The `skills:` block is a flat mapping whose only list-of-strings
members are `disabled` and `external_dirs`, which this parses exactly.

Idempotent: if the entry is already present the file is not rewritten.

The wanted path is FIXED: the tree is exposed at /etc/hermes/shared-skills, a
symlink Nix repoints on every switch. Nothing here depends on a store hash, so
the plain "already listed?" check is the whole of it — see the earlier attempt
that appended store paths, which put a stale tree in front of the loader
(Hermes keeps the FIRST match per skill name) until nix-gc removed it.

Exit codes: 0 = present or already correct, 1 = could not patch (no `skills:` block,
or a shape this does not understand), so a silent no-op cannot pass as success.
"""
from __future__ import annotations

import sys
from pathlib import Path

KEY = "external_dirs"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def find_skills_block(lines: list[str]) -> tuple[int, int] | None:
    """(start, end) of the top-level `skills:` block, end exclusive."""
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == "skills:":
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
        if indent_of(raw) == 0:
            break
        i += 1
    return start, i


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(f"usage: {argv[0]} <config.yaml> <external_dir>", file=sys.stderr)
        return 2
    path = Path(argv[1])
    want = argv[2]
    if not path.exists():
        print(f"ariadne-external-skills: {path} missing — cannot add {KEY}", file=sys.stderr)
        return 1

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    span = find_skills_block(lines)
    if span is None:
        print(f"ariadne-external-skills: no top-level `skills:` block in {path} — refusing "
              f"to append one blind, since the CLI may own this section", file=sys.stderr)
        return 1
    start, end = span
    block = lines[start:end]

    # Already there?
    key_i = None
    for j, line in enumerate(block):
        if line.strip().startswith(f"{KEY}:"):
            key_i = j
            break
    if key_i is not None:
        inline = block[key_i].strip().split(":", 1)[1].strip()
        if inline.startswith("["):
            items = [x.strip().strip("'\"") for x in inline.strip("[]").split(",") if x.strip()]
            if want in items:
                print(f"ariadne-external-skills: {path} already lists {want} — unchanged")
                return 0
            block[key_i] = f"{' ' * indent_of(block[key_i])}{KEY}: [{', '.join(items + [want])}]"
        else:
            # block list: scan its children
            kids = []
            k = key_i + 1
            while k < len(block) and (not block[k].strip() or indent_of(block[k]) > indent_of(block[key_i])):
                s = block[k].strip()
                if s.startswith("- "):
                    kids.append(s[2:].strip().strip("'\""))
                k += 1
            if want in kids:
                print(f"ariadne-external-skills: {path} already lists {want} — unchanged")
                return 0
            pad = " " * (indent_of(block[key_i]) + 2)
            insert_at = k if k <= len(block) else len(block)
            block = block[:insert_at] + [f"{pad}- {want}"] + block[insert_at:]
    else:
        pad = " " * (indent_of(lines[start]) + 2)
        pad2 = " " * (indent_of(lines[start]) + 4)
        block = block + [f"{pad}{KEY}:", f"{pad2}- {want}"]

    updated = lines[:start] + block + lines[end:]
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    # Read back and prove the entry landed rather than trusting the write.
    check = path.read_text(encoding="utf-8")
    if want not in check:
        print(f"ariadne-external-skills: wrote {path} but {want} is absent — FAILED", file=sys.stderr)
        return 1
    print(f"ariadne-external-skills: {KEY} in {path} now includes {want}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
