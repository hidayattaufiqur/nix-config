#!/usr/bin/env python3
"""Calendar events starting within the next 90 minutes.

Backend order: `gws` (if installed) -> the bundled google-workspace
`google_api.py` (OAuth token at $HERMES_HOME/google_token.json). Neither
present means the calendar lane is dark: emit ONE finding (never day-scoped,
so it does not repeat daily) telling the operator how to wire it, then stay
silent until the credential appears.

Usage: check_gcal.py [--check]
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import (  # noqa: E402
    WIB, already_sent, emit, load_state, make_key, mark_sent, save_state,
)

WINDOW_MINUTES = int(os.environ.get("GCAL_LOOKAHEAD_MINUTES", "90"))
HERMES_HOME = os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")
TOKEN = os.path.join(HERMES_HOME, "google_token.json")
CLIENT = os.path.join(HERMES_HOME, "google_client_secret.json")
GOOGLE_API = os.path.join(HERMES_HOME, "skills/productivity/google-workspace/scripts/google_api.py")
PY = os.environ.get("WATCHERS_PYTHON") or "/run/current-system/sw/bin/python3"


def _run(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def fetch_events(start, end):
    """Return list of dicts with id/summary/start, or None when unavailable."""
    gws = shutil.which("gws")
    if gws:
        raw = _run([gws, "calendar", "events", "list", "--calendar", "primary",
                    "--time-min", start, "--time-max", end,
                    "--max-results", "25", "--format", "json"])
        parsed = _parse(raw)
        if parsed is not None:
            return parsed
    if os.path.exists(GOOGLE_API) and os.path.exists(TOKEN) and os.path.exists(PY):
        raw = _run([PY, GOOGLE_API, "calendar", "list", "--start", start, "--end", end])
        return _parse(raw)
    return None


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

    if not (shutil.which("gws") or (os.path.exists(GOOGLE_API) and os.path.exists(TOKEN))):
        key = make_key("gcal not wired")
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("notifications",
                 "Calendar watcher is dark: no `gws` binary and no OAuth token at "
                 f"{TOKEN}. Run the google-workspace skill's setup (calendar only) "
                 "and this lane starts reporting events <90m out.")
        save_state("gcal", state)
        return 0

    events = fetch_events(start, end)
    if events is None:
        key = make_key("gcal", datetime.now(WIB).strftime("%Y-%m-%d"))
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("notifications",
                 "Calendar is unreadable right now (auth refresh or API error) — "
                 "event reminders are paused until it recovers.")
        save_state("gcal", state)
        return 0

    for ev in events:
        key = make_key(f"gcal {ev['id']}:{ev['start']}")
        if already_sent(state, key):
            continue
        mark_sent(state, key)
        when = ev["start"]
        try:
            dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=WIB)
            mins = int((dt - datetime.now(WIB)).total_seconds() / 60)
            when = f"{dt.astimezone(WIB):%H:%M} WIB (in {mins}m)"
        except Exception:
            pass
        where = f" @ {ev['location']}" if ev["location"] else ""
        emit("notifications", f"Calendar: {ev['summary']} — {when}{where}")

    save_state("gcal", state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
