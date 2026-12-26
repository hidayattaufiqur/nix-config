"""Run: python3 hosts/smolpanda/review-clock/selftest.py"""
import importlib.util
import os
import sqlite3
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
bad = 0


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check(what, got, want):
    global bad
    if got != want:
        bad += 1
        print(f"WRONG {what}: {got!r}, expected {want!r}")


def session(minutes_used, limit=20, profile="janus", run="1", board=True):
    d = tempfile.mkdtemp()
    db = f"{d}/kanban.db"
    if board:
        c = sqlite3.connect(db)
        c.execute("create table task_runs (id integer, started_at integer, max_runtime_seconds integer)")
        c.execute("insert into task_runs values (1, ?, ?)", (time.time() - minutes_used * 60, limit and limit * 60))
        c.execute("insert into task_runs values (2, ?, ?)", (time.time(), limit and limit * 60))
        c.commit()
        c.close()
    for k, v in {"HERMES_KANBAN_DB": db, "HERMES_KANBAN_RUN_ID": run, "HERMES_PROFILE": profile, "HERMES_HOME": ""}.items():
        os.environ[k] = v
    return load("__init__")


def blocked(clock, tool, **args):
    return clock._stop_checks(tool_name=tool, args=args, task_id="t") is not None


m = session(7)
check("line", m._show_time(tool_name="terminal", result="out"), "out\n[time: 7 of 20 min used, 13 left]")
check("early command", blocked(m, "terminal", command="ls"), False)
check("result that is no text", m._show_time(result={"a": 1}), None)

m = session(15.1)
check("late line", "Finish now" in m._show_time(result="x"), True)
for tool, args, want in [
    ("terminal", {"command": "ls"}, True),
    ("terminal", {"command": "echo x > /home/smolpanda/hermes-work/a-janus.md; ls"}, True),
    ("execute_code", {"code": "1"}, True),
    ("read_file", {"path": "/x/a-janus.md"}, True),
    ("write_file", {"path": "/etc/x.md", "content": ""}, True),
    ("write_file", {"content": ""}, True),
    ("write_file", {"path": "/home/smolpanda/hermes-work/a-janus.md", "content": ""}, False),
    ("write_file", {"path": "/home/smolpanda/hermes-work/a-janus-2.md", "content": ""}, False),
    ("write_file", {"path": "/home/smolpanda/hermes-work/a-janus-2.sh", "content": ""}, True),
    ("write_file", {"path": "/home/smolpanda/hermes-work/a-janus-notes.md", "content": ""}, True),
    ("write_file", {"path": "verdict.md", "content": ""}, False),
    ("kanban_complete", {}, False),
    ("kanban_create", {}, True),
]:
    check(f"late {tool} {args}", blocked(m, tool, **args), want)
check("late, no arguments", m._stop_checks(tool_name="terminal", args=None) is not None, True)

check("second run starts again", blocked(session(19, run="2"), "terminal", command="ls"), False)
check("10 minute limit", blocked(session(8, limit=10), "terminal", command="ls"), True)
check("other profile is not blocked", blocked(session(19, profile="default"), "terminal", command="ls"), False)
for name, how in {"no limit": {"limit": None}, "no card": {"run": ""}, "bad run": {"run": "x"},
                  "unknown run": {"run": "9"}, "no board": {"board": False}}.items():
    m = session(19, **how)
    check(name, (m._show_time(result="x"), blocked(m, "terminal", command="ls")), (None, False))

patch = load("worker-patch").patch
for name, text in {
    "empty list": "a: 1\nplugins:\n  enabled: []\n  disabled:\n  - ponytail\nb: 2\n",
    "list": "a: 1\nplugins:\n  enabled:\n  - other\n  disabled: []\nb: 2\n",
    "no enabled": "plugins:\n  disabled: []\nb: 2\n",
    "no plugins": "a: 1\n",
}.items():
    new = patch(text)
    check(f"patch {name}: in the list", "  enabled:\n  - review-clock\n" in new, True)
    check(f"patch {name}: rest kept", all(l in new for l in text.splitlines() if "enabled" not in l), True)
    check(f"patch {name}: twice is the same", patch(new), new)

print("all right" if not bad else f"{bad} wrong")
raise SystemExit(bad > 0)
