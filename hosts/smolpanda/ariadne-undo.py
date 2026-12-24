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

The script is COPIED NEXT TO THE SNAPSHOT before the switch (it is self-copied by
`snapshot`), because the `ariadne-undo` wrapper only exists in the new generation:
after a rollback that wrapper is not on PATH, and this file must still run. It is
stdlib-only and works on the system python3:

  /run/current-system/sw/bin/python3 /home/smolpanda/.hermes/ariadne-pre-switch/ariadne-undo.py restore

  snapshot   before the switch: copy every file the switch touches, owner-only
             (0700 dir, 0600 files), record sha256, and drop a copy of this
             script beside it. Never prints file contents. A NO-OP once
             `after.sha256` exists: activation runs on EVERY switch and EVERY
             boot, and a second snapshot would overwrite the originals with the
             already-patched files (and `restore` would then revert nothing).
  mark       right AFTER the switch: record the then-current hashes as the
             post-switch baseline, so `verify` can tell "the switch changed this"
             from "something else changed this later". Also a no-op when the
             baseline already exists — the second activation must not move it.
  restore    put every snapshot file back and move the archived skill out of
             `.archive/` again. Skips a file whose contents match neither the
             snapshot nor the post-switch baseline (i.e. edited by another cause
             after the switch) unless `--force`; the reason is printed.
  verify     report each file's state against snapshot and baseline (no writes).

