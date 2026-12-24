#!/usr/bin/env python3
"""Snapshot / restore everything the ariadne switch touches outside Nix.

The switch changes two classes of CLI-owned state that a `nixos-rebuild switch
--rollback` does NOT put back:

  1. the 7 profile `config.yaml` files, patched by activation to add
     `skills.external_dirs` (every profile) and `mcp_servers.d365fo.enabled: false`
     (atlas);
  2. the live skill tree: `d365fo-mcp` moved into `.archive/`, and the
     `related_skills` / fdd-delivery text repointed to `ariadne`.

Both are runtime files, so a generation rollback leaves them patched and atlas
would have no D365FO tool at all. This is the undo.

  snapshot   before the switch: copy every file that will be touched, kept
             owner-only (0700 dir, 0600 files). Never prints file contents.
  restore    put every snapshot file back and move the archived skill out of
             `.archive/` again. Idempotent.
  verify     report drift between the snapshot and the live tree (no writes).

The single undo command is `ariadne-undo` (installed as a wrapper) — or
`python3 ariadne-undo.py restore`.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

HERMES = Path(os.environ.get("ARIADNE_HERMES", "/var/lib/hermes/.hermes"))
SNAP = Path(os.environ.get("ARIADNE_SNAP", "/home/smolpanda/.hermes/ariadne-pre-switch"))
PROFILES = ["default", "atlas", "dossier", "eris", "janus", "nix", "pandr"]
ARCHIVE = "d365fo-mcp-20261224"

# Live SKILL.md files whose text the switch changes (default + atlas only — the
# other profiles' texts are a Phase 5 item).
SKILL_TEXT_FILES = [
    "skills/software-development/formal-spec-modeling/SKILL.md",
    "skills/software-development/evidence-primitive-authoring/SKILL.md",
    "skills/d365fo/d365fo-ude-inner-loop/SKILL.md",
    "skills/d365fo/d365fo-ude-automation/SKILL.md",
    "skills/d365fo/d365fo-forms/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-ude-debug/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-report-diagnostic/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-forms/SKILL.md",
    "profiles/atlas/skills/d365fo/d365fo-fdd-delivery/SKILL.md",
]  # includes atlas' fdd-delivery, whose routing prose names the server

# Every place the old skill directory is moved out of.
SKILL_ARCHIVE_DIRS = [
    "skills/d365fo/d365fo-mcp",
    "profiles/atlas/skills/d365fo/d365fo-mcp",
    "profiles/dossier/skills/d365fo/d365fo-mcp",
    "profiles/eris/skills/d365fo/d365fo-mcp",
    "profiles/janus/skills/d365fo/d365fo-mcp",
    "profiles/nix/skills/d365fo/d365fo-mcp",
    "profiles/pandr/skills/d365fo/d365fo-mcp",
]


def cfg_path(profile: str) -> Path:
    return HERMES / "config.yaml" if profile == "default" else HERMES / "profiles" / profile / "config.yaml"


def archive_root(live_skill_dir: Path) -> Path:
    # skills/d365fo/d365fo-mcp -> <skills>/.archive/d365fo-mcp-<date>
    return live_skill_dir.parent.parent / ".archive" / ARCHIVE


def snapshot() -> int:
    SNAP.mkdir(parents=True, exist_ok=True)
    SNAP.chmod(0o700)
    n = 0
    for p in PROFILES:
        src = cfg_path(p)
        if not src.exists():
            print(f"snapshot: MISSING {src}", file=sys.stderr)
            return 1
        dst = SNAP / "config" / f"{p}.yaml"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        dst.chmod(0o600)
        n += 1
    for rel in SKILL_TEXT_FILES:
        src = HERMES / rel
        if not src.exists():
            print(f"snapshot: MISSING {src}", file=sys.stderr)
            return 1
        dst = SNAP / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        dst.chmod(0o600)
        n += 1
    # A marker recording which skill dirs existed, so restore knows what to expect.
    marks = [d for d in SKILL_ARCHIVE_DIRS if (HERMES / d).exists()]
    (SNAP / "archived.txt").write_text("\n".join(marks) + "\n", encoding="utf-8")
    print(f"snapshot: {n} files saved under {SNAP} (0700, contents not printed)")
    return 0


def restore() -> int:
    if not (SNAP / "config").is_dir():
        print(f"restore: no snapshot at {SNAP}", file=sys.stderr)
        return 1
    n = 0
    for p in PROFILES:
        src = SNAP / "config" / f"{p}.yaml"
        dst = cfg_path(p)
        if src.exists() and src.read_bytes() != dst.read_bytes():
            shutil.copy2(src, dst)
            dst.chmod(0o600)
            print(f"restore: {dst} put back")
            n += 1
    for rel in SKILL_TEXT_FILES:
        src = SNAP / "files" / rel
        dst = HERMES / rel
        if src.exists() and (not dst.exists() or src.read_bytes() != dst.read_bytes()):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            print(f"restore: {dst} put back")
            n += 1
    listed = set((SNAP / "archived.txt").read_text(encoding="utf-8").split()) if (SNAP / "archived.txt").exists() else set()
    for rel in sorted(listed):
        live = HERMES / rel
        arch = archive_root(live)
        if not live.exists() and arch.exists():
            live.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(arch), str(live))
            print(f"restore: {live} moved back out of .archive")
            n += 1
    print(f"restore: {n} change(s) reverted")
    return 0


def verify() -> int:
    drift = 0
    for p in PROFILES:
        src, dst = SNAP / "config" / f"{p}.yaml", cfg_path(p)
        if src.exists() and dst.exists() and src.read_bytes() != dst.read_bytes():
            print(f"verify: {dst} differs from the snapshot")
            drift += 1
    for rel in SKILL_TEXT_FILES:
        src, dst = SNAP / "files" / rel, HERMES / rel
        if src.exists() and dst.exists() and src.read_bytes() != dst.read_bytes():
            print(f"verify: {dst} differs from the snapshot")
            drift += 1
    print(f"verify: {drift} file(s) differ from the snapshot")
    return 0 if drift == 0 else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    sys.exit({"snapshot": snapshot, "restore": restore, "verify": verify}[cmd]())
