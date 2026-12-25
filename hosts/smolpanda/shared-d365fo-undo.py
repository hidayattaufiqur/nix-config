#!/usr/bin/env python3
"""Snapshot / restore what THIS switch moves outside Nix: the archived skill dirs and
atlas' config.yaml.

Why its own undo beside `profile-config-undo.py`, `profile-settings-snapshot.py` and
the ariadne one: every existing snapshot belongs to an EARLIER switch and its restore
path must not put those older files back (they are applied and verified). This change
touches a different set:

  1. every local skill dir the archive step moves to `.archive/<name>-20261225`, in
     all seven profiles;
  2. atlas' config.yaml, which the activation adds the second `skills.external_dirs`
     entry to (the default profile's config.yaml is Nix-generated, so a generation
     rollback restores it by itself).

A `nixos-rebuild switch --rollback` does NOT put either back: the moved dirs are
runtime tree state and atlas' config.yaml is CLI-owned. So a failed-enough-to-roll-back
switch would leave atlas pointing at a tree that no longer holds those skills and the
archived copies stuck in `.archive`. That is what this returns.

  snapshot   before the switch: copy atlas' config.yaml, record sha256, note which
             live dirs exist (so a completed restore only puts back what THIS switch
             moved), write the pre-switch generation, and self-copy this script next
             to the data. NO-OP once `after.sha256` exists: activation runs on every
             switch and boot, and a second snapshot would overwrite the original with
             the already-patched file.
  mark       after the switch: record the post-switch baseline hash (also a no-op if
             present) and the archived dirs that were actually moved.
  restore    put atlas' config.yaml back and move each recorded archive out of
             `.archive` into the live spot again, when the live spot is empty. The
             dirs are matched by the recorded name + date, never by deleting the
             archive: nothing is ever removed here, only moved back.
  verify     report state against the snapshot and the baseline (no writes).

Order after a FAILED switch: restore FIRST, then roll the generation back, so the
rollback's gateway restart picks up the restored config. Same as the two other undos.
Self-copied because after a rollback this file is gone with the generation.

  /run/current-system/sw/bin/python3 \
    /home/smolpanda/.hermes/shared-d365fo-pre-switch/shared-d365fo-undo.py restore
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path

HERMES = Path(os.environ.get("SHARED_D365FO_HERMES", "/var/lib/hermes/.hermes"))
SNAP = Path(os.environ.get("SHARED_D365FO_SNAP",
                           "/home/smolpanda/.hermes/shared-d365fo-pre-switch"))
ARCHIVE_DATE = os.environ.get("SHARED_D365FO_DATE", "20261225")
PROFILES = ["default", "atlas", "dossier", "eris", "janus", "nix", "pandr"]

# The names the archive step can move, given by the activation from hermes.nix
# (`sharedD365foSkillNames` plus the third-party stub). Matched by name, never by
# prefix: `d365fo-source-access` starts with the same letters and must NOT be
# recorded here, or a rollback would move a skill this switch never touched.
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
THIRD_PARTY_NAMES = ["d365-fo-developer"]


def archive_names() -> list[str]:
    args = sys.argv
    if "--names" in args:
        idx = args.index("--names")
        if idx + 1 < len(args):
            got = [n for n in args[idx + 1].replace(",", " ").split() if n]
            if got:
                return got
    return SHARED_NAMES + THIRD_PARTY_NAMES

CFG_PROFILE = "atlas"


def cfg_path(profile: str) -> Path:
    return HERMES / "config.yaml" if profile == "default" else HERMES / "profiles" / profile / "config.yaml"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def skills_root(profile: str) -> Path:
    return HERMES / "skills" if profile == "default" else HERMES / "profiles" / profile / "skills"


def live_archive_dirs() -> list[str]:
    """Relative paths of every `<name>-<date>` present under a profile's .archive.

    Recorded, not compared by name: the only dirs this switch may move back are the
    ones whose archive FOLDER it created. A date's archive from an earlier switch is
    never touched.
    """
    out: list[str] = []
    for profile in PROFILES:
        root = skills_root(profile)
        arch = root / ".archive"
        if not arch.is_dir():
            continue
        for d in sorted(arch.glob(f"*-{ARCHIVE_DATE}")):
            if d.is_dir():
                out.append(d.relative_to(HERMES).as_posix())
    return out


def archived_moves() -> list[dict[str, str]]:
    """Map each archived dir to the live spot it came from.

    Read from the inscription the archive step leaves nowhere, so this is derived by
    NAME: `.archive/<name>-<date>` -> the live copy is a dir with that name somewhere
    under the same profile's skills dir. The pre-switch manifest records the live
    paths (`pre-live.txt`), which is exact: the archive step only ever moves a dir it
    found by name, and the snapshot is taken before that.
    """
    f = SNAP / "pre-live.txt"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        live_rel, arch_rel = line.split("|", 1)
        out.append({"live": live_rel, "archive": arch_rel})
    return out


def snapshot() -> int:
    if (SNAP / "pre.sha256").exists() or (SNAP / "after.sha256").exists():
        print(f"snapshot: {SNAP} already holds a snapshot — left alone "
              f"(a completed `restore` clears it)")
        return 0
    src = cfg_path(CFG_PROFILE)
    if not src.exists():
        print(f"snapshot: MISSING {src}", file=sys.stderr)
        return 1
    SNAP.mkdir(parents=True, exist_ok=True)
    SNAP.chmod(0o700)
    shutil.copy2(src, SNAP / "config.yaml")
    (SNAP / "config.yaml").chmod(0o600)
    (SNAP / "pre.sha256").write_text(sha(SNAP / "config.yaml") + "\n", encoding="utf-8")
    (SNAP / "pre.sha256").chmod(0o600)
    rt = Path("/run/hermes-rebuild/rollback-target")
    gen = Path(rt.read_text().strip()).resolve() if rt.exists() and rt.read_text().strip() else Path("/run/current-system").resolve()
    (SNAP / "pre-switch-generation").write_text(str(gen) + "\n", encoding="utf-8")
    (SNAP / "pre-switch-generation").chmod(0o600)
    # Which live dirs exist BEFORE the switch: this is the exact list the archive step
    # will move. The archive target is derived the same way the step derives it.
    names = set(archive_names())
    lines = []
    for profile in PROFILES:
        root = skills_root(profile)
        if not root.is_dir():
            continue
        for dirpath, dirnames, _ in os.walk(root):
            here = Path(dirpath)
            if ".archive" in here.parts:
                continue
            if here.name in names:
                arch = skills_root(profile) / ".archive" / f"{here.name}-{ARCHIVE_DATE}"
                if not arch.exists():
                    lines.append(f"{here.relative_to(HERMES).as_posix()}|{arch.relative_to(HERMES).as_posix()}")
                dirnames[:] = []
    (SNAP / "pre-live.txt").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    (SNAP / "pre-live.txt").chmod(0o600)
    self_dst = SNAP / "shared-d365fo-undo.py"
    shutil.copy2(Path(__file__).resolve(), self_dst)
    self_dst.chmod(0o700)
    print(f"snapshot: {CFG_PROFILE} config.yaml + {len(lines)} live skill dir(s) saved under {SNAP} "
          f"(0700, contents not printed); undo script copied to {self_dst}; generation {gen.name}")
    return 0


def mark() -> int:
    if (SNAP / "after.sha256").exists():
        print(f"mark: {SNAP / 'after.sha256'} already recorded — left alone")
        return 0
    live = cfg_path(CFG_PROFILE)
    if not live.exists():
        print(f"mark: MISSING {live}", file=sys.stderr)
        return 1
    (SNAP / "after.sha256").write_text(sha(live) + "\n", encoding="utf-8")
    (SNAP / "after.sha256").chmod(0o600)
    moved = live_archive_dirs()
    (SNAP / "archived.txt").write_text("\n".join(moved) + ("\n" if moved else ""), encoding="utf-8")
    (SNAP / "archived.txt").chmod(0o600)
    print(f"mark: post-switch baseline recorded; {len(moved)} archive dir(s) from this switch")
    return 0


def read_hash(name: str) -> str:
    f = SNAP / name
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def state() -> str:
    pre, post = read_hash("pre.sha256"), read_hash("after.sha256")
    if not pre and not post:
        return "nosnap"
    live = cfg_path(CFG_PROFILE)
    if not live.exists():
        return "missing"
    h = sha(live)
    if pre and h == pre:
        return "pre"
    if post and h == post:
        return "after"
    return "unknown"


def restore() -> int:
    force = "--force" in sys.argv
    snap = SNAP / "config.yaml"
    if not snap.exists():
        print(f"restore: no snapshot at {SNAP}", file=sys.stderr)
        return 1
    st = state()
    n = 0
    if st == "pre":
        print(f"restore: {cfg_path(CFG_PROFILE)} already at the pre-switch state — nothing to do")
    elif st == "nosnap":
        print("restore: SKIP config — no snapshot entry to compare against")
    elif st == "unknown" and not force:
        print(f"restore: SKIP {cfg_path(CFG_PROFILE)} — changed after the switch by something else "
              f"(matches neither the snapshot nor the post-switch baseline); use --force")
    else:
        live = cfg_path(CFG_PROFILE)
        live.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap, live)
        live.chmod(0o600)
        print(f"restore: {live} put back from {snap}")
        n += 1

    # Move each dir this switch archived back to the live spot, only when it is still
    # absent there. The archive is moved, never deleted: a dir that does not come back
    # stays in .archive where it was.
    for m in archived_moves():
        arch = HERMES / m["archive"]
        live = HERMES / m["live"]
        if arch.is_dir() and not live.exists():
            live.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(arch), str(live))
            print(f"restore: {live} moved back out of .archive")
            n += 1
        elif not arch.is_dir():
            print(f"restore: SKIP {m['archive']} — archive dir not present")
    print(f"restore: {n} change(s) reverted")
    if st != "unknown" or force:
        for name in ("after.sha256", "pre.sha256"):
            marker = SNAP / name
            if marker.exists():
                marker.unlink()
                print(f"restore: {name} cleared; next snapshot may run")
    else:
        print("restore: baseline KEPT — re-run restore (or --force) first")
    return 0


def verify() -> int:
    st = state()
    missing = [m["live"] for m in archived_moves() if not (HERMES / m["live"]).exists()
               and (HERMES / m["archive"]).is_dir()]
    print(f"verify: {cfg_path(CFG_PROFILE)} is at state '{st}'; "
          f"{len(missing)} archived dir(s) still in .archive")
    for m in missing:
        print(f"verify: {m} is still archived")
    return 0 if st in ("pre", "after") else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    sys.exit({"snapshot": snapshot, "mark": mark, "restore": restore, "verify": verify}[cmd]())
