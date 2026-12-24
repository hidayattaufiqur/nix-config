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

REPLACE, not append: a rebuild of the skill tree puts it in a NEW store path with
the same basename (`NNNN-hermes-skills-shared`). Hermes scans `external_dirs` in
order and keeps the FIRST match per skill name, so appending would leave the old
store path in front — every worker profile would keep serving the previous
SKILL.md until `nix-gc` deletes it (up to three days). Any entry whose basename is
the shared tree's is therefore dropped and the wanted path takes its place.

Exit codes: 0 = present or already correct, 1 = could not patch (no `skills:` block,
or a shape this does not understand), so a silent no-op cannot pass as success.
"""
from __future__ import annotations

import sys
from pathlib import Path

KEY = "external_dirs"


def tree_id(path: str) -> str:
    """The tree's name without the Nix store hash prefix.

    `/nix/store/<32-char-hash>-hermes-skills-shared` and a rebuilt copy of the same
    derivation differ only in the hash, so the hash must not take part in the
    identity: two entries are the same shared tree iff this returns the same string.
    """
    name = Path(path).name
    head, _, tail = name.partition("-")
    return tail if len(head) == 32 and tail else name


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
            items = [x for x in items if tree_id(x) != tree_id(want)]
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
            # drop older store paths of the same tree, then append the wanted one
            keep = [i for i, kid in enumerate(kids) if tree_id(kid) != tree_id(want)]
            pad = " " * (indent_of(block[key_i]) + 2)
            new_kids = [kids[i] for i in keep] + [want]
            head = block[:key_i + 1]
            block = head + [f"{pad}- {kid}" for kid in new_kids]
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
