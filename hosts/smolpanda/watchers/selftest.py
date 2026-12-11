#!/usr/bin/env python3
"""Self-check for the proactive watcher core. Run: python3 selftest.py

No framework: assert-based, offline, no network.

WHERE THE MODULES COME FROM. This file lives in nix-config but tests the scripts
that live in the enigma harness repo, so it is not runnable from its own
directory. Resolution order:

  1. WATCHERS_BIN=<dir>           explicit override (CI, or any checkout layout)
  2. $ENIGMA/hermes/scripts/nix-installed, ENIGMA defaulting to ~/Fun/Projects/enigma
  3. alongside this file          if someone copied the scripts next to it
  4. /var/lib/hermes/watchers/bin the deployed copies

Source tree BEFORE deployed copies on purpose: this suite exists to gate a change
before it ships. Pointing it at the deployed copies would test yesterday's code
and report a green that says nothing about the diff under review (or a red that
looks like a regression in work that hasn't landed yet).

Failing all four it says so and exits 2 rather than dying on a bare
ModuleNotFoundError — a suite that cannot say why it did not run is the same as
no suite. `--where` prints the directory it resolved.
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _resolve_watchers_bin(verbose=False):
    """Directory holding watcher_core.py / check_*.py, or None."""
    candidates = []
    explicit = os.environ.get("WATCHERS_BIN")
    if explicit:
        candidates.append(explicit)
    # Source tree first: this gates a change BEFORE it ships.
    enigma = os.environ.get("ENIGMA", os.path.expanduser("~/Fun/Projects/enigma"))
    candidates.append(os.path.join(enigma, "hermes", "scripts", "nix-installed"))
    candidates.append(HERE)
    candidates.append("/var/lib/hermes/watchers/bin")

    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "watcher_core.py")):
            return os.path.abspath(c)
    if verbose:
        print("selftest: could not find watcher_core.py. Looked in:", file=sys.stderr)
        for c in candidates:
            print(f"  - {c}", file=sys.stderr)
        print("Set WATCHERS_BIN=<dir> to point at the scripts (enigma "
              "hermes/scripts/nix-installed, or /var/lib/hermes/watchers/bin).",
              file=sys.stderr)
    return None


WATCHERS_BIN = _resolve_watchers_bin(verbose=True)
if WATCHERS_BIN is None:
    sys.exit(2)
if "--where" in sys.argv:
    print(WATCHERS_BIN)
    sys.exit(0)
sys.path.insert(0, WATCHERS_BIN)

STATE = tempfile.mkdtemp(prefix="watchers-selftest-")
os.environ["WATCHERS_STATE_DIR"] = STATE
os.environ["WATCHERS_JOBS_DIR"] = os.path.join(STATE, "jobs")

import watcher_core as w  # noqa: E402


def test_make_key_strips_numbers():
    a = w.make_key("Burn 251% on TW - PowerBI report")
    b = w.make_key("Burn 253% on TW - PowerBI report")
    c = w.make_key("Burn 253% on Altel")
    assert a == b, "a creeping percentage must not change the key"
    assert a != c, "a different subject must change the key"


def test_duplicate_number_stripping_is_global():
    # Two different numbers in one finding still collapse — that is intended:
    # the identity is the finding, not its readings.
    assert w.make_key("67% of 100 used") == w.make_key("68% of 200 used")


def test_day_scoping():
    d1 = w.make_key("overdue task", "2026-11-28")
    d2 = w.make_key("overdue task", "2026-11-29")
    assert d1 != d2, "day scoping must make the same finding re-alert next day"
    assert d1.startswith("2026-11-28|")


def test_state_roundtrip_and_dedupe():
    state = w.load_state("t1")
    assert state["_sent_keys"] == []
    key = w.make_key("x", w.today_wib())
    assert not w.already_sent(state, key)
    w.mark_sent(state, key)
    w.save_state("t1", state)

    again = w.load_state("t1")
    assert w.already_sent(again, key), "a saved key must suppress the next run"
    w.mark_sent(again, key)
    assert again["_sent_keys"].count(key) == 1, "marking twice must not duplicate"



def test_weekly_period_is_stable_across_the_week():
    # Whatever day it is now, the weekly scope must be the same string all week
    # and different from the daily one — otherwise a "weekly" nag fires daily.
    weekly = w.period_wib("week")
    daily = w.period_wib("day")
    assert weekly == w.period_wib("week"), "weekly scope must be deterministic"
    from datetime import datetime as _dt
    weekday = _dt.strptime(weekly, "%Y-%m-%d").weekday()
    assert weekday == 0, f"weekly scope must be a Monday, got weekday {weekday}"
    # A standing finding keyed weekly must survive state pruning (needs a date).
    key = w.make_key("burn prj:x", weekly)
    doc = {"_sent_keys": [key]}
    w.save_state("periodtest", doc)
    assert key in w.load_state("periodtest")["_sent_keys"], "weekly key must survive pruning"


def test_unknown_period_rejected():
    try:
        w.period_wib("month")
    except ValueError:
        return
    raise AssertionError("an unknown period unit must raise, not silently pass")


def test_copy_example_roundtrip():
    # Isolated state: this writes files, and a leaked example would otherwise
    # show up in the spool test's payload assertion.
    saved = w.STATE_DIR, w.EXAMPLES_FILE
    tmp = tempfile.mkdtemp(prefix="watchers-examples-")
    w.STATE_DIR = __import__("pathlib").Path(tmp)
    w.EXAMPLES_FILE = w.STATE_DIR / "copy-examples.jsonl"
    try:
        _assert_copy_example_roundtrip()
    finally:
        w.STATE_DIR, w.EXAMPLES_FILE = saved


def _assert_copy_example_roundtrip():
    assert w.record_example("Burn 251% on X", "x is at 251%, raise the estimate?") is True
    got = w.recent_examples(5)
    assert got, "a recorded example must come back"
    assert got[-1]["after"].startswith("x is at 251%")
    assert w.record_example("same", "same") is False, "an unchanged line is not a correction"
    assert w.record_example("", "x") is False, "an empty before is not a correction"


def test_interest_score_ranks_his_stack_above_noise():
    import importlib
    radar = importlib.import_module("check_radar")
    on_topic, _ = radar.interest_score("Show HN: A local MCP server for SQLite")
    nix, matched = radar.interest_score("NixOS 26.05 released")
    off_topic, _ = radar.interest_score("Attention Kmart shoppers music over the PA")
    assert on_topic >= 6, on_topic
    # "nixos" must not also score as "nix": one word, one contribution.
    assert matched == ["nixos"], matched
    assert nix == 4, nix
    assert off_topic == 0, off_topic
    assert on_topic > off_topic


def test_feed_first_contact_backfills_then_goes_quiet():
    """Installing a feed must not replay its history, but must not mute it either."""
    import importlib
    radar = importlib.import_module("check_radar")
    state = {}
    slug = "demo_feed"

    items = [("One", "http://x/1", ""), ("Two", "http://x/2", "")]
    flag = w.make_key(f"feedbackfill {slug}")
    assert not w.already_sent(state, flag), "fresh state looks unbackfilled"
    for title, link, _ in items:
        w.mark_sent(state, w.make_key(f"feed {slug} {link}"))
    w.mark_sent(state, flag)
    assert w.already_sent(state, flag), "flag must survive as its own hashed key"
    assert w.already_sent(state, w.make_key(f"feed {slug} http://x/1"))


def test_free_blocks_skips_booked_time():
    import importlib
    from datetime import datetime, time
    brief = importlib.import_module("check_briefing")
    day = datetime(2026, 11, 30).date()
    def ev(h1, m1, h2, m2):
        return {"_start": datetime(2026, 11, 30, h1, m1, tzinfo=w.WIB),
                "_end": datetime(2026, 11, 30, h2, m2, tzinfo=w.WIB)}
    gaps = brief.free_blocks([ev(10, 0, 12, 0), ev(13, 0, 14, 0)], day)
    assert gaps[0][0].hour == brief.DAY_START
    assert gaps[0][1].hour == 10, gaps
    # 12:00-13:00 is exactly MIN_FREE_MIN by default and must count as free
    assert any(a.hour == 12 and b.hour == 13 for a, b in gaps), gaps
    assert gaps[-1][1].hour == brief.DAY_END


def test_horizon_fires_once_per_milestone_and_degrades_late():
    """A milestone must fire when passed, not only on the exact day.

    Exact matching loses the alert permanently if the box was off or the tick
    failed on the one day it matched. Silence is the wrong failure direction for
    a deadline.
    """
    import importlib
    hz = importlib.import_module("check_horizon")
    from datetime import date, timedelta

    today = date(2026, 12, 3)
    item = {"title": "sample deadline", "date": date(2026, 12, 9),
            "kind": "deadline", "source": "curated", "note": "", "action": "do the thing"}

    # 6 days out has passed both the 14 and the 7 milestone. The FIRST one crossed
    # is the largest passed value, which is what gets recorded as sent.
    due = [m for m in hz.MILESTONES if m >= 6]
    assert due == [14, 7], due
    assert max(due) == 14, max(due)

    # 0 days out is always due.
    assert 0 not in due

    # 20 days out is inside the horizon but past no milestone: silent.
    assert not [m for m in hz.MILESTONES if m >= 20]

    line = hz.render(item, 6)
    assert line.startswith("[notifications] ")
    assert "sample deadline" in line
    assert "2026-12-09" in line

    # A birthday goes to notifications (it needs a human action), a generic date
    # goes to digest.
    bday = {"title": "sample birthday", "date": date(2026, 12, 4), "kind": "birthday",
            "source": "calendar", "note": ""}
    assert hz.render(bday, 1).startswith("[notifications] ")
    generic = {"title": "Some conference", "date": date(2026, 12, 4), "kind": "date",
               "source": "calendar", "note": ""}
    assert hz.render(generic, 1).startswith("[digest] ")

    # WFO blocks are commitments, not milestones.
    assert hz.SKIP_PATTERNS.search("Working from Office")
    assert not hz.SKIP_PATTERNS.search("Sister's birthday")


def test_ods_age_threshold_knows_the_sync_schedule():
    """Overnight the snapshot is legitimately old; only work hours can prove a break.

    The sync runs hourly 08:00-20:00 WIB. With a flat 3h threshold a healthy box
    alerted every night around 22:00, which is the alert fatigue that gets a lane
    muted.
    """
    import importlib
    from datetime import datetime, timezone
    cd = importlib.import_module("check_deadlines")

    def thr(h):
        return cd._ods_threshold_h(datetime(2026, 12, 3, h, 5, tzinfo=cd.WIB).astimezone(timezone.utc))

    # Overnight: 12h gap is normal, so the threshold must exceed it.
    for h in (0, 4, 7, 21, 23):
        assert thr(h) > 12, (h, thr(h))

    # Work hours: 3h with an hourly sync is unambiguous.
    for h in (8, 13, 20):
        assert thr(h) == cd.MAX_ODS_AGE_H, (h, thr(h))


def test_ttl_prunes_old_keys():
    state = w.load_state("t2")
    state["_sent_keys"] = ["2020-01-01|deadbeef", f"{w.today_wib()}|keepme"]
    w.save_state("t2", state)
    keys = w.load_state("t2")["_sent_keys"]
    assert "2020-01-01|deadbeef" not in keys, "keys older than 14d must be pruned"
    assert any(k.endswith("keepme") for k in keys)


def test_every_deadline_lane_runs_without_a_nameerror():
    """A rename that misses one branch must fail here, not in production.

    The T-24h path only runs when a task is due within a day, so a live smoke
    test on a quiet day never touches it. Call every lane directly with rows
    that force each branch.
    """
    import importlib
    cd = importlib.import_module("check_deadlines")

    saved = w.STATE_DIR, w.EXAMPLES_FILE
    tmp = tempfile.mkdtemp(prefix="watchers-lanes-")
    w.STATE_DIR = __import__("pathlib").Path(tmp)
    w.EXAMPLES_FILE = w.STATE_DIR / "copy-examples.jsonl"

    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append((channel, text))
    try:
        state = {}
        period = w.period_wib("week")
        # due in 12h -> T-24h branch, due 2d ago -> overdue branch
        soon = (__import__("datetime").datetime.now(w.WIB)
                + __import__("datetime").timedelta(hours=12)).isoformat()
        past = (__import__("datetime").datetime.now(w.WIB)
                - __import__("datetime").timedelta(days=2)).isoformat()
        # 6 fields now: task_key|name|status|due_iso|started_at|created_time.
        # `due` is a Timeline-Date END instant, never a bare date: a date-only
        # or start-only row carries no deadline and must emit nothing.
        cd.notion_deadlines(state, period, __import__("datetime").datetime.now(w.WIB),
                            [f"t1|task soon|Do Later|{soon}||2026-01-01T00:00:00.000Z",
                             f"t2|task late|Do Today|{past}||2026-01-01T00:00:00.000Z"])
        cd.burn(state, period, [f"prj:x|Proj X|1.0|900|0|1|2026-11-01"])
        cd.burn(state, period, [f"prj:y|Proj Y|1.0|900|0|0|2026-11-01"])
        cd.upstream_down(state, period, "the test ODS")
        channels = {c for c, _ in emitted}
        assert emitted, "lanes must emit something for these rows"
        assert "notifications" in channels
    finally:
        cd.emit = real_emit
        w.STATE_DIR, w.EXAMPLES_FILE = saved


def test_start_only_timeline_date_is_never_a_deadline():
    """The 2026-12-11 bug, pinned.

    He pressed Start at 13:47, which stamped `Timeline Date.start` with no end.
    The old lane truncated that to a date, invented 17:00 and paged him T-24h
    nine minutes later with the string "T-24h" for a deadline three hours out.
    Measured on that day: 8 open tasks had a start-only Timeline Date and 0 had
    an end, so the lane could only ever fire on non-deadlines.

    A start is a clock-in mark. It must produce no alert of any kind.
    """
    import importlib
    from datetime import datetime, timedelta

    cd = importlib.import_module("check_deadlines")
    now = datetime.now(w.WIB)

    # EVERY fixture below is derived from `now`, never an absolute date.
    # deadline_of() windows on RELATIVE age (>45d dropped, <-2d dropped), so an
    # absolute fixture is a wall-clock time bomb: it starts failing on a calendar
    # date with the message "no real deadline found", indistinguishable from a
    # regression in the lane itself. Janus clock-shifted this and got FAIL on
    # 2027-01-19 with `assert 'open with deadline' in names -> []`.
    today = now.date().isoformat()
    tomorrow = (now + timedelta(days=1)).date().isoformat()
    long_gone = (now - timedelta(days=400)).date().isoformat()

    # No end at all -> no deadline, whatever the start says.
    assert cd.deadline_of({"start": now.isoformat(), "end": None}) is None
    assert cd.deadline_of({"start": now.isoformat()}) is None
    assert cd.deadline_of({}) is None

    # A bare end DATE is inclusive, so it must resolve to end of day, never
    # to 00:00 (which would page a day early) and never to a fixed 17:00.
    end_of_day = cd.deadline_of({"start": today, "end": tomorrow})
    assert end_of_day is not None, "a bare end tomorrow must survive the window"
    assert (end_of_day.hour, end_of_day.minute, end_of_day.second) == (23, 59, 59), \
        f"bare end date must be end-of-day, got {end_of_day}"

    # An end with a time is taken verbatim.
    exact = cd.deadline_of({"start": today,
                            "end": f"{tomorrow}T15:30:00+07:00"})
    assert exact is not None and exact.strftime("%H:%M") == "15:30", exact

    # An abandoned end (past the alert window) is dropped, not resurrected.
    assert cd.deadline_of({"start": long_gone, "end": long_gone}) is None

    # End to end through the lane: a start-only task emits NOTHING.
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append((channel, text))
    try:
        # A row can only reach the lane when it HAS an end, so feed the lane the
        # nearest thing the old code produced: a due stamp created a moment ago.
        # The created-guard must swallow it, because he wrote the deadline with
        # less warning than the rung gives.
        due = (now + timedelta(hours=23)).isoformat()
        created = (now - timedelta(minutes=13)).astimezone(
            __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        cd.notion_deadlines({}, w.period_wib("week"), now,
                            [f"t-just-made|just started|Do Today|{due}||{created}"])
        assert emitted == [], f"a deadline created minutes ago must not page: {emitted}"

        # Sanity: the rungs still fire for a deadline that was declared in advance.
        emitted.clear()
        cd.notion_deadlines({}, w.period_wib("week"), now,
                            [f"t-real|real deadline|Do Today|{due}||2026-01-01T00:00:00.000Z"])
        assert len(emitted) == 1 and emitted[0][1].startswith("T-24h"), emitted
    finally:
        cd.emit = real_emit


def test_t3_rung_exists_and_precedes_t24():
    """A 3h deadline reads T-3h, never T-24h, and only one rung speaks."""
    import importlib
    from datetime import datetime, timedelta

    cd = importlib.import_module("check_deadlines")
    now = datetime.now(w.WIB)
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append((channel, text))
    long_ago = "2026-01-01T00:00:00.000Z"
    try:
        due = (now + timedelta(hours=2)).isoformat()
        cd.notion_deadlines({}, w.period_wib("week"), now,
                            [f"t3|due shortly|Do Today|{due}||{long_ago}"])
        assert len(emitted) == 1, emitted
        assert emitted[0][1].startswith("T-3h:"), emitted[0][1]
    finally:
        cd.emit = real_emit


def test_notion_rung_boundary_and_reschedule_are_pinned():
    """Two behaviours that had NO coverage: the rung boundary and a slipped due date.

    Widening the T-24h window to `hours <= 48` left the suite GREEN while the lane
    paged two days early, and making the event key a constant left it GREEN while a
    rescheduled deadline never re-fired. Both are "green for the wrong reason" — the
    defect class this whole change exists to kill.
    """
    import importlib
    from datetime import datetime, timedelta, timezone

    cd = importlib.import_module("check_deadlines")
    now = datetime.now(w.WIB).replace(hour=8, minute=0, second=0, microsecond=0)
    created = (now - timedelta(days=5)).astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    state = {}
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append(text)

    def run(at, due):
        emitted.clear()
        cd.notion_deadlines(state, at.strftime("%Y-%m-%d"), at,
                            [f"tb|boundary row|Do Today|{due.isoformat()}||{created}"])
        return [e.split(":")[0] for e in emitted]

    try:
        assert run(now, now + timedelta(hours=30)) == [], (
            "30h out is outside the T-24h window, so it must stay silent; a page "
            "here means the rung boundary grew and he gets nagged two days early")
        assert run(now, now + timedelta(hours=23)) == ["T-24h"], (
            f"23h out is inside T-24h: {emitted}")

        # The event key is the DEADLINE's day, so moving a deadline re-arms the
        # rung. A constant scope would mark it sent once and never speak again.
        assert run(now + timedelta(days=7), now + timedelta(days=7, hours=23)) == ["T-24h"], (
            "a deadline rescheduled to a later day must page T-24h again at its new "
            f"due date; a constant event scope swallows that: {emitted}")
    finally:
        cd.emit = real_emit


def test_missing_env_returns_no_token_instead_of_raising():
    """N1: a missing/unreadable .env must not escape as FileNotFoundError.

    check_briefing gained a Notion dependency in this change. Before, a missing
    $HERMES_HOME/.env raised out of _notion_token() and landed in the brief as
    `COLLECTOR FAILED: ... FileNotFoundError` instead of the UNREADABLE line
    that says what is actually wrong. Bounded by brief_run.py's nonzero handler,
    so never fatal, but the message was a traceback tail.
    """
    import importlib
    import os as _os
    cd = importlib.import_module("check_deadlines")

    saved_home = cd.HERMES_HOME
    saved_env = _os.environ.pop("NOTION_TOKEN", None)
    try:
        # The env var short-circuits before .env is touched, and this session has
        # NOTION_TOKEN exported, so it must be cleared or the test proves nothing.
        cd.HERMES_HOME = "/tmp/watchers-no-such-home"
        assert cd._notion_token() == "", "a missing .env must yield no token, not raise"
    finally:
        cd.HERMES_HOME = saved_home
        if saved_env is not None:
            _os.environ["NOTION_TOKEN"] = saved_env


def test_backdated_deadline_pages_once_then_waits_for_the_next_week():
    """A deadline written AFTER its own due instant is history, not a loop.

    Three claims, and an earlier version of this test asserted the wrong third one.
    It replayed the same period and claimed "stays quiet", then a second version
    rolled the DAY and demanded a fresh page — which is exactly the 43-pages-in-44-
    days defect eris caught. A backdated deadline lands in the OVERDUE rung, and
    OVERDUE is a STANDING condition: it pages once, then waits for the next ISO
    week. So this rolls BOTH scopes and pins the real cadence.
    """
    import importlib
    from datetime import datetime, timedelta, timezone

    cd = importlib.import_module("check_deadlines")
    now = datetime.now(w.WIB)
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append((channel, text))
    state = {}
    # Same week scope the lane derives: the Monday of that ISO week.
    def _iso_week(d):
        return (d - timedelta(days=d.weekday())).date()
    try:
        due = (now - timedelta(days=2)).isoformat()
        # created an hour ago, i.e. after the deadline had already passed
        created = (now - timedelta(hours=1)).astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z")
        row = [f"t-backdated|history row|Do Today|{due}||{created}"]

        day1 = w.today_wib()
        cd.notion_deadlines(state, day1, now, row)
        assert len(emitted) == 1, f"a backdated deadline must page once: {emitted}"
        assert "OVERDUE" in emitted[0][1], emitted[0][1]

        # Same day, later run -> silent.
        emitted.clear()
        cd.notion_deadlines(state, day1, now, row)
        assert emitted == [], f"it must not re-page within the day: {emitted}"

        # NEXT DAY -> silent, but only within the same ISO week. OVERDUE is keyed
        # to the week, so a Sunday's "tomorrow" is next week's Monday and the page
        # there is CORRECT — asserting silence unconditionally made this suite red
        # every Sunday (57 of 400 swept days), which reads as a code regression.
        emitted.clear()
        tomorrow = now + timedelta(days=1)
        if _iso_week(tomorrow) == _iso_week(now):
            cd.notion_deadlines(state, tomorrow.strftime("%Y-%m-%d"), tomorrow, row)
            assert emitted == [], (
                "an OVERDUE page must not repeat within one ISO week — that is 43 "
                f"pages over 44 days for one missed deadline, got: {emitted}")

        # NEXT ISO WEEK -> exactly one more page. Anchor on next week's Monday
        # rather than now+7d, which on a Sunday lands back in the week just paged.
        emitted.clear()
        next_week = now + timedelta(days=7 - now.weekday())
        assert _iso_week(next_week) != _iso_week(now), "next week must be a new ISO week"
        cd.notion_deadlines(state, next_week.strftime("%Y-%m-%d"), next_week, row)
        assert len(emitted) == 1, (
            f"a new ISO week must re-page an OVERDUE once, got {len(emitted)}: {emitted}")
    finally:
        cd.emit = real_emit


def test_rung_keys_survive_make_key_digit_normalisation():
    """B4: make_key erases digits, so t3/t24 rung names must not rely on them.

    watcher_core.make_key normalises every digit to '#' before hashing. With
    rung names "t3 notion" / "t24 notion" the two hashed IDENTICALLY, so once
    T-24h marked itself sent, T-3h saw already_sent and never fired — for any
    deadline known more than a day ahead, i.e. every real one. The near-deadline
    reminder was dead on arrival. Number-erasing itself is load-bearing (it stops
    a burn ratio creeping 80.1 -> 80.4 from re-notifying every tick), so the rung
    names carry no digits instead of weakening make_key.
    """
    task = "tsk:abc"
    period = "2026-12-07"
    k24 = w.make_key(f"advance notion {task}", period)
    k3 = w.make_key(f"imminent notion {task}", period)
    assert k24 != k3, (
        "the T-24h and T-3h rung keys collide after digit normalisation, "
        "so T-3h can never fire after T-24h")

    # Behavioural form of the same claim, so a rename back to digit-bearing rung
    # names fails here instead of passing: both rungs must fire inside ONE
    # calendar day, which is when the shared day prefix no longer separates them.
    import importlib
    from datetime import datetime, timedelta
    from datetime import timezone
    cd = importlib.import_module("check_deadlines")
    base = datetime.now(w.WIB).replace(hour=9, minute=0, second=0, microsecond=0)
    due = base.replace(hour=20, minute=0)
    created = (base - timedelta(days=3)).astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    row = [f"t-same-day|same day|Do Today|{due.isoformat()}||{created}"]
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append(text)
    state = {}
    try:
        day = base.strftime("%Y-%m-%d")
        cd.notion_deadlines(state, day, base, row)             # 11h out -> T-24h
        cd.notion_deadlines(state, day, due - timedelta(hours=2), row)   # T-3h
    finally:
        cd.emit = real_emit
    assert len(emitted) == 2, (
        "both rungs must fire on the same calendar day; got "
        f"{[e.split(':')[0] for e in emitted]} — their keys collided")

    # And the property make_key is protecting must still hold.
    assert w.make_key("burn 80.1%", period) == w.make_key("burn 80.4%", period), \
        "make_key must still collapse numeric drift, or burn re-pages every tick"


def test_one_missed_deadline_pages_single_digits_over_44_days():
    """The cadence claim, measured the way the blocker was measured.

    Eris's Blocker A: one deadline announced 3 days ahead and never closed, on
    the real 30-min tick, over 44 days, counted 43 pages under day-scoped rungs
    against HEAD's 8. The suite did not catch it because it only ever ticked
    hours apart and never rolled enough scopes to expose an accumulation.

    So this walks 44 simulated days of hourly ticks on the REAL state dict and
    asserts the total stays single-digit. Both wrong answers fail it: the
    day-scoped OVERDUE gives ~40, and "pages twice then goes silent" gives < 6
    because it never re-pages a standing condition at all.
    """
    import importlib
    from datetime import datetime, timedelta, timezone

    cd = importlib.import_module("check_deadlines")
    start = datetime.now(w.WIB).replace(hour=8, minute=0, second=0, microsecond=0)
    due = start + timedelta(days=3)
    created = (start - timedelta(days=5)).astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    row = [f"t-44d|never closed|In Progress|{due.isoformat()}||{created}"]

    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append(text)
    state = {}
    try:
        for hour in range(44 * 24):
            at = start + timedelta(hours=hour)
            cd.notion_deadlines(state, at.strftime("%Y-%m-%d"), at, row)
    finally:
        cd.emit = real_emit

    total = len(emitted)
    assert 3 <= total <= 9, (
        f"one never-closed deadline over 44 daily ticks must page single digits, "
        f"got {total}. ~40 means OVERDUE lost its week key; <3 means a standing "
        f"condition stopped being re-stated at all. {emitted[:3]}")
    assert sum(e.startswith("T-24h") for e in emitted) == 1, (
        "T-24h is an EVENT and must fire exactly once. It fired "
        f"{sum(e.startswith('T-24h') for e in emitted)} times, which means the key "
        "is anchored to the run day instead of the deadline's own day: a deadline "
        "~25h out then sits inside the T-24h window on two calendar days and pages "
        "twice for one event.")
    assert sum(e.startswith("T-3h") for e in emitted) == 1, "T-3h is an event: once"
    assert sum(e.startswith("OVERDUE") for e in emitted) >= 5, (
        "OVERDUE is a standing condition and must recur weekly: 44 days is ~6 weeks")


def test_cadence_does_not_depend_on_which_weekday_the_walk_starts():
    """The 44-day count must be stable for every start weekday.

    Atlas's catch: with EVENT keys anchored to the run day, this walk produced 9
    pages starting on a Friday and 10 starting any other weekday. Written on a
    Friday it was green on the day it was written and would have gone RED the next
    day and stayed red 6 days in 7 — a wall-clock time bomb in the test that was
    meant to catch exactly this class of defect.

    The fix anchors event keys to `due.date()`. This test walks all 7 weekdays and
    requires the total to vary by at most one page (the ISO-week alignment of the
    OVERDUE rung legitimately gives one extra page over a 44-day span depending on
    where the boundary falls), and that no event rung ever doubles.
    """
    import importlib
    from collections import Counter
    from datetime import datetime, timedelta, timezone

    cd = importlib.import_module("check_deadlines")
    start0 = datetime.now(w.WIB).replace(hour=8, minute=0, second=0, microsecond=0)
    totals = {}
    real_emit = cd.emit
    try:
        for shift in range(7):
            start = start0 + timedelta(days=shift)
            due = start + timedelta(days=3)
            created = (start - timedelta(days=5)).astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.000Z")
            row = [f"t-44d|never closed|In Progress|{due.isoformat()}||{created}"]
            emitted = []
            cd.emit = lambda ch, t: emitted.append(t.split(":")[0])
            state = {}
            for hour in range(44 * 24):
                at = start + timedelta(hours=hour)
                cd.notion_deadlines(state, at.strftime("%Y-%m-%d"), at, row)
            c = Counter(emitted)
            totals[start.strftime("%a")] = len(emitted)
            assert c.get("T-24h", 0) == 1, (
                f"start {start:%a %Y-%m-%d}: T-24h fired {c.get('T-24h', 0)} times "
                "— the event key is following the run day, not the deadline")
            assert c.get("T-3h", 0) == 1, (
                f"start {start:%a %Y-%m-%d}: T-3h fired {c.get('T-3h', 0)} times")
    finally:
        cd.emit = real_emit

    spread = max(totals.values()) - min(totals.values())
    assert spread <= 1, (
        f"the 44-day page count depends on the start weekday: {totals}. That is "
        "the date-dependent-test defect — it passes on the day it is written and "
        "fails on other days.")
    assert all(3 <= v <= 9 for v in totals.values()), (
        f"every start weekday must stay single-digit: {totals}")


def test_chat_lane_emits_one_rung_not_two_per_deadline():
    """Tier 1 must page ONE rung per deadline. Atlas's B2.

    The chat lane had two separate `if`s where the Notion lane had `elif`, so a
    deadline 2h out fell through BOTH and paged T-3h and T-24h for one event.
    HEAD emitted one page only because the old digit-stripping make_key collided
    "t3 chat" and "t24 chat" into a single key — the collision was accidentally
    deduping it. Making the rung names digit-free (the B4 fix) removed the
    accident and exposed the missing elif.

    This is the tier-1 lane, driven by jobs.d files, so it needs a real jobs dir.
    """
    import importlib
    import json
    from datetime import datetime, timedelta

    cd = importlib.import_module("check_deadlines")
    saved_dir = w.JOBS_DIR
    real_emit = cd.emit
    tmp = tempfile.mkdtemp(prefix="watchers-chat-")
    w.JOBS_DIR = __import__("pathlib").Path(tmp)

    def arm(due):
        for f in w.JOBS_DIR.glob("*.json"):
            f.unlink()
        (w.JOBS_DIR / "probe.json").write_text(json.dumps(
            {"slug": "probe", "title": "probe", "type": "deadline",
             "due": due.isoformat()}))
        emitted = []
        cd.emit = lambda ch, t: emitted.append(t.split(":")[0])
        return emitted

    try:
        now = datetime.now(w.WIB).replace(hour=8, minute=0, second=0, microsecond=0)
        # One rung per window, never two for the same deadline.
        for hours_out, expected in ((2, "T-3h"), (3, "T-3h"), (5, "T-24h"),
                                    (23, "T-24h"), (30, None)):
            emitted = arm(now + timedelta(hours=hours_out))
            cd.chat_deadlines({}, now.strftime("%Y-%m-%d"), now)
            cd.emit = real_emit
            labels = [e for e in emitted]
            assert len(labels) <= 1, (
                f"{hours_out}h out emitted {len(labels)} pages {labels} for one "
                "deadline. Two means the rungs fell through as separate `if`s "
                "instead of `elif`.")
            if expected is None:
                assert labels == [], f"{hours_out}h out must stay silent, got {labels}"
            else:
                assert labels == [expected], (
                    f"{hours_out}h out must emit exactly ['{expected}'], got {labels}")

        # The rung key follows the DEADLINE, not the tick that noticed it. Two
        # ticks on two calendar days inside one T-24h window are one event.
        # A fixed base date on purpose: every offset below is relative, so this
        # cannot go red on a calendar date the way the 44-day test did.
        base = datetime(2027, 3, 3, 20, 0, tzinfo=w.WIB)
        state = {}
        emitted = arm(base + timedelta(hours=12))            # due 08:00 next day
        cd.chat_deadlines(state, "2027-03-03", base)         # 12h out
        cd.chat_deadlines(state, "2027-03-04", base + timedelta(hours=5))  # 7h out
        cd.emit = real_emit
        assert emitted == ["T-24h"], (
            f"chat T-24h crossed midnight and paged {emitted}. Keyed to the run "
            "day it fires once per calendar day for one event; the key must be "
            "due.date().")

        # OVERDUE is a standing condition: weekly, not daily.
        state = {}
        emitted = arm(base - timedelta(days=1))
        for d in range(3):
            cd.chat_deadlines(state, (base + timedelta(days=d)).strftime("%Y-%m-%d"),
                              base + timedelta(days=d))
        cd.emit = real_emit
        assert emitted == ["OVERDUE (said in chat)"], (
            f"chat OVERDUE over 3 days inside one ISO week paged {emitted}. "
            "Keyed to the run day it repeats daily; it must repeat weekly.")

        # Both event rungs must survive each other on ONE state: T-24h must not
        # mark a key that T-3h later reads as already_sent. Digit-free rung names
        # exist for this and the B4 rename is what exposed the missing elif.
        state = {}
        due = base + timedelta(hours=20)                     # 16:00 next day
        emitted = arm(due)
        for at in (due - timedelta(hours=12), due - timedelta(hours=2)):
            cd.chat_deadlines(state, at.strftime("%Y-%m-%d"), at)
        cd.emit = real_emit
        assert emitted == ["T-24h", "T-3h"], (
            f"one deadline paged {emitted}, expected ['T-24h', 'T-3h']. One page "
            "means the two rungs hash to the same key — the near-deadline "
            "reminder is being swallowed by the day-ahead one.")

        # A deadline he pushes out is a new event: the T-24h reminder must fire
        # again for the new date. A constant scope passes everything above and
        # goes permanently silent the first time he reschedules.
        state = {}
        first = base + timedelta(hours=12)
        emitted = arm(first)
        cd.chat_deadlines(state, "2027-03-03", base)
        second = arm(first + timedelta(days=7))
        cd.chat_deadlines(state, "2027-03-10", base + timedelta(days=7))
        cd.emit = real_emit
        assert emitted + second == ["T-24h", "T-24h"], (
            f"a deadline moved a week out paged {emitted + second}, expected two "
            "T-24h pages. One means the rung key ignores the date, so the "
            "reminder for the new date was treated as already sent.")
    finally:
        cd.emit = real_emit
        w.JOBS_DIR = saved_dir


def test_a_known_deadline_gets_both_rungs_then_overdue():
    """End to end: 24h out, then 2h out, then past due = three pages, not two.

    This is the cadence B4 was silently breaking. Walks real time forward with
    day-scoped keys, so it fails if the rungs ever collide again.
    """
    import importlib
    from datetime import datetime, timedelta, timezone

    cd = importlib.import_module("check_deadlines")
    base = datetime.now(w.WIB).replace(hour=9, minute=0, second=0, microsecond=0)
    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append(text)
    state = {}
    day_offset = {"n": 0}

    def tick(at):
        """One checker run at `at`, on that calendar day's key."""
        day = at.strftime("%Y-%m-%d")
        cd.notion_deadlines(state, day, at, row)

    try:
        due = base + timedelta(days=2, hours=3)     # 51h ahead at base
        created = (base - timedelta(days=3)).astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z")
        row = [f"t-cadence|announced deadline|Do Today|{due.isoformat()}||{created}"]

        tick(due - timedelta(hours=23, minutes=30))   # inside T-24h
        tick(due - timedelta(hours=2))                # inside T-3h
        tick(due + timedelta(hours=1))                # over the line

        labels = [e.split(":")[0].split(" —")[0] for e in emitted]
        assert len(emitted) == 3, (
            f"a known deadline must page T-24h, T-3h, OVERDUE — got {len(emitted)}: "
            f"{emitted}")
        assert any(e.startswith("T-24h") for e in emitted), emitted
        assert any(e.startswith("T-3h") for e in emitted), emitted
        assert any(e.startswith("OVERDUE") for e in emitted), emitted
    finally:
        cd.emit = real_emit


