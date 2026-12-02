#!/usr/bin/env python3
"""Horizon lane: things with a date on them that are coming, before they arrive.

Two sources, because they fail differently:

1. GOOGLE CALENDAR all-day events in the next HORIZON_DAYS. Birthdays and
   anniversaries live here as all-day entries. The 90-minute calendar lane never
   sees them (it only looks forward 90m), so this is the only place they surface.

2. context/horizon.json — hard deadlines that exist in NO calendar: certification
   expiries, contract ends, renewals. If it is not in Google and not in Notion,
   nothing else in the system can know it. This file is how it gets known.

Alerts fire at 14, 7, 3 and 1 days out, once per milestone per item. A birthday is
not urgent at 14 days; a certification expiry is. Both get a line, the wording
differs.

Silence by default: prints nothing when no item is at a milestone today.
"""

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import WIB, load_state, save_state, make_key, already_sent, mark_sent  # noqa: E402

DIR = Path(os.environ.get("WATCHERS_DIR", "/var/lib/hermes/watchers"))
STATE = "horizon"
CALENDAR = os.environ.get("HORIZON_CALENDAR", "[personal email redacted]")
HORIZON_DAYS = int(os.environ.get("HORIZON_DAYS", "30"))
MILESTONES = {
    int(x) for x in os.environ.get("HORIZON_MILESTONES", "14,7,3,1").split(",") if x.strip()
}
GWS = os.environ.get("HERMES_GWS_BIN") or "/run/current-system/sw/bin/gws"
CURATED = Path(
    os.environ.get("HORIZON_FILE", str(Path(os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")) /
                                      "context" / "horizon.json"))
)
# Titles that are commitments to other people, not personal milestones. A WFO block
# is not something to be reminded of; a birthday is.
SKIP_PATTERNS = re.compile(
    r"working from office|^wfo$|off-peak|sleep|standup reminder|lunch", re.I
)


def _gws_env():
    env = os.environ.copy()
    env["PATH"] = "/run/current-system/sw/bin"
    env.setdefault("HOME", "/home/smolpanda")
    env["GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE"] = str(
        Path(os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")) / "google_token.json"
    )
    return env


def calendar_items(today):
    """All-day events in the horizon window. Returns [] on any failure — this lane
    must never take down the tick because Google hiccuped."""
    start = datetime.combine(today, datetime.min.time()).replace(tzinfo=WIB).isoformat()
    end = datetime.combine(today + timedelta(days=HORIZON_DAYS), datetime.min.time()).replace(tzinfo=WIB).isoformat()
    params = {
        "calendarId": CALENDAR, "timeMin": start, "timeMax": end,
        "singleEvents": True, "maxResults": 250, "orderBy": "startTime",
    }
    try:
        r = subprocess.run(
            [GWS, "calendar", "events", "list", "--params", json.dumps(params)],
            capture_output=True, text=True, timeout=90, env=_gws_env(),
        )
        if r.returncode != 0:
            return []
        out = r.stdout.strip()
        if out and not out.startswith("{"):
            out = "{" + out  # gws occasionally drops the opening brace
        items = json.loads(out).get("items", [])
    except Exception:
        return []

    found = []
    for e in items:
        s = e.get("start") or {}
        d = s.get("date")  # all-day only; dateTime events are the other lane's job
        if not d:
            continue
        title = (e.get("summary") or "").strip()
        if not title or SKIP_PATTERNS.search(title):
            continue
        try:
            when = date.fromisoformat(d)
        except ValueError:
            continue
        found.append({
            "title": title,
            "date": when,
            "kind": "birthday" if e.get("eventType") == "birthday" or "birthday" in title.lower() else "date",
            "source": "calendar",
            "note": (e.get("description") or "").strip()[:160],
        })
    return found


def curated_items(today):
    """Hard deadlines from horizon.json. Schema:

    {"items": [{"title": "MB-500 certification expires", "date": "2026-12-09",
                "kind": "deadline", "note": "renew before this or it lapses",
                "action": "book the exam"}]}
    """
    if not CURATED.exists():
        return []
    try:
        data = json.loads(CURATED.read_text())
    except Exception:
        return []
    out = []
    for it in data.get("items", []):
        try:
            when = date.fromisoformat(str(it["date"])[:10])
        except Exception:
            continue
        out.append({
            "title": it.get("title", "untitled"),
            "date": when,
            "kind": it.get("kind", "deadline"),
            "source": "curated",
            "note": (it.get("note") or "")[:160],
            "action": (it.get("action") or "")[:120],
        })
    return out


def render(item, days):
    """One line. Channel tag first so the batch routes it."""
    when = item["date"].strftime("%Y-%m-%d")
    if days == 0:
        lead = "TODAY"
    elif days == 1:
        lead = "tomorrow"
    else:
        lead = f"in {days} days"
    if item["kind"] == "birthday":
        line = f"[notifications] {lead}: {item['title']} on {when}."
    elif item["kind"] == "deadline":
        line = f"[notifications] {lead}: {item['title']} on {when}."
        if item.get("action"):
            line += f" {item['action'].rstrip('.')}."
    else:
        line = f"[digest] {lead}: {item['title']} on {when}."
    if item.get("note"):
        line += f" ({item['note'].rstrip('.')})"
    return line


def main():
    today = datetime.now(WIB).date()
    state = load_state(STATE)
    lines = []

    items = calendar_items(today) + curated_items(today)
    # Collapse duplicates: the same birthday can arrive from two calendars.
    seen = {}
    for it in items:
        seen.setdefault((it["title"].lower(), it["date"]), it)
    items = list(seen.values())

    for it in items:
        days = (it["date"] - today).days
        if days < 0 or days > HORIZON_DAYS:
            continue
        # Fire when any milestone has been PASSED, not when days exactly equals one.
        # Exact matching silently drops the alert forever if the box was off, the
        # tick failed, or the sync was stale on the one day it matched. Deadlines
        # must degrade toward a late warning, never toward silence.
        due = [m for m in MILESTONES if m >= days]
        if days != 0 and not due:
            continue
        milestone = 0 if days == 0 else max(due)
        key = make_key(f"horizon {it['title']} {it['date']} m{milestone}")
        if already_sent(state, key):
            continue
        lines.append(render(it, days))
        mark_sent(state, key)

    save_state(STATE, state)
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
