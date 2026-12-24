#!/usr/bin/env python3
"""Snapshot and restore the ONE profile the settings change touches, in ITS OWN folder.

Why a second undo beside `profile-config-undo.py`: that folder
(/home/smolpanda/.hermes/profile-config-pre-switch) belongs to the earlier switch and
its copy predates the vision pin and the self-learning pause. Restoring from it now
would take both back off. So this change keeps its own snapshot here, at
/home/smolpanda/.hermes/profile-settings-pre-switch, and the rollback script that
names THIS folder restores exactly two things and nothing else:

  * the profile's config.yaml, as it was before the first patch;
  * the profile's gateway.json — recorded as ABSENT on the first run, because the
    file did not exist before this change. `restore` deletes it again.

Two flaws of the older undo script are deliberately not repeated:
  * it kept its markers when the live file was ALREADY back at the snapshot, so a
    second try after a refused patch needed --force. Here `restore` always finishes
    (it clears the markers when the file is already at the pre state);
  * it skipped a file whose content matched neither hash as "unknown", which meant
    an edit by another cause after the switch silently blocked the undo. Here an
    unknown file is restored as well, and the line says so.

The script copies itself next to the snapshot, because after a rollback the wrapper
is gone and this file must still run (system python3, stdlib only, no PyYAML):
  /run/current-system/sw/bin/python3 \
    /home/smolpanda/.hermes/profile-settings-pre-switch/profile-settings-snapshot.py restore
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path

HERMES = Path(os.environ.get("PROFILE_SETTINGS_HERMES", "/var/lib/hermes/.hermes"))
SNAP = Path(os.environ.get("PROFILE_SETTINGS_SNAP",
                           "/home/smolpanda/.hermes/profile-settings-pre-switch"))
PROFILE = os.environ.get("PROFILE_SETTINGS_PROFILE", "dossier")


def prof_dir() -> Path:
    return HERMES / "profiles" / PROFILE


def cfg_live() -> Path:
    return prof_dir() / "config.yaml"


def gw_live() -> Path:
    return prof_dir() / "gateway.json"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def markers_present() -> bool:
    return (SNAP / "pre.sha256").exists() or (SNAP / "after.sha256").exists()


def snapshot() -> int:
    """Record the pre-switch pair. A no-op once a snapshot is spent or complete:
    activation runs on every switch AND boot, and a second copy of an
    already-patched file would leave `restore` nothing to revert."""
    if markers_present():
        print(f"snapshot: {SNAP} already holds a snapshot — left alone "
              f"(a completed `restore` clears it)")
        return 0
    src = cfg_live()
    if not src.exists():
        print(f"snapshot: MISSING {src}", file=sys.stderr)
        return 1
    SNAP.mkdir(parents=True, exist_ok=True)
    SNAP.chmod(0o700)
    shutil.copy2(src, SNAP / "config.yaml")
    (SNAP / "config.yaml").chmod(0o600)
    (SNAP / "pre.sha256").write_text(sha(SNAP / "config.yaml") + "\n", encoding="utf-8")
    (SNAP / "pre.sha256").chmod(0o600)

    gw = gw_live()
    if gw.exists():
        shutil.copy2(gw, SNAP / "gateway.json")
        (SNAP / "gateway.json").chmod(0o600)
        (SNAP / "gateway.absent").unlink(missing_ok=True)
        gw_note = "present"
    else:
        (SNAP / "gateway.json").unlink(missing_ok=True)
        (SNAP / "gateway.absent").write_text("gateway.json did not exist before this change\n",
                                              encoding="utf-8")
        (SNAP / "gateway.absent").chmod(0o600)
        gw_note = "absent"

    # The generation that was live BEFORE this switch. At activation /run/current-system
    # has already flipped, so the caller passes what arm-rollback recorded.
    gen = Path("/run/current-system").resolve()
    if "--pre-generation" in sys.argv:
        idx = sys.argv.index("--pre-generation")
        if idx + 1 < len(sys.argv):
            p = Path(sys.argv[idx + 1])
            if p.exists() and p.read_text().strip():
                gen = Path(p.read_text().strip()).resolve()
    (SNAP / "pre-switch-generation").write_text(str(gen) + "\n", encoding="utf-8")
    (SNAP / "pre-switch-generation").chmod(0o600)

    self_dst = SNAP / "profile-settings-snapshot.py"
    shutil.copy2(Path(__file__).resolve(), self_dst)
    self_dst.chmod(0o700)
    print(f"snapshot: {PROFILE} config.yaml saved under {SNAP} (0700, contents not printed), "
          f"gateway.json was {gw_note}; generation {gen.name}")
    return 0


def mark() -> int:
    if (SNAP / "after.sha256").exists():
        print(f"mark: {SNAP / 'after.sha256'} already recorded — left alone")
        return 0
    live = cfg_live()
    if not live.exists():
        print(f"mark: MISSING {live}", file=sys.stderr)
        return 1
    (SNAP / "after.sha256").write_text(sha(live) + "\n", encoding="utf-8")
    (SNAP / "after.sha256").chmod(0o600)
    print("mark: post-switch baseline recorded")
    return 0


def restore() -> int:
    snap = SNAP / "config.yaml"
    if not snap.exists():
        print(f"restore: no snapshot at {SNAP}", file=sys.stderr)
        return 1
    if not (SNAP / "pre.sha256").exists() and not (SNAP / "after.sha256").exists():
        print("restore: nothing recorded — a snapshot was never taken", file=sys.stderr)
        return 1

    live = cfg_live()
    pre = sha(snap)
    already = live.exists() and sha(live) == pre
    if already:
        print(f"restore: {live} already at the pre-switch state — nothing to copy")
    else:
        if live.exists() and (SNAP / "after.sha256").exists() \
                and sha(live) not in (pre, (SNAP / "after.sha256").read_text().strip()):
            print("restore: note — the live file was edited after the switch and matches "
                  "neither hash; restoring the snapshot anyway")
        live.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap, live)
        live.chmod(0o600)
        print(f"restore: {live} put back from {snap}")

    gw = gw_live()
    if (SNAP / "gateway.absent").exists():
        if gw.exists():
            gw.unlink()
            print(f"restore: {gw} removed (it did not exist before this change)")
        else:
            print(f"restore: {gw} already absent")
    elif (SNAP / "gateway.json").exists():
        if not gw.exists() or sha(gw) != sha(SNAP / "gateway.json"):
            shutil.copy2(SNAP / "gateway.json", gw)
            gw.chmod(0o600)
            print(f"restore: {gw} put back from the snapshot")

    # A completed restore clears BOTH markers so a retry works and the next switch /
    # boot snapshots fresh (the older script kept them when nothing needed copying).
    for name in ("after.sha256", "pre.sha256"):
        m = SNAP / name
        if m.exists():
            m.unlink()
            print(f"restore: {name} cleared")
    print("restore: done")
    return 0


def verify() -> int:
    if not (SNAP / "pre.sha256").exists() and not (SNAP / "after.sha256").exists():
        print("verify: no snapshot recorded")
        return 1
    pre = (SNAP / "pre.sha256").read_text().strip()
    post = (SNAP / "after.sha256").read_text().strip() if (SNAP / "after.sha256").exists() else ""
    live = cfg_live()
    if not live.exists():
        print("verify: live config.yaml missing")
        return 1
    h = sha(live)
    state = "pre" if h == pre else "after" if h == post else "unknown"
    gw_state = "absent" if (SNAP / "gateway.absent").exists() else "present"
    print(f"verify: {live} is at state '{state}'; gateway.json was {gw_state} before; "
          f"now {'present' if gw_live().exists() else 'absent'}")
    return 0 if state in ("pre", "after") else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    sys.exit({"snapshot": snapshot, "mark": mark, "restore": restore, "verify": verify}[cmd]())
