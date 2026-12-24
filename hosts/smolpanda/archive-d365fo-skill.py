#!/usr/bin/env python3
"""Archive the old `d365fo-mcp` skill and repoint the live skill text to ariadne.

Two jobs, both on the LIVE runtime tree (/var/lib/hermes/.hermes), because the
switch makes the MCP server disappear while that skill still tells an agent to
call its 20 tools:

  1. move `d365fo/d365fo-mcp` out of every profile's skills dir into that dir's
     `.archive/<name>-<date>` (Hermes skips `.archive` when scanning, so the
     skill stops being indexed but its text is kept for reference). The copies
     are kept, not deleted.
  2. rewrite `related_skills: [..., d365fo-mcp]` to `ariadne` in the live
     SKILL.md files of the default profile and atlas, so the live copies agree
     with enigma's mirror — the daily sync copies live bytes over tracked files
     and would otherwise put `d365fo-mcp` back.

Idempotent. `--dry-run` prints what would change and writes nothing.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# Overridable so the script can be exercised against a throwaway tree.
HERMES = Path(os.environ.get("ARIADNE_HERMES", "/var/lib/hermes/.hermes"))
ARCHIVE_NAME = "d365fo-mcp-20261224"

PROFILES = ["atlas", "dossier", "eris", "janus", "nix", "pandr"]

TEXT_FILES = [
    "skills/software-development/formal-spec-modeling/SKILL.md",
    "skills/software-development/evidence-primitive-authoring/SKILL.md",
    "skills/d365fo/d365fo-ude-inner-loop/SKILL.md",
    "skills/d365fo/d365fo-ude-automation/SKILL.md",
    "skills/d365fo/d365fo-forms/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-ude-debug/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-report-diagnostic/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-forms/SKILL.md",
]

# atlas' own fdd-delivery names the server in its routing prose, not in a
# related_skills list. Only the token `d365fo-mcp` becomes `ariadne` (plus the
# "MCP generation id" phrase), nothing else in that file is touched.
FDD_DELIVERY = "profiles/atlas/skills/d365fo/d365fo-fdd-delivery/SKILL.md"


def skill_dirs() -> list[Path]:
    out = [HERMES / "skills" / "d365fo" / "d365fo-mcp"]
    out += [HERMES / "profiles" / p / "skills" / "d365fo" / "d365fo-mcp" for p in PROFILES]
    return out


def archive(dry: bool) -> int:
    changed = 0
    for d in skill_dirs():
        if not d.exists():
            print(f"archive: {d} not present — skipped")
            continue
        dest = d.parent.parent / ".archive" / ARCHIVE_NAME
        if dest.exists():
            # A previous run already archived a copy; do not overwrite it.
            print(f"archive: {dest} already exists — leaving {d}")
            continue
        print(f"archive: {d} -> {dest}")
        if not dry:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(d), str(dest))
        changed += 1
    return changed


def repoint(dry: bool) -> int:
    changed = 0
    for rel in TEXT_FILES:
        f = HERMES / rel
        if not f.exists():
            print(f"repoint: {f} missing — skipped")
            continue
        text = f.read_text(encoding="utf-8")
        # only the front-matter list, never prose
        new = text
        for line in text.splitlines():
            if "related_skills:" in line and "d365fo-mcp" in line:
                new = new.replace(line, line.replace("d365fo-mcp", "ariadne"))
        if new != text:
            print(f"repoint: {f} related_skills -> ariadne")
            if not dry:
                f.write_text(new, encoding="utf-8")
            changed += 1
    return changed


def repoint_fdd(dry: bool) -> int:
    f = HERMES / FDD_DELIVERY
    if not f.exists():
        print(f"repoint-fdd: {f} missing — skipped")
        return 0
    text = f.read_text(encoding="utf-8")
    new = text.replace("d365fo-mcp", "ariadne").replace("MCP generation id", "index generation id")
    if new == text:
        return 0
    lines = sum(1 for a, b in zip(text.splitlines(), new.splitlines()) if a != b)
    print(f"repoint-fdd: {f} — {lines} line(s) now name ariadne")
    if not dry:
        f.write_text(new, encoding="utf-8")
    return 1 if lines else 0


def main() -> int:
    dry = "--dry-run" in sys.argv
    a = archive(dry)
    r = repoint(dry)
    d = repoint_fdd(dry)
    print(f"{'would change' if dry else 'changed'}: {a} skill dir(s) archived, {r} file(s) repointed, "
          f"fdd-delivery {'changed' if d else 'unchanged'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