Order after a FAILED switch: restore FIRST, then roll the generation back, so
the rollback's gateway restart picks up the restored configs. The automatic
rollback script does exactly that.
"""
from __future__ import annotations

import hashlib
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


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def targets() -> list[tuple[str, Path, Path]]:
    """(label, live path, copy path inside the snapshot) for every tracked file."""
    out = []
    for p in PROFILES:
        out.append((p, cfg_path(p), SNAP / "config" / f"{p}.yaml"))
    for rel in SKILL_TEXT_FILES:
        out.append((rel, HERMES / rel, SNAP / "files" / rel))
    return out


def read_manifest(name: str) -> dict[str, str]:
    f = SNAP / name
    if not f.exists():
        return {}
    d = {}
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        h, label = line.split("  ", 1)
        d[label] = h
    return d


def write_manifest(name: str, m: dict[str, str]) -> None:
    (SNAP / name).write_text("".join(f"{h}  {k}\n" for k, h in sorted(m.items())), encoding="utf-8")
    (SNAP / name).chmod(0o600)


def snapshot() -> int:
    # Activation runs this on every switch AND every boot. Once a switch has
    # consumed the snapshot (`mark` wrote after.sha256), the live files are the
    # PATCHED ones — snapshotting them again would replace the originals and
    # empty `archived.txt`, and `restore` would then correctly revert nothing.
    # Only `restore` clears the baseline, so the next attempt snapshots fresh.
    if (SNAP / "after.sha256").exists():
        print(f"snapshot: {SNAP / 'after.sha256'} exists — snapshot already consumed, left alone")
        return 0
    SNAP.mkdir(parents=True, exist_ok=True)
    SNAP.chmod(0o700)
    man: dict[str, str] = {}
    for label, src, dst in targets():
        if not src.exists():
            print(f"snapshot: MISSING {src}", file=sys.stderr)
            return 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        dst.chmod(0o600)
        man[label] = sha(dst)
    write_manifest("manifest.sha256", man)
    # Self-copy: after a rollback the `ariadne-undo` wrapper is gone with the
    # generation, so the script must live outside the store next to the data it
    # restores. Take a FRESH copy every snapshot so it cannot be stale.
    self_dst = SNAP / "ariadne-undo.py"
    shutil.copy2(Path(__file__).resolve(), self_dst)
    self_dst.chmod(0o700)
    # Which generation was live when this snapshot was taken. The rollback
    # script restores only when it is rolling back TO that generation — i.e. the
    # switch being undone is the one this snapshot belongs to. An unrelated
    # failed switch must not have its runtime files reverted.
    # Prefer the generation the rebuild unit recorded as the rollback target: a
    # snapshot taken at activation time is racing the /run/current-system flip, and
    # the rollback script compares its TARGET against THIS value to decide whether
    # the snapshot is the one for the switch being undone.
    rt = Path("/run/hermes-rebuild/rollback-target")
    gen = Path(rt.read_text().strip()).resolve() if rt.exists() and rt.read_text().strip() else Path("/run/current-system").resolve()
    (SNAP / "pre-switch-generation").write_text(str(gen) + "\n", encoding="utf-8")
    (SNAP / "pre-switch-generation").chmod(0o600)
    marks = [d for d in SKILL_ARCHIVE_DIRS if (HERMES / d).exists()]
    (SNAP / "archived.txt").write_text("\n".join(marks) + "\n", encoding="utf-8")
    (SNAP / "archived.txt").chmod(0o600)
    print(f"snapshot: {len(man)} files saved under {SNAP} (0700, contents not printed); "
          f"undo script copied to {self_dst}")
    return 0


def mark() -> int:
    if (SNAP / "after.sha256").exists():
        print(f"mark: {SNAP / 'after.sha256'} already recorded — left alone")
        return 0
    man = {}
    for label, live, _ in targets():
        if not live.exists():
            print(f"mark: MISSING {live}", file=sys.stderr)
            return 1
        man[label] = sha(live)
    write_manifest("after.sha256", man)
    print(f"mark: post-switch baseline recorded for {len(man)} files")
    return 0


def state(label: str) -> str:
    """Compare the live file to the snapshot and the post-switch baseline."""
    pre = read_manifest("manifest.sha256").get(label)
    post = read_manifest("after.sha256").get(label)
    if not pre and not post:
        # No snapshot (or one written by the older, hash-less version): there is
        # nothing to compare against, and saying "changed after the switch" here
        # would be a lie -- that state only exists once a snapshot was taken.
        return "nosnap"
    for lbl, live, _ in targets():
        if lbl != label:
            continue
        if not live.exists():
            return "missing"
        h = sha(live)
        if pre and h == pre:
            return "snapshot"
        if post and h == post:
            return "after"
        return "unknown"
    return "missing"


def restore() -> int:
    force = "--force" in sys.argv
    if not (SNAP / "config").is_dir():
        print(f"restore: no snapshot at {SNAP}", file=sys.stderr)
        return 1
    n = skipped = 0
    for label, live, src in targets():
        if not src.exists():
            continue
        st = state(label)
        if st == "snapshot":
            continue  # already back where it started
        if st == "nosnap":
            print(f"restore: SKIP {live} — no snapshot entry for this file (re-run snapshot first)")
            skipped += 1
            continue
        if st == "unknown" and not force:
            print(f"restore: SKIP {live} — changed after the switch by something else "
                  f"(matches neither the snapshot nor the post-switch baseline); use --force to override")
            skipped += 1
            continue
        live.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, live)
        live.chmod(0o600)
        print(f"restore: {live} put back")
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
    print(f"restore: {n} change(s) reverted, {skipped} skipped")
    if skipped == 0:
        # Completed restore: drop the post-switch baseline so the NEXT switch
        # (or boot) takes a fresh snapshot instead of sitting on this one.
        after = SNAP / "after.sha256"
        if after.exists():
            after.unlink()
            print(f"restore: post-switch baseline cleared ({after.name}); next activation may snapshot again")
    else:
        print("restore: baseline KEPT — re-run restore (or --force) for the skipped file(s) first")
    return 0


def verify() -> int:
    counts = {"snapshot": 0, "after": 0, "unknown": 0, "missing": 0, "nosnap": 0}
    for label, live, _ in targets():
        st = state(label)
        counts[st] += 1
        if st == "unknown":
            print(f"verify: {live} CHANGED AFTER THE SWITCH by another cause "
                  f"(matches neither the snapshot nor the post-switch baseline)")
        elif st == "missing":
            print(f"verify: {live} is missing")
        elif st == "nosnap":
            print(f"verify: {live} has no snapshot entry — take a snapshot before the switch")
    print(f"verify: {counts['snapshot']} at snapshot state, {counts['after']} at post-switch state, "
          f"{counts['unknown']} changed by another cause, {counts['missing']} missing, "
          f"{counts['nosnap']} not in the snapshot")
    return 0 if counts["unknown"] == 0 and counts["missing"] == 0 else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    sys.exit({"snapshot": snapshot, "mark": mark, "restore": restore, "verify": verify}[cmd]())
