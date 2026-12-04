#!/usr/bin/env python3
"""gcal_meetings.py — work meetings from Google Calendar, checked against ODS.

Why this exists: a meeting that never reached Notion is invisible to every
hours report, so the week silently under-reports. This collector lists the
week's meetings and says, per meeting, whether an ODS task interval already
covers it. It never adds hours to anything — the totals stay ODS truth.

Filter (deliberate, so "Working from Office" and birthdays never appear):
  * timed events only — an all-day entry has no duration to count
  * not cancelled, and not titled "Canceled: ..." (the work sync keeps the
    invite with a renamed summary instead of setting status=cancelled)
  * 4 h or shorter — an 8.5 h block is a placeholder, not a meeting
  * looks like a meeting: conference data, a Teams/Zoom/Meet/Webex location,
    or at least one attendee

Usage:
    gcal_meetings.py [--json PATH] [--week YYYY-MM-DD]
Output: JSON with the meetings plus per-meeting `logged` / `overlap_min`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7))
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

GWS_CANDIDATES = [
    "/run/current-system/sw/bin/gws",
    "/usr/local/bin/gws",
]
# "primary" is his own calendar; the import one is where the work sync drops
# Teams invites. Both are scanned, the filter above decides what is a meeting.
CALENDARS = [
    "primary",
    "d2utke25jcmockoe054uj6hf15bal3jq@import.calendar.google.com",
]
CRED_ENV = "GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE"
CRED_FILE = "/var/lib/hermes/.hermes/google_token.json"

MEETING_LOC = re.compile(r"teams|zoom|meet\.google|webex|bluejeans|whereby", re.I)
CANCELLED_TITLE = re.compile(r"^\s*(cancel+ed|dibatalkan)\b", re.I)
MAX_HOURS = 4.0


def _gws() -> str:
    for c in GWS_CANDIDATES:
        if os.access(c, os.X_OK):
            return c
    from shutil import which
    found = which("gws")
    if not found:
        raise SystemExit("gcal_meetings: gws not found")
    return found


def _fetch(calendar: str, start: datetime, end: datetime) -> list[dict]:
    env = dict(os.environ)
    env.setdefault("HOME", "/var/lib/hermes")
    env.setdefault(CRED_ENV, CRED_FILE)
    params = {
        "calendarId": calendar,
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "singleEvents": True,
        "orderBy": "startTime",
        "maxResults": 250,
    }
    p = subprocess.run(
        [_gws(), "calendar", "events", "list",
         "--params", json.dumps(params), "--format", "json"],
        capture_output=True, text=True, timeout=120, env=env)
    out = p.stdout or ""
    brace = out.find("{")
    if brace < 0:
        return []          # unreadable calendar: skip it, never fail the report
    try:
        return json.loads(out[brace:]).get("items", []) or []
    except json.JSONDecodeError:
        return []


def _is_meeting(ev: dict) -> bool:
    if ev.get("status") == "cancelled":
        return False
    summary = (ev.get("summary") or "").strip()
    if not summary or CANCELLED_TITLE.match(summary):
        return False
    start, end = ev.get("start", {}), ev.get("end", {})
    if not start.get("dateTime") or not end.get("dateTime"):
        return False       # all-day
    s = datetime.fromisoformat(start["dateTime"]).astimezone(WIB)
    e = datetime.fromisoformat(end["dateTime"]).astimezone(WIB)
    if not (0 < (e - s).total_seconds() / 3600.0 <= MAX_HOURS):
        return False
    if ev.get("conferenceData"):
        return True
    if MEETING_LOC.search(ev.get("location") or ""):
        return True
    others = [a for a in ev.get("attendees", [])
              if not a.get("self") and a.get("responseStatus") != "declined"]
    return bool(others)


STOPWORDS = {
    "the", "and", "for", "with", "from", "internal", "meeting", "call",
    "weekly", "daily", "sync", "catch", "up", "on", "of", "to", "in", "a",
    "by", "re", "fwd", "ms", "teams", "microsoft", "update", "discussion",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def _name_match(summary: str, tasks: list[tuple]) -> tuple[str | None, int]:
    """Best task whose name shares meaningful tokens with the meeting summary.

    Time overlap alone is not evidence: an unrelated task spanning the same hour
    says nothing about whether the meeting was logged, and treating it as a
    match reports every meeting as covered. Names are the honest signal.
    """
    want = _tokens(summary)
    if not want:
        return None, 0
    best, best_hits = None, 0
    for name in tasks:
        hits = len(want & _tokens(name))
        if hits > best_hits:
            best, best_hits = name, hits
    # Two shared meaningful tokens. One is not enough: "Internal - KT for
    # Commerce" on Friday shares only the word "commerce" with Monday's ISync
    # task, and reporting that as covered would hide a genuinely missing log.
    return (best, best_hits) if best_hits >= 2 else (None, 0)


def _task_intervals(start: datetime, end: datetime) -> list[tuple]:
    from timesheet_card import _psql as psql   # same dir; shared docker helper
    rows = psql(f"""
      SELECT started_at, ended_at, name FROM task
       WHERE category_key = 'cat:nine_dots' AND minutes > 0
         AND started_at >= '{start.isoformat()}'
         AND started_at <= '{end.isoformat()}'
         AND ended_at IS NOT NULL;""")
    out = []
    for row in rows:
        try:
            out.append((datetime.fromisoformat(row[0]),
                        datetime.fromisoformat(row[1]), row[2]))
        except (ValueError, IndexError):
            continue
    return out


def get_meetings(start: datetime | None = None,
                 end: datetime | None = None) -> list[dict]:
    now = datetime.now(WIB)
    if start is None:
        start = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
    if end is None:
        end = start + timedelta(days=7)

    seen, meetings = set(), []
    for cal in CALENDARS:
        for ev in _fetch(cal, start, end):
            if not _is_meeting(ev):
                continue
            key = (ev.get("summary"), ev["start"]["dateTime"])
            if key in seen:
                continue
            seen.add(key)
            s = datetime.fromisoformat(ev["start"]["dateTime"]).astimezone(WIB)
            e = datetime.fromisoformat(ev["end"]["dateTime"]).astimezone(WIB)
            meetings.append({
                "date": s.date().isoformat(),
                "dow": DAY_NAMES[s.weekday()],
                "start": s.strftime("%H:%M"),
                "end": e.strftime("%H:%M"),
                "minutes": int(round((e - s).total_seconds() / 60.0)),
                "summary": (ev.get("summary") or "").strip(),
                "calendar": cal,
                "_s": s, "_e": e,
            })

    try:
        intervals = _task_intervals(start, end)
    except Exception:
        intervals = []

    for m in meetings:
        s, e = m.pop("_s"), m.pop("_e")
        # Same-day tasks only. The week-wide list let a Friday meeting match
        # Monday's "…ISync, SFA and Commerce KT" on the single word "commerce".
        day = s.date()
        todays = [(ts, te, n) for ts, te, n in intervals
                  if ts.astimezone(WIB).date() == day
                  or te.astimezone(WIB).date() == day]
        names = [n for _, _, n in todays]
        hit, hits = _name_match(m["summary"], names)
        # Time overlap is reported as context only: it says a task was running
        # during the meeting, not that the meeting was the task.
        overlap = 0.0
        for ts, te, name in todays:
            mins = (min(e, te) - max(s, ts)).total_seconds() / 60.0
            if mins > overlap:
                overlap = mins
        m["logged"] = bool(hit)
        m["matched_tokens"] = hits
        m["overlap_min"] = int(overlap)
        m["covered_by"] = hit

    meetings.sort(key=lambda x: (x["date"], x["start"]))
    return meetings


def main() -> int:
    start = None
    if "--week" in sys.argv:
        start = datetime.fromisoformat(
            sys.argv[sys.argv.index("--week") + 1]).replace(tzinfo=WIB)
    meetings = get_meetings(start)
    doc = {
        "generated_at": datetime.now(WIB).isoformat(timespec="seconds"),
        "minutes_total": sum(m["minutes"] for m in meetings),
        "unlogged": [m for m in meetings if not m["logged"]],
        "meetings": meetings,
    }
    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w",
                  encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=1))
    else:
        print(json.dumps(doc, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