def test_brief_and_lane_share_one_parse():
    """The brief and the deadline lane must agree on what a Timeline Date says.

    Nix's N2: the whole DUE rewrite was pinned only by a scratch harness that died
    with its review task. The two callers share `parse_end`, and this asserts that
    stays true across every window shape — the divergence guard, made durable.

    Note it asserts the PARSE only. Liveness deliberately differs per caller (the
    lane looks 45d back / 2d forward, the brief owns BRIEF_HORIZON_HOURS), so
    asserting the windows matched would pin a bug.
    """
    import importlib
    from datetime import datetime, timedelta

    cd = importlib.import_module("check_deadlines")
    cb = importlib.import_module("check_briefing")

    now = datetime.now(w.WIB)
    tomorrow = (now + timedelta(days=1)).date().isoformat()
    shapes = [
        {"end": tomorrow},                                   # bare end date
        {"end": f"{tomorrow}T15:30:00+07:00"},               # full ISO instant
        {"end": f"{tomorrow}T08:30:00Z"},                    # Zulu instant
        {"start": now.isoformat()},                          # start-only: no deadline
        {"start": now.isoformat(), "end": None},             # explicit null end
        {"start": now.isoformat(), "end": tomorrow},          # both, end wins
        {},                                                  # empty
        None,                                                # not a dict
    ]
    for shape in shapes:
        lane = cd.parse_end(shape)
        brief = cb._deadline_of(shape)
        assert lane == brief, (
            f"the brief and the lane disagree on {shape!r}: "
            f"parse_end={lane} vs check_briefing._deadline_of={brief}")

    # And a start-only window is a deadline for NEITHER of them.
    assert cd.parse_end({"start": now.isoformat()}) is None
    assert cb._deadline_of({"start": now.isoformat()}) is None

    # The brief must NOT inherit the lane's liveness window. A deadline 3 days
    # out is inside a wide-enough brief horizon but outside the lane's 2-day
    # forward window, so deadline_of() drops it and parse_end() keeps it.
    three_days = (now + timedelta(days=3)).isoformat()
    assert cd.deadline_of({"end": three_days}) is None, \
        "the lane's 2-day forward window should drop a +3d deadline"
    assert cd.parse_end({"end": three_days}) is not None, \
        "parse_end must stay pure — the brief owns its own horizon"

    # One exclusion set, not two copies.
    assert cb.DEAD_TASK_STATUSES is cd.DEAD_STATUSES, \
        "the brief re-declared the dead-status tuple instead of aliasing the lane's"


