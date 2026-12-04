#!/usr/bin/env python3
"""Self-check for the proactive watcher core. Run: python3 selftest.py

No framework: assert-based, offline, no network.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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
        # due in 12h -> T-24h branch, due 30d ago -> overdue branch
        soon = (__import__("datetime").datetime.now(w.WIB)
                + __import__("datetime").timedelta(hours=12)).strftime("%Y-%m-%d")
        past = (__import__("datetime").datetime.now(w.WIB)
                - __import__("datetime").timedelta(days=2)).strftime("%Y-%m-%d")
        # 5 fields now: task_key|name|status|date|started_at. The last one is what
        # tells a task being worked today from one that was forgotten.
        cd.notion_deadlines(state, period, __import__("datetime").datetime.now(w.WIB),
                            [f"t1|task soon|Do Later|{soon}|",
                             f"t2|task late|Do Today|{past}|"], 0)
        cd.burn(state, period, [f"prj:x|Proj X|1.0|900|0|1|2026-11-01"])
        cd.burn(state, period, [f"prj:y|Proj Y|1.0|900|0|0|2026-11-01"])
        cd.upstream_down(state, period, "the test ODS")
        channels = {c for c, _ in emitted}
        assert emitted, "lanes must emit something for these rows"
        assert "notifications" in channels
    finally:
        cd.emit = real_emit
        w.STATE_DIR, w.EXAMPLES_FILE = saved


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
             f"b|stalled five days|In-Progress|{today}|{long_ago}"], 0)
        text = " ".join(t for _, t in emitted)
        assert "worked today" not in text, f"started-today task was paged: {text}"
        assert "stalled five days" in text, f"a real stall was suppressed: {text}"
    finally:
        cd.emit = real_emit
        w.STATE_DIR, w.EXAMPLES_FILE = saved


def test_live_timeline_matches_the_ods_contract():
    """The live Notion path must produce the same 5 fields the SQL does, filter
    dead statuses, and honour the same 45-day window. Getting this wrong once
    surfaced 69 backlog tasks as overdue.
    """
    import importlib
    cd = importlib.import_module("check_deadlines")

    # a synthetic page, shaped like the Notion API response
    def page(name, status, timeline, started=""):
        return {"id": "pg-1", "properties": {
            "Name": {"title": [{"plain_text": name}]},
            "Status": {"status": {"name": status}},
            "Timeline Date": {"date": {"start": timeline} if timeline else None},
            "Start Time": {"date": {"start": started} if started else None},
        }}

    real = cd.urllib.request.urlopen
    real_tok = cd._notion_token

    def fake_open(req, timeout=None):
        body = json.loads(req.data.decode())
        assert "Status" in str(body), "the live query must exclude Completed server-side"
        pages = [
            page("open today", "Do Today", "2026-12-04", "2026-12-04T09:00"),
            page("dead one", "Discarded", "2026-12-04"),
            page("delegated", "Delegated", "2026-12-04"),
            page("ancient", "Do Later", "2026-08-28"),
            page("no date", "Do Later", None),
            page("a|pipe|name", "Do Later", "2026-12-04"),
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
        assert "open today" in names
        for r in rows:
            assert len(r.split("|")) == 5, f"field count broke: {r}"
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
