#!/usr/bin/env python3
"""Calendar events starting within the next 90 minutes.

Backend: the bundled google-workspace `google_api.py`, which prefers the `gws`
binary when installed and falls back to the Python client libraries. It owns
the token refresh, so this script never touches OAuth itself.

A missing token means the calendar lane is dark: emit ONE finding (never
day-scoped, so it does not repeat daily) telling the operator how to wire it,
then stay silent until the credential appears.

Usage: check_gcal.py [--check]
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import (  # noqa: E402
    WIB, already_sent, emit, load_state, make_key, mark_sent, period_wib, save_state,
)

WINDOW_MINUTES = int(os.environ.get("GCAL_LOOKAHEAD_MINUTES", "90"))
# Google returns every event OVERLAPPING [timeMin, timeMax], so an all-day or
# in-progress event comes back too. Only alert for events that have not started
# yet; anything older than this grace is already under way and not actionable.
START_GRACE_MIN = int(os.environ.get("GCAL_START_GRACE_MINUTES", "5"))
# A standing failure (auth broken, API down) repeats per week, not per day.
STANDING_PERIOD = os.environ.get("STANDING_NOTIFY_PERIOD", "week")
# Events he schedules ON PURPOSE as background context (the DeepSeek off-peak
# windows recur twice a day) would otherwise ping the notification lane ~15x a
# week and train him to ignore it. Comma-separated case-insensitive substrings;
# set GCAL_IGNORE_TITLES="" to alert on everything.
IGNORE_TITLES = tuple(
    t.strip().lower()
    for t in os.environ.get(
        "GCAL_IGNORE_TITLES", "DeepSeek Off-Peak Window"
    ).split(",")
    if t.strip()
)
HERMES_HOME = os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")
TOKEN = os.path.join(HERMES_HOME, "google_token.json")
GOOGLE_API = os.path.join(HERMES_HOME, "skills/productivity/google-workspace/scripts/google_api.py")
PY = os.environ.get("WATCHERS_PYTHON") or "/run/current-system/sw/bin/python3"


def _token_usable():
    """A real token file carries refresh_token; the client-secret file does not."""
    try:
        with open(TOKEN, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return False
    if "installed" in data or "web" in data:
        return False
    return bool(data.get("refresh_token"))


def _run(cmd):
    # google_api.py resolves its own HERMES_HOME from the environment and falls
    # back to ~/.hermes, which for this service user is the wrong tree. Pass the
    # one this script already resolved.
    env = dict(os.environ)
    env["HERMES_HOME"] = HERMES_HOME
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout


# Reading only "primary" silently hid every meeting imported from Outlook.
# GCAL_CALENDARS is a comma list; empty means "every calendar the account has
# selected", resolved once at runtime. Override only when narrowing on purpose.
GCAL_CALENDARS = tuple(
    c.strip() for c in os.environ.get("GCAL_CALENDARS", "").split(",") if c.strip()
)


def _selected_calendars():
    """Calendar ids to read. Falls back to ["primary"] if the list is unreadable."""
    if GCAL_CALENDARS:
        return list(GCAL_CALENDARS)
    # google_api.py has no calendarList subcommand; gws does, and it is on PATH.
    gws = "/run/current-system/sw/bin/gws"
    if os.path.exists(gws):
        env = dict(os.environ)
        env.setdefault("GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE", TOKEN)
        try:
            out = subprocess.run([gws, "calendar", "calendarList", "list",
                                  "--params", '{"maxResults":60}'],
                                 capture_output=True, text=True, timeout=60, env=env)
            items = json.loads(out.stdout).get("items", []) if out.returncode == 0 else []
        except Exception:
            items = []
        ids = [c["id"] for c in items
               if c.get("selected") and c.get("id")
               and "holiday@group" not in c["id"]]
        if ids:
            return ids
    return ["primary"]


def fetch_events(start, end):
    """Return merged events from every selected calendar, or None if none readable."""
    if not os.path.exists(GOOGLE_API):
        return None
    merged, any_ok = [], False
    for cal in _selected_calendars():
        raw = _run([PY, GOOGLE_API, "calendar", "list",
                    "--calendar", cal, "--start", start, "--end", end, "--max", "25"])
        events = _parse(raw)
        if events is None:
            continue
        any_ok = True
        for e in events:
            e["calendar"] = cal
            merged.append(e)
    if not any_ok:
        return None
    merged.sort(key=lambda e: e.get("start") or "")
    return merged


def _parse(raw):
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except Exception:
        return None
    if isinstance(doc, dict):
        for key in ("items", "events", "data", "result"):
            if isinstance(doc.get(key), list):
                doc = doc[key]
                break
        else:
            return None
    if not isinstance(doc, list):
        return None
    events = []
    for item in doc:
        if not isinstance(item, dict):
            continue
        if item.get("status") in ("cancelled", "declined"):
            continue
        start_raw = item.get("start")
        if isinstance(start_raw, dict):
            start_raw = start_raw.get("dateTime") or start_raw.get("date")
        events.append({
            "id": item.get("id") or item.get("event_id") or "",
            "summary": item.get("summary") or item.get("title") or "(untitled)",
            "start": start_raw or "",
            "location": item.get("location") or "",
        })
    return events


def main():
    state = load_state("gcal")
    now = datetime.now(timezone.utc)
    start = now.replace(microsecond=0).isoformat()
    end = (now + timedelta(minutes=WINDOW_MINUTES)).replace(microsecond=0).isoformat()

    if not _token_usable():
        key = make_key("gcal not wired")
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("notifications",
                 f"Calendar watcher is dark: {TOKEN} holds no refresh_token. "
                 "Finish the google-workspace OAuth setup (calendar scope) and "
                 "this lane starts reporting events <90m out.")
        save_state("gcal", state)
        return 0

    events = fetch_events(start, end)
    if events is None:
        key = make_key("gcal unreadable", period_wib(STANDING_PERIOD))
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("notifications",
                 "Calendar is unreadable right now (auth refresh or API error) — "
                 "event reminders are paused until it recovers.")
        save_state("gcal", state)
        return 0

    for ev in events:
        if any(t in str(ev["summary"]).lower() for t in IGNORE_TITLES):
            continue
        try:
            dt = datetime.fromisoformat(str(ev["start"]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=WIB)
        except Exception:
            dt = None
        if dt is not None and (dt - datetime.now(WIB)).total_seconds() / 60 < -START_GRACE_MIN:
            continue  # already started — an overlap hit, not an upcoming event
        key = make_key(f"gcal {ev['id']}:{ev['start']}")
        if already_sent(state, key):
            continue
        mark_sent(state, key)
        when = ev["start"]
        if dt is not None:
            mins = int((dt - datetime.now(WIB)).total_seconds() / 60)
            when = f"{dt.astimezone(WIB):%H:%M} WIB (in {mins}m)"
        where = f" @ {ev['location']}" if ev["location"] else ""
        emit("notifications", f"Calendar: {ev['summary']} — {when}{where}")

    save_state("gcal", state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