def test_deadline_rungs_are_day_scoped_through_main():
    """main() must hand notion_deadlines a DAY key, not the standing WEEK key.

    Janus's round-2 finding: with a week key the OVERDUE rung re-paged every
    Monday for six weeks while its copy promised "it stops". The rung bodies were
    already day-scoped; only main()'s argument kept it weekly, so nothing below
    main() could catch a revert. This is the call site.
    """
    import importlib
    cd = importlib.import_module("check_deadlines")

    seen = {}
    saved = (w.STATE_DIR, w.EXAMPLES_FILE, cd.timeline_live, cd.query,
             cd.emit, cd.chat_deadlines, cd.burn, cd.upstream_down,
             cd.notion_deadlines)
    tmp = tempfile.mkdtemp(prefix="watchers-scope-")
    w.STATE_DIR = __import__("pathlib").Path(tmp)
    w.EXAMPLES_FILE = w.STATE_DIR / "copy-examples.jsonl"
    try:
        cd.timeline_live = lambda: []            # Notion up, no deadline rows
        cd.query = lambda sql: [] if "ods_meta" in sql or "count" in sql else []
        cd.emit = lambda channel, text: None
        cd.chat_deadlines = lambda *a, **k: None
        cd.burn = lambda *a, **k: None
        cd.upstream_down = lambda *a, **k: None

        def spy(state, period, now, lines):
            seen["period"] = period
        cd.notion_deadlines = spy
        cd.main()
    finally:
        (w.STATE_DIR, w.EXAMPLES_FILE, cd.timeline_live, cd.query,
         cd.emit, cd.chat_deadlines, cd.burn, cd.upstream_down,
         cd.notion_deadlines) = saved

    assert seen, "main() never reached notion_deadlines"
    assert seen["period"] == w.today_wib(), (
        f"deadline rungs must be keyed per calendar day; main() passed "
        f"{seen['period']!r} — a week key re-pages OVERDUE every Monday")


