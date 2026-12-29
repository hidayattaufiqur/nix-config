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
        c.execute("create table tasks (id text, assignee text)")
        c.executemany("insert into tasks values (?, ?)", [("t_eris", "eris"), ("t_nix", "nix")])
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
    ("kanban_create", {"assignee": "nix"}, True),
    ("kanban_create", {"assignee": "eris"}, False),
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

def refused(clock, tool="kanban_complete", summary="", **metadata):
    return clock._ask_eris(tool_name=tool, args={"summary": summary, "metadata": metadata}) is not None


m = session(5)
for what, args, want in [
    ("pass", {"verdict": "PASS"}, False),
    ("pass that names an old fail", {"verdict": "PASS", "summary": "VERDICT: PASS. The earlier FAIL is fixed"}, False),
    ("pass with a fail in the same sentence", {"summary": "VERDICT: PASS, the earlier FAIL is fixed"}, False),
    ("fail in quotes", {"verdict": '"FAIL"'}, True),
    ("fail in bold", {"summary": "VERDICT: **FAIL** on 92a87ab"}, True),
    ("fail without a list", {"verdict": "FAIL"}, True),
    ("fail only in the summary", {"summary": "VERDICT: FAIL 92a87ab"}, True),
    ("fail at the start of the summary", {"summary": "FAIL on nix-config 887b282"}, True),
    ("list that is no list", {"verdict": "FAIL", "earlier_fails": "v1.md"}, True),
    ("first fail", {"verdict": "FAIL", "earlier_fails": []}, False),
    ("second fail", {"verdict": "FAIL", "earlier_fails": ["v1.md"]}, True),
    ("second fail, card of another", {"verdict": "FAIL", "earlier_fails": ["v1.md"], "eris_card": "t_nix"}, True),
    ("second fail, unknown card", {"verdict": "BLOCK", "earlier_fails": ["v1.md"], "eris_card": "t_x"}, True),
    ("second fail with eris", {"verdict": "FAIL", "earlier_fails": ["v1.md"], "eris_card": "t_eris"}, False),
    ("other tool", {"tool": "kanban_block", "verdict": "FAIL"}, False),
]:
    check(f"eris: {what}", refused(m, **args), want)
now, before = tempfile.mkstemp()[1], tempfile.mkstemp()[1]
os.utime(before, (time.time() - 3600,) * 2)
for what, earlier, want in [
    ("only its own new verdict file", [now], False),
    ("an old verdict file", [before], True),
    ("an old one and its own", [before, now], True),
    ("an earlier fail of the same commit", ["92a87ab"], True),
    ("another commit", ["e2167a8"], True),
    ("an entry that is no text", [{"file": now}], True),
]:
    check(f"eris: {what}", refused(m, verdict="FAIL", commit="92a87ab", earlier_fails=earlier), want)
check("eris: metadata as text",
      m._ask_eris(tool_name="kanban_complete", args={"metadata": '{"verdict": "FAIL", "earlier_fails": ["v1.md"]}'}) is not None, True)
check("eris: no arguments", m._ask_eris(tool_name="kanban_complete", args=None), None)
check("eris: other profile", refused(session(5, profile="nix"), verdict="FAIL"), False)
check("eris: no card", refused(session(5, run=""), verdict="FAIL"), False)
check("eris: unreadable board", refused(session(5, board=False), verdict="FAIL", earlier_fails=["v1.md"], eris_card="t_eris"), False)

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
