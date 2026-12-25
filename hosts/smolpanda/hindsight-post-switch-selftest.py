#!/usr/bin/env python3
"""Selftest for hindsight-post-switch.py's dispatcher-owner check.

Run: python3 hosts/smolpanda/hindsight-post-switch-selftest.py

No framework, no network, no root, no systemd: `unit_prop` is replaced by a
dict lookup and the "holder" is a real `flock` taken by a child process on a
fresh temp file. That is the point — /proc/locks is the kernel's record, and the
parsing of it is what this suite must exercise rather than a stub of it.

Cases:
  1. missing holder     -> fails, message names the lock
  2. wrong holder       -> fails, message names holder pid and the MainPID
  3. right holder       -> passes
  4. holder, MainPID 0  -> fails (unit not running)
  5. late holder        -> a holder that appears after the first poll passes

The module is loaded straight from this directory so the suite tests the file
the unit will run, not a copy.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE = HERE / "hindsight-post-switch.py"

HOLDER = """
import fcntl, sys, time
fh = open(sys.argv[1], "a+")
fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
sys.stdout.write("ok\\n"); sys.stdout.flush()
time.sleep(300)
"""


def load_module():
    spec = importlib.util.spec_from_file_location("hindsight_post_switch", MODULE)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {MODULE}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hold_lock(path: str) -> subprocess.Popen:
    p = subprocess.Popen([sys.executable, "-c", HOLDER, path], stdout=subprocess.PIPE)
    assert p.stdout is not None
    p.stdout.readline()  # "ok" -> the lock is held
    p.stdout.close()
    return p


def stop(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        proc.kill()
        proc.wait(timeout=10)
    except Exception:
        pass


def main() -> int:
    mod = load_module()
    failures = []

    def set_main_pid(value: str) -> None:
        mod.__dict__["unit_prop"] = lambda unit, prop: value if prop == "MainPID" else ""

    def check(name, cond, detail=""):
        print(f"{'ok  ' if cond else 'FAIL'} {name}" + (f" — {detail}" if detail else ""))
        if not cond:
            failures.append(name)

    tmpdir = tempfile.mkdtemp(prefix="dispatcher-owner-")
    lock = os.path.join(tmpdir, ".dispatcher.lock")
    open(lock, "w").close()
    holder = None
    try:
        # 1. no holder at all
        set_main_pid("424242")
        ok, detail = mod.dispatcher_owner_ok(lock, "hermes-agent.service", 0)
        check("missing holder fails", ok is False, detail or "")
        check("missing holder names the lock", lock in detail, detail or "")

        # 2. a holder that is NOT the unit's MainPID
        holder = hold_lock(lock)
        set_main_pid("424242")
        ok, detail = mod.dispatcher_owner_ok(lock, "hermes-agent.service", 0)
        check("wrong holder fails", ok is False, detail or "")
        check("wrong holder names the holder pid", str(holder.pid) in detail, detail or "")
        check("wrong holder names the expected MainPID", "424242" in detail, detail or "")

        # 3. the same holder, and the unit's MainPID is that holder
        set_main_pid(str(holder.pid))
        ok, detail = mod.dispatcher_owner_ok(lock, "hermes-agent.service", 0)
        check("right holder passes", ok is True, detail or "")
        check("right holder names the pid", str(holder.pid) in detail, detail or "")

        # 4. the unit is not running while somebody holds the lock
        set_main_pid("0")
        ok, detail = mod.dispatcher_owner_ok(lock, "hermes-agent.service", 0)
        check("holder but MainPID 0 fails", ok is False, detail or "")
        stop(holder)
        holder = None

        # 5. late holder: the lock is taken after the check starts (wait covers it)
        late = {}

        def unit_prop(unit, prop):
            return str(late.get("pid") or "424242") if prop == "MainPID" else ""

        mod.__dict__["unit_prop"] = unit_prop
        import threading

        def take_late():
            time.sleep(1.2)
            proc = hold_lock(lock)
            late["pid"] = proc.pid
            late["proc"] = proc

        t = threading.Thread(target=take_late, daemon=True)
        t.start()
        ok, detail = mod.dispatcher_owner_ok(lock, "hermes-agent.service", 6)
        t.join(timeout=3)
        check("late holder passes within the wait", ok is True, detail or "")
        stop(late.get("proc"))
    finally:
        stop(holder)
        shutil.rmtree(tmpdir, ignore_errors=True)

    print()
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        return 1
    print("all dispatcher-owner checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