def test_brief_due_never_lists_a_start_only_timeline_date():
    """The brief's DUE section reads the SAME property as the lane.

    The rewritten ODS-contract test pins the lane's reader. The brief has its own
    reader (live_due_rows) and its own horizon, so it needs its own case: listing
    a Start-button stamp as "due today" is the second half of the 2026-12-11 bug,
    and only this path can regress it.
    """
    import importlib
    from datetime import datetime, timedelta, timezone

    cb = importlib.import_module("check_briefing")
    now = datetime.now(w.WIB)
    soon = (now + timedelta(hours=6))
    stamp = (now - timedelta(minutes=13))

    def page(name, start=None, end=None):
        window = {}
        if start:
            window["start"] = start.isoformat()
        if end:
            window["end"] = end.isoformat()
        return {"id": f"pg-{name}", "created_time": "2026-12-01T00:00:00.000Z",
                "properties": {
                    "Name": {"title": [{"plain_text": name}]},
                    "Status": {"status": {"name": "Do Today"}},
                    "Timeline Date": {"date": window or None},
                    "FDD/Project": {"relation": []}}}

    real_open, real_tok = cb.urllib.request.urlopen, cb._notion_token
    cb.urllib.request.urlopen = lambda req, timeout=None: type(
        "R", (), {"read": lambda self: json.dumps({"results": [
            page("real deadline", start=stamp, end=soon),
            page("just started", start=stamp),
        ], "has_more": False}).encode()})()
    cb._notion_token = lambda: "fake"
    try:
        rows = cb.live_due_rows((now + timedelta(hours=30)).date(),
                               (now - timedelta(days=45)).date())
    finally:
        cb.urllib.request.urlopen, cb._notion_token = real_open, real_tok

    names = [r[1] for r in (rows or [])]
    assert "just started" not in names, (
        f"the brief listed a start-only Timeline Date as due: {names}")
    assert "real deadline" in names, names


