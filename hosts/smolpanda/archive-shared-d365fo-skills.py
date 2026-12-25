#!/usr/bin/env python3
"""Archive the local copies of the skills that are now shared, per profile.

Why: Hermes resolves a LOCAL skill before an external one, so a profile that keeps
`skills/d365fo/d365fo-architect/` silently shadows the Nix-built shared tree — every
future update to the shared skill would never be seen. The shared tree is read-only
and lives in the store; the local copy is the thing that has to go.

Nothing is deleted, ever. Each local copy is MOVED to that profile's own
`skills/.archive/<name>-<date>/`, the place Hermes already skips when it scans (the
`d365fo-mcp` archive from the ariadne switch sits in the same folder). An archive
folder that already exists is left untouched and the live copy is kept, so a second
run cannot clobber a first archive and an earlier date's copy is never overwritten.

The names:

  * the nine shared D365FO skills (`sharedD365foSkillNames` in hermes.nix) — a local
    copy of any of them goes, in EVERY profile. Only default and atlas get the shared
    replacement; dossier, eris, janus, nix and pandr lose the copy on purpose and get
    nothing back (they do not do D365FO work).
  * the third-party `d365-fo-developer` skill — a stale stub of `d365fo-developer`,
    archived wherever it exists, in every profile, with no replacement anywhere.

A failure is named on stderr and stops nothing: this runs from activation, after the
switch has already landed, so an unhandled exception here would leave the rest of the
tree unpatched. The post-switch check re-reads the real folder, so a skipped move is
still caught as a local copy of a shared name.

Idempotent: a second run finds no local copy to move and says so. `--dry-run` prints
what would change and writes nothing.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# Overridable so the script can be exercised against a throwaway tree.
HERMES = Path(os.environ.get("SHARED_SKILLS_HERMES", "/var/lib/hermes/.hermes"))
ARCHIVE_DATE = "20261225"

PROFILES = ["default", "atlas", "dossier", "eris", "janus", "nix", "pandr"]

# The nine shared D365FO skills. Keep in step with `sharedD365foSkillNames` in
# hermes.nix (the post-switch check compares this list to the real folder, so a
# drifting list fails the switch instead of silently passing).
SHARED_NAMES = [
    "d365fo-architect",
    "d365fo-developer",
    "d365fo-fdd-delivery",
    "d365fo-forms",
    "d365fo-report-diagnostic",
    "d365fo-ssrs",
    "d365fo-toolchain",
    "d365fo-ude-debug",
    "d365fo-smolpanda",
]

# Third-party skills archived everywhere they exist, with no shared replacement.
THIRD_PARTY_NAMES = ["d365-fo-developer"]

ARCHIVE_NAMES = SHARED_NAMES + THIRD_PARTY_NAMES


def skills_root(profile: str) -> Path:
    return HERMES / "skills" if profile == "default" else HERMES / "profiles" / profile / "skills"


def find_live_copies(root: Path, name: str) -> list[Path]:
    """Every live skill dir with this name, anywhere under this profile's skills dir.

    Walked rather than looked up at a fixed path: the local copies sit one or two
    levels deep (`d365fo/d365fo-architect`) and `d365-fo-developer` sits at the top.
    `.archive` is excluded so a re-run never picks its own archive back up.
    """
    out: list[Path] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, _ in os.walk(root):
        here = Path(dirpath)
        if here.name == ".archive" or ".archive" in here.parts:
            continue
        if here.name == name:
            out.append(here)
            dirnames[:] = []  # do not descend into a match
    return sorted(out)


def archive_one(src: Path, name: str, dry: bool) -> tuple[bool, str]:
    """Move one live skill dir to `<skills>/.archive/<name>-<date>`.

    The archive root is the skills dir this copy was found in — `skills/d365fo/x` and
    `skills/x` both land in that profile's `skills/.archive/`, the folder Hermes
    skips. Returns (changed, message line).
    """
    root = skills_root_for_path(src)
    dest = root / ".archive" / f"{name}-{ARCHIVE_DATE}"
    if dest.exists():
        return False, f"archive: {dest} already exists — leaving {src}"
    if dry:
        return True, f"archive: {src} -> {dest}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return True, f"archive: {src} -> {dest}"


def skills_root_for_path(src: Path) -> Path:
    """The skills dir `src` lives under (default's `skills/`, or a profile's).

    The OUTERMOST ancestor named `skills`: a local copy is one or two levels deep
    (`skills/d365fo/<name>`), and a nested folder with that name must not be taken
    for the tree root.
    """
    hits = [p for p in src.parents if p.name == "skills"]
    return hits[-1] if hits else src.parent.parent


def main() -> int:
    dry = "--dry-run" in sys.argv
    names = ARCHIVE_NAMES
    if "--names" in sys.argv:
        # Activation passes the list from hermes.nix (sharedD365foSkillNames plus the
        # third-party stub), so the nix file is the one place a name is decided. A list
        # with no `d365-fo-developer` in it is still fine: only names given are moved.
        idx = sys.argv.index("--names")
        if idx + 1 < len(sys.argv):
            names = [n for n in sys.argv[idx + 1].replace(",", " ").split() if n]
    changed = 0
    failed: list[str] = []
    for profile in PROFILES:
        root = skills_root(profile)
        if not root.is_dir():
            print(f"archive: {root} missing — profile {profile} skipped")
            continue
        for name in names:
            for src in find_live_copies(root, name):
                try:
                    did, line = archive_one(src, name, dry)
                except OSError as e:  # a failure must be named, never fatal
                    line = f"archive: FAILED {profile} {src}: {e}"
                    failed.append(f"{profile}:{name}")
                    did = False
                else:
                    if did:
                        changed += 1
                print(line)
    verb = "would change" if dry else "changed"
    print(f"{verb}: {changed} skill dir(s) archived"
          + (f", {len(failed)} FAILED ({', '.join(failed)})" if failed else ""))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
