#!/usr/bin/env python3
"""Snapshot and restore ONE profile's config.yaml, for the switch that patches it.

Why this exists. A `nixos-rebuild switch --rollback` does NOT put back files that
activation patched: a worker profile's `config.yaml` is CLI-owned, the switch only
edits it. The ariadne switch had its own undo for that (seven configs, nine skill
texts, seven archived skill dirs). This switch touches ONE file — dossier's
config.yaml — and the automatic rollback MUST restore exactly that file and nothing
else: restoring the ariadne snapshot would overwrite seven configs with a copy that
predates the ariadne change that is now live and verified.

The script is COPIED NEXT TO THE SNAPSHOT by `snapshot` (self-copy), because the
convenience wrapper only exists in the new generation: after a rollback the wrapper
is gone and this file must still run. stdlib-only, works on the system python3:

  /run/current-system/sw/bin/python3 <snap>/profile-config-undo.py restore

Commands:

  snapshot   before the trigger: copy the profile's config.yaml, record its sha256,
             write the generation that was live, and drop a copy of this script
             beside the data. Never prints file contents. A NO-OP once
             `after.sha256` exists — activation runs on every switch and every boot,
             and a second snapshot would overwrite the original with the patched
             file, leaving `restore` with nothing to revert.
  mark       right after the switch: record the then-current hash as the post-switch
             baseline, so `restore` can tell "the switch changed this" from
             "something else changed it later". Also a no-op when the baseline
             exists.
  restore    put the snapshot back, unless the live file matches neither the
             snapshot nor the post-switch baseline (edited by another cause after
             the switch) — then it is skipped and says why, unless `--force`.
  verify     report the file's state against snapshot and baseline (no writes).

Order after a FAILED switch: restore FIRST, then roll the generation back, so the
rollback's gateway restart picks up the restored config.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path

HERMES = Path(os.environ.get("PROFILE_CONFIG_HERMES", "/var/lib/hermes/.hermes"))
SNAP = Path(os.environ.get("PROFILE_CONFIG_SNAP",
                          "/home/smolpanda/.hermes/profile-config-pre-switch"))
PROFILE = os.environ.get("PROFILE_CONFIG_PROFILE", "dossier")


def live_path() -> Path:
    return HERMES / "profiles" / PROFILE / "config.yaml"


def copy_path() -> Path:
    return SNAP / "config.yaml"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def pre_generation() -> Path:
    """The generation that was live BEFORE the switch this snapshot belongs to.

    The rollback script compares its TARGET (the value arm-rollback recorded right
    before the switch) against this file, so getting it wrong means the automatic
    rollback skips the restore exactly when it is needed.

    Two callers, two answers, so the caller says which one it is instead of this
    guessing:

      * before the trigger (by hand): /run/current-system IS the pre-switch
        generation, while /run/hermes-rebuild/rollback-target still holds whatever
        the PREVIOUS switch recorded.
      * at ACTIVATION, which is where the switch above takes it: /run/current-system
        has already flipped to the new generation, so rollback-target is the one to
        believe.

    `--pre-generation <path>` says "trust this file" (activation passes
    rollback-target). Without it, the live generation is used.
    """
    argv = sys.argv
    if "--pre-generation" in argv:
        idx = argv.index("--pre-generation")
        if idx + 1 < len(argv):
            p = Path(argv[idx + 1])
            if p.exists() and p.read_text().strip():
                return Path(p.read_text().strip()).resolve()
    return Path("/run/current-system").resolve()


def snapshot() -> int:
    # Activation runs this on every switch AND every boot. Once a snapshot has been
    # taken (pre.sha256 exists) or consumed and closed (after.sha256 exists), the
    # live file may already be the PATCHED one — snapshotting it again would
    # overwrite the original and leave `restore` with nothing to revert. Only a
    # completed `restore` clears both, so the next switch snapshots fresh.
    if (SNAP / "pre.sha256").exists() or (SNAP / "after.sha256").exists():
        print(f"snapshot: {SNAP} already holds a snapshot — left alone "
              f"(a completed `restore` clears it)")
        return 0
    # /run/hermes-rebuild/rollback-target is written by arm-rollback right before the
    # switch and names the generation that was live then. Prefer it: an activation
    # snapshot is racing the /run/current-system flip, and the rollback script
    # compares its TARGET against this value to decide whether this snapshot is the
    # one for the switch being undone.
    src = live_path()
    if not src.exists():
        print(f"snapshot: MISSING {src}", file=sys.stderr)
        return 1
    SNAP.mkdir(parents=True, exist_ok=True)
    SNAP.chmod(0o700)
    dst = copy_path()
    shutil.copy2(src, dst)
    dst.chmod(0o600)
    (SNAP / "pre.sha256").write_text(sha(dst) + "\n", encoding="utf-8")
    (SNAP / "pre.sha256").chmod(0o600)
    # The generation to record: the one that will be live before the switch. Activation
    # passes `--pre-generation /run/hermes-rebuild/rollback-target` (which arm-rollback
    # wrote just before the switch, and which is the exact TARGET the rollback script
    # compares against). A hand-run snapshot before the trigger passes nothing and
    # takes the live generation. See pre_generation().
    gen = pre_generation()
    (SNAP / "pre-switch-generation").write_text(str(gen) + "\n", encoding="utf-8")
    (SNAP / "pre-switch-generation").chmod(0o600)
    self_dst = SNAP / "profile-config-undo.py"
    shutil.copy2(Path(__file__).resolve(), self_dst)
    self_dst.chmod(0o700)
    print(f"snapshot: {PROFILE} config.yaml saved under {SNAP} (0700, contents not printed); "
          f"undo script copied to {self_dst}; generation {gen.name}")
    return 0


def mark() -> int:
    if (SNAP / "after.sha256").exists():
        print(f"mark: {SNAP / 'after.sha256'} already recorded — left alone")
        return 0
    live = live_path()
    if not live.exists():
        print(f"mark: MISSING {live}", file=sys.stderr)
        return 1
    (SNAP / "after.sha256").write_text(sha(live) + "\n", encoding="utf-8")
    (SNAP / "after.sha256").chmod(0o600)
    print("mark: post-switch baseline recorded")
    return 0


def read_hash(name: str) -> str:
    f = SNAP / name
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def state() -> str:
    pre, post = read_hash("pre.sha256"), read_hash("after.sha256")
    if not pre and not post:
        return "nosnap"
    live = live_path()
    if not live.exists():
        return "missing"
    h = sha(live)
    if pre and h == pre:
        return "pre"
    if post and h == post:
        return "after"
    return "unknown"


def restore() -> int:
    owner = os.environ.get("PROFILE_CONFIG_OWNER", "")
    snap = copy_path()
    if not snap.exists():
        print(f"restore: no snapshot at {SNAP}", file=sys.stderr)
        return 1
    st = state()
    if st == "pre":
        print(f"restore: {live_path()} already at the pre-switch state — nothing to do")
        return 0
    if st == "nosnap":
        print("restore: SKIP — no snapshot entry to compare against")
        return 1
    if st == "unknown" and "--force" not in sys.argv:
        print(f"restore: SKIP {live_path()} — changed after the switch by something else "
              f"(matches neither the snapshot nor the post-switch baseline); use --force")
        return 1
    live = live_path()
    live.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(snap, live)
    live.chmod(0o600)
    if owner:
        try:
            import pwd
            ent = pwd.getpwnam(owner)
            os.chown(live, ent.pw_uid, ent.pw_gid)
        except (KeyError, PermissionError):
            pass  # not root, or no such user — the file already has the right owner
    print(f"restore: {live} put back from {snap}")
    # A completed restore clears BOTH markers so the next switch, or boot, snapshots
    # again rather than sitting on a snapshot that has already been spent.
    for name in ("after.sha256", "pre.sha256"):
        marker = SNAP / name
        if marker.exists():
            marker.unlink()
            print(f"restore: {name} cleared; next snapshot may run")
    return 0


def verify() -> int:
    st = state()
    print(f"verify: {live_path()} is at state '{st}'")
    return 0 if st in ("pre", "after") else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    sys.exit({"snapshot": snapshot, "mark": mark, "restore": restore, "verify": verify}[cmd]())