def test_corrupt_state_does_not_raise():
    path = os.path.join(STATE, "corrupt.json")
    with open(path, "w") as fh:
        fh.write("{not json")
    assert w.load_state("corrupt") == {"_sent_keys": []}


def test_jobs_loader_skips_malformed():
    jobs_dir = os.environ["WATCHERS_JOBS_DIR"]
    os.makedirs(jobs_dir, exist_ok=True)
    with open(os.path.join(jobs_dir, "good.json"), "w") as fh:
        json.dump({"type": "deadline", "title": "Demo", "due": "2026-12-04T15:00:00+07:00"}, fh)
    with open(os.path.join(jobs_dir, "bad.json"), "w") as fh:
        fh.write("[[[")
    with open(os.path.join(jobs_dir, "feed.json"), "w") as fh:
        json.dump({"type": "watch_feed", "url": "https://example.com/feed.atom"}, fh)

    # feeds.d ships default watches and is read too, so isolate it or the
    # assertion below sees those as well as the local fixture.
    saved_default = w.DEFAULT_JOBS_DIR
    w.DEFAULT_JOBS_DIR = __import__("pathlib").Path(tempfile.mkdtemp(prefix="watchers-nodefault-"))
    try:
        deadlines = w.load_jobs("deadline")
        assert [j["slug"] for j in deadlines] == ["good"], deadlines
        feeds = w.load_jobs("watch_feed")
        assert [j["slug"] for j in feeds] == ["feed"]
    finally:
        w.DEFAULT_JOBS_DIR = saved_default


def test_split_lines_routing():
    import importlib
    batch = importlib.import_module("proactive_batch")
    buckets = batch.split_lines(
        "[notifications] OVERDUE: demo\n"
        "[digest] HN 500p — something\n"
        "unprefixed line\n"
        "\n"
        "[notifications]   \n"
    )
    assert buckets["notifications"] == ["OVERDUE: demo", "unprefixed line"], buckets
    assert buckets["digest"] == ["HN 500p — something"], buckets
    assert len(buckets["notifications"]) == 2, "blank bodies must be dropped"


def test_signature_shape_matches_adapter():
    """HMAC must be sha256(timestamp + '.' + body) as hex — the V2 contract."""
    import hashlib
    import hmac
    import importlib
    batch = importlib.import_module("proactive_batch")
    secret = "s3cr3t"

    sent = {}

    class _Resp:
        status = 200
        def read(self):
            return b'{"status":"ok"}'
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        sent["url"] = req.full_url
        sent["headers"] = {k.lower(): v for k, v in req.header_items()}
        sent["body"] = req.data
        return _Resp()

    batch.urllib.request.urlopen = fake_urlopen
    batch.PORT = "8644"  # type: ignore[attr-defined]
    ok, detail = batch.post("proactive-notify", "hi", secret)
    assert ok, detail
    assert sent["url"].endswith("/webhooks/proactive-notify"), sent["url"]
    assert json.loads(sent["body"])["message"] == "hi"

    ts = sent["headers"]["x-webhook-timestamp"]
    expected = hmac.new(secret.encode(), ts.encode() + b"." + sent["body"],
                        hashlib.sha256).hexdigest()
    assert sent["headers"]["x-webhook-signature-v2"] == expected, sent["headers"]


def test_spool_resent_after_failed_delivery():
    """A finding the gateway rejected must survive to the next tick."""
    import importlib
    batch = importlib.import_module("proactive_batch")
    tmp = tempfile.mkdtemp(prefix="watchers-spool-")
    batch.WATCHERS_DIR = __import__("pathlib").Path(tmp)
    secret = os.path.join(tmp, "webhook-secret")
    open(secret, "w").write("s3cr3t")
    batch.SECRET_FILE = __import__("pathlib").Path(secret)
    batch.run_checker = lambda name: (
        "[notifications] OVERDUE: demo\n" if name == "check_deadlines.py" else ""
    )

    calls = []

    def failing_post(route, message, sec):
        calls.append((route, message))
        return False, "connection refused"

    batch.post = failing_post
    assert batch.main() == 1
    spool = os.path.join(tmp, "pending.log")
    assert os.path.exists(spool), "failed delivery must spool"
    assert "OVERDUE: demo" in open(spool).read()

    # Next tick: no new findings, but the spooled line is retried.
    batch.run_checker = lambda name: ""
    batch.post = lambda route, message, sec: (calls.append((route, message)) or (True, "ok"))
    assert batch.main() == 0
    assert "OVERDUE: demo" in calls[-1][1], calls
    assert calls[-1][1].rstrip().endswith("OVERDUE: demo"), calls
    assert not os.path.exists(spool), "spool must clear once delivered"




def test_overdue_skips_a_task_started_today():
    """A task he is on right now is not forgotten. Status cannot tell the two
    apart, which is how a task 3h into its own work window got paged as overdue.
    """
    import importlib
    from datetime import datetime, timedelta
    cd = importlib.import_module("check_deadlines")

    saved = w.STATE_DIR, w.EXAMPLES_FILE
    tmp = tempfile.mkdtemp(prefix="watchers-active-")
    w.STATE_DIR = __import__("pathlib").Path(tmp)
    w.EXAMPLES_FILE = w.STATE_DIR / "copy-examples.jsonl"

    emitted = []
    real_emit = cd.emit
    cd.emit = lambda channel, text: emitted.append((channel, text))
    try:
        now = datetime.now(w.WIB)
        today = now.strftime("%Y-%m-%d")
        long_ago = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
        started_today = now.strftime("%Y-%m-%dT%H:%M")
        cd.notion_deadlines(
            {}, w.period_wib("week"), now,
            [f"a|worked today|In-Progress|{today}|{started_today}",
             f"b|stalled five days|In-Progress|{today}|{long_ago}"])
        text = " ".join(t for _, t in emitted)
        assert "worked today" not in text, f"started-today task was paged: {text}"
        assert "stalled five days" in text, f"a real stall was suppressed: {text}"
    finally:
        cd.emit = real_emit
        w.STATE_DIR, w.EXAMPLES_FILE = saved


def test_created_time_survives_the_live_row_so_the_guard_can_work():
    """The created-guard is silent when the field it reads is empty.

    In the lane, `created is None` means "no guard": the rung fires. timeline_live
    is the only thing that fills that field, so a dropped or reordered
    `created_time` would disable the guard in production while every lane test
    still passed, because those tests build their own rows. This asserts the
    field arrives from the API response at the position the lane reads.
    """
    import importlib
    from datetime import datetime, timedelta
    cd = importlib.import_module("check_deadlines")

    day = (datetime.now(w.WIB) + timedelta(days=1)).date().isoformat()
    created = "2026-12-01T04:05:06.000Z"
    page = {"id": "pg-ct", "created_time": created, "properties": {
        "Name": {"title": [{"plain_text": "ct probe"}]},
        "Status": {"status": {"name": "Do Today"}},
        "Timeline Date": {"date": {"end": f"{day}T15:00:00+07:00"}},
        "Start Time": {"date": None},
    }}
    real, real_tok = cd.urllib.request.urlopen, cd._notion_token
    cd.urllib.request.urlopen = lambda req, timeout=None: type(
        "R", (), {"read": lambda self: json.dumps(
            {"results": [page], "has_more": False}).encode()})()
    cd._notion_token = lambda: "fake"
    try:
        rows = cd.timeline_live()
    finally:
        cd.urllib.request.urlopen, cd._notion_token = real, real_tok
    assert rows and len(rows) == 1, rows
    fields = rows[0].split("|")
    assert len(fields) == 6, fields
    assert fields[5] == created, (
        f"created_time must be the last of six fields, got {fields[5]!r} — "
        "an empty or moved value silently disables the created-guard")


def test_live_timeline_matches_the_ods_contract():
    """The live Notion path emits 6 fields, drops dead statuses, and — the part
    that changed on 2026-12-11 — drops any Timeline Date without an `end`.

    A start-only Timeline Date is a clock-in mark from his entry gates, not a
    deadline. Getting this wrong once paged him T-24h about a task he had
    created 13 minutes earlier, with a 17:00 due he never wrote.
    """
    import importlib
    cd = importlib.import_module("check_deadlines")

    # a synthetic page, shaped like the Notion API response
    def page(name, status, start=None, end=None, started=""):
        window = None
        if start or end:
            window = {}
            if start:
                window["start"] = start
            if end:
                window["end"] = end
        return {"id": "pg-1", "created_time": "2026-12-01T00:00:00.000Z",
                "properties": {
                    "Name": {"title": [{"plain_text": name}]},
                    "Status": {"status": {"name": status}},
                    "Timeline Date": {"date": window},
                    "Start Time": {"date": {"start": started} if started else None},
                }}

    real = cd.urllib.request.urlopen
    real_tok = cd._notion_token

    # Relative to now, never absolute: deadline_of() drops ends older than 45d,
    # so hardcoded 2026 dates make this test expire on a calendar day.
    from datetime import datetime, timedelta
    now = datetime.now(w.WIB)
    live_day = (now + timedelta(days=1)).date().isoformat()
    dead_day = (now - timedelta(days=400)).date().isoformat()

    def fake_open(req, timeout=None):
        body = json.loads(req.data.decode())
        assert "Status" in str(body), "the live query must exclude Completed server-side"
        pages = [
            # has a real end -> the only one that may alert
            page("open with deadline", "Do Today", f"{live_day}T09:00:00+07:00",
                 f"{live_day}T15:00:00+07:00", f"{live_day}T09:00"),
            # start only, exactly his Start-button stamp -> must be dropped
            page("started only", "Do Today", f"{live_day}T13:47:00+07:00"),
            page("dead one", "Discarded", f"{live_day}T09:00:00+07:00",
                 f"{live_day}T15:00:00+07:00"),
            page("delegated", "Delegated", f"{live_day}T09:00:00+07:00",
                 f"{live_day}T15:00:00+07:00"),
            page("ancient", "Do Later", f"{dead_day}T09:00:00+07:00",
                 f"{dead_day}T09:00:00+07:00"),
            page("no date", "Do Later", None, None),
            page("a|pipe|name", "Do Later", f"{live_day}T09:00:00+07:00",
                 f"{live_day}T17:00:00+07:00"),
        ]
        class R:
            def read(self_inner): return json.dumps({"results": pages, "has_more": False}).encode()
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False
        return R()

    cd.urllib.request.urlopen = fake_open
    cd._notion_token = lambda: "fake-token"
    try:
        rows = cd.timeline_live()
        assert rows is not None, "a successful call must not fall back"
        names = [r.split("|")[1] for r in rows]
        assert "dead one" not in names, f"Discarded leaked through: {names}"
        assert "delegated" not in names, f"Delegated leaked through: {names}"
        assert "ancient" not in names, f"45-day window not applied: {names}"
        assert "no date" not in names
        assert "started only" not in names, \
            f"a start-only Timeline Date is not a deadline: {names}"
        assert "open with deadline" in names, names
        for r in rows:
            assert len(r.split("|")) == 6, f"field count broke: {r}"
            # field 4 is the deadline instant, never a bare date
            assert "T" in r.split("|")[3], f"deadline must be an instant: {r}"
    finally:
        cd.urllib.request.urlopen = real
        cd._notion_token = real_tok

if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"ok   {name}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"ERR  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{'PASS' if not failures else f'{failures} FAILURE(S)'}")
    sys.exit(1 if failures else 0)
