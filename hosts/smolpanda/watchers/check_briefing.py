#!/usr/bin/env python3
"""Deterministic facts for the morning brief.

Prints a plain-text fact sheet on stdout and NOTHING else. A cron job runs this
first and injects the output into the agent prompt, so the agent spends its
turns on judgement (what matters, what is missing, what to warn about) instead
of on SQL and date arithmetic.

Sections, all from live sources:
  SCHEDULE   next BRIEF_HORIZON_H hours, grouped by day, plus free blocks
  DUE        Timeline Dates inside the horizon, plus anything overdue
  BURN       projects over their manday estimate
  CONTEXT    for each project that appears above, the last few task
             descriptions, because those name the people and the in-flight work

Silence is not the contract here (a brief with nothing in it is still a brief),
so this always prints at least the section headers. Exit 0 unless a source is
unreachable, in which case that section says so in one line.

Usage: check_briefing.py
"""

import json
import os
import subprocess
import sys
from datetime import datetime, time, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import WIB  # noqa: E402
from check_deadlines import query  # noqa: E402

HORIZON_H = int(os.environ.get("BRIEF_HORIZON_HOURS", "30"))
# The window he can actually put work in. Free blocks are computed against this,
# not against the whole 24h, or 03:00 reads as "available".
DAY_START = int(os.environ.get("BRIEF_DAY_START_HOUR", "8"))
DAY_END = int(os.environ.get("BRIEF_DAY_END_HOUR", "23"))
MIN_FREE_MIN = int(os.environ.get("BRIEF_MIN_FREE_MINUTES", "60"))
CONTEXT_TASKS = int(os.environ.get("BRIEF_CONTEXT_TASKS", "4"))
# An overdue item older than this is a stale date, not a deadline. Same window
# the notification lane uses, so the two never disagree about what is live.
OVERDUE_WINDOW_D = int(os.environ.get("BRIEF_OVERDUE_WINDOW_DAYS", "21"))

HERMES_HOME = os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")
TOKEN = os.path.join(HERMES_HOME, "google_token.json")
GOOGLE_API = os.path.join(
    HERMES_HOME, "skills/productivity/google-workspace/scripts/google_api.py"
)
PY = os.environ.get("WATCHERS_PYTHON") or "/run/current-system/sw/bin/python3"

# Recurring blocks he schedules on purpose; they hold no work and would make
# every morning read as "fully booked".
IGNORE_TITLES = tuple(
    t.strip().lower()
    for t in os.environ.get("BRIEF_IGNORE_TITLES", "DeepSeek Off-Peak Window").split(",")
    if t.strip()
)


def _token_usable():
    try:
        with open(TOKEN, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return False
    if "installed" in data or "web" in data:
        return False
    return bool(data.get("refresh_token"))


def _selected_calendars():
    """Every calendar the account has selected, minus public holiday feeds.

    Reading only "primary" was the reason the 06:30 brief never showed a 09:30
    meeting: the work calendar is a subscribed import, not primary. Falls back to
    ["primary"] so a broken calendarList never blanks the schedule.
    """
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
               if c.get("selected") and c.get("id") and "holiday@group" not in c["id"]]
        if ids:
            return ids
    return ["primary"]


def fetch_events(start_iso, end_iso):
    """Merged events from every selected calendar, or None if none readable."""
    if not _token_usable() or not os.path.exists(GOOGLE_API):
        return None
    env = dict(os.environ)
    env["HERMES_HOME"] = HERMES_HOME

    doc = []
    any_ok = False
    for cal in _selected_calendars():
        try:
            out = subprocess.run(
                [PY, GOOGLE_API, "calendar", "list", "--calendar", cal,
                 "--start", start_iso, "--end", end_iso, "--max", "60"],
                capture_output=True, text=True, timeout=90, env=env,
            )
        except Exception:
            continue
        if out.returncode != 0:
            continue
        try:
            part = json.loads(out.stdout)
        except Exception:
            continue
        any_ok = True
        if isinstance(part, dict):
            for key in ("items", "events", "data", "result"):
                if isinstance(part.get(key), list):
                    part = part[key]
                    break
            else:
                part = []
        doc.extend(part if isinstance(part, list) else [])
    if not any_ok:
        return None

    events = []
    for item in doc if isinstance(doc, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("status") in ("cancelled", "declined"):
            continue
        summary = item.get("summary") or "(untitled)"
        if any(t in summary.lower() for t in IGNORE_TITLES):
            continue
        start_raw = item.get("start")
        if isinstance(start_raw, dict):
            start_raw = start_raw.get("dateTime") or start_raw.get("date")
        end_raw = item.get("end")
        if isinstance(end_raw, dict):
            end_raw = end_raw.get("dateTime") or end_raw.get("date")
        events.append({
            "_start": _dt(start_raw),
            "_end": _dt(end_raw),
            "summary": summary,
            "location": item.get("location") or "",
            "description": (item.get("description") or "").strip(),
        })
    events = [e for e in events if e["_start"] is not None]
    events.sort(key=lambda e: e["_start"])
    return events


def _dt(raw):
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WIB)
    return dt.astimezone(WIB)


def free_blocks(events, day):
    """Gaps >= MIN_FREE_MIN inside [DAY_START, DAY_END] on `day`."""
    win_start = datetime.combine(day, time(DAY_START), tzinfo=WIB)
    win_end = datetime.combine(day, time(DAY_END), tzinfo=WIB)
    busy = []
    for ev in events:
        s, e = ev["_start"], ev["_end"] or ev["_start"]
        if e <= win_start or s >= win_end:
            continue
        busy.append((max(s, win_start), min(e, win_end)))
    busy.sort()
    merged = []
    for s, e in busy:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    gaps, cursor = [], win_start
    for s, e in merged:
        if (s - cursor).total_seconds() / 60 >= MIN_FREE_MIN:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if (win_end - cursor).total_seconds() / 60 >= MIN_FREE_MIN:
        gaps.append((cursor, win_end))
    return gaps


def _hm(dt):
    return dt.strftime("%H:%M")


def _hours(a, b):
    return (b - a).total_seconds() / 3600.0


def section_schedule(now):
    print("=== SCHEDULE ===")
    if not _token_usable():
        print("calendar: DARK (no usable Google token) — no schedule available.")
        return []
    events = fetch_events(
        now.replace(microsecond=0).isoformat(),
        (now + timedelta(hours=HORIZON_H)).replace(microsecond=0).isoformat(),
    )
    if events is None:
        print("calendar: UNREADABLE (auth refresh or API error) — no schedule available.")
        return []

    by_day = {}
    for ev in events:
        by_day.setdefault(ev["_start"].date(), []).append(ev)

    for day in sorted(by_day):
        label = day.strftime("%a %Y-%m-%d")
        if day == now.date():
            label += " (today)"
        elif day == (now + timedelta(days=1)).date():
            label += " (tomorrow)"
        print(f"{label}")
        for ev in by_day[day]:
            end = ev["_end"]
            span = f"{_hm(ev['_start'])}-{_hm(end)}" if end else _hm(ev["_start"])
            where = f" @ {ev['location']}" if ev["location"] else ""
            print(f"  {span}  {ev['summary']}{where}")
            if ev["description"]:
                first = ev["description"].splitlines()[0].strip()
                if first:
                    print(f"           note: {first[:160]}")
        gaps = free_blocks(by_day[day], day)
        if gaps:
            pretty = ", ".join(
                f"{_hm(a)}-{_hm(b)} ({_hours(a, b):.1f}h)" for a, b in gaps
            )
            print(f"  free: {pretty}")
        else:
            print(f"  free: none >= {MIN_FREE_MIN}m between {DAY_START:02d}:00 and {DAY_END:02d}:00")
    if not by_day:
        print("no events in the window.")
    return [ev["summary"] for ev in events]


def section_due(now):
    print("\n=== DUE ===")
    end = (now + timedelta(hours=HORIZON_H)).date()
    floor = (now - timedelta(days=OVERDUE_WINDOW_D)).date()
    # Three bounds, each earning its place:
    #   * Delegated is someone else's work, so it is not "what you need to do";
    #     213 of them carry stale 2024-2025 timeline dates and would bury the brief.
    #   * Anything overdue longer than OVERDUE_WINDOW_D is an abandoned date, not a
    #     deadline, and belongs in the weekly hygiene line instead.
    #   * The horizon cap keeps tomorrow's far future out of today's list.
    rows = query(
        "select t.task_key, t.name, t.status, to_char(t.timeline_date,'YYYY-MM-DD'),"
        "       coalesce(p.name,'')"
        "  from ods.task t"
        "  left join ods.task_project tp on tp.task_key = t.task_key"
        "  left join ods.project p on p.project_key = tp.project_key"
        " where t.timeline_date is not null"
        "   and t.timeline_date <= date '" + end.isoformat() + "'"
        "   and t.timeline_date >= date '" + floor.isoformat() + "'"
        "   and t.status not in ('Completed','Discarded','Delegated')"
        " order by t.timeline_date, t.name"
        " limit 25;"
    )
    if rows is None:
        print("tasks: UNREADABLE (Notion ODS unreachable)")
        return []
    if not rows:
        print("nothing due inside the horizon and nothing overdue.")
        return []
    projects = []
    for line in rows:
        task_key, name, status, date_s, project = (line.split("|") + [""] * 5)[:5]
        due = _dt(date_s + "T17:00:00+07:00")
        days = (due.date() - now.date()).days if due else 0
        if days < 0:
            when = f"OVERDUE by {-days}d"
        elif days == 0:
            when = "DUE TODAY"
        elif days == 1:
            when = "due tomorrow"
        else:
            when = f"due in {days}d"
        tail = f" [{project}]" if project else ""
        print(f"  {when}: {name} — {status}, timeline {date_s}{tail}")
        if project and project not in projects:
            projects.append(project)
    return projects


def section_burn():
    print("\n=== BURN ===")
    rows = query(
        "select p.name, round(p.mandays,1), coalesce(p.total_minutes,0),"
        "       p.status, to_char(max(coalesce(t.ended_at,t.started_at)),'YYYY-MM-DD')"
        "  from ods.project p"
        "  left join ods.task_project tp on tp.project_key = p.project_key"
        "  left join ods.task t on t.task_key = tp.task_key"
        " where p.mandays is not null and p.mandays > 0"
        "   and p.status is not null and p.status not in ('Done','Delegated/Dropped')"
        " group by p.project_key, p.name, p.mandays, p.total_minutes, p.status"
        " having coalesce(p.total_minutes,0) >= 1.2 * p.mandays * 480"
        " order by coalesce(p.total_minutes,0) / (p.mandays*480.0) desc"
        " limit 6;"
    )
    if rows is None:
        print("burn: UNREADABLE (Notion ODS unreachable)")
        return []
    if not rows:
        print("no project is over 120% of its manday estimate.")
        return []
    names = []
    for line in rows:
        name, mandays, mins, status, last = (line.split("|") + [""] * 5)[:5]
        mins, mandays = float(mins or 0), float(mandays or 0)
        pct = mins / (mandays * 480.0) * 100.0
        print(f"  {pct:.0f}%: {name} — {mins/60:.1f}h of {mandays*8:.0f}h"
              f" ({mandays} md), {status}, last activity {last}")
        names.append(name)
    return names


def section_context(projects):
    """Last few task descriptions per project: where the work actually stopped."""
    print("\n=== CONTEXT (what was in flight) ===")
    if not projects:
        print("no project to expand.")
        return
    for project in projects[:5]:
        rows = query(
            "select t.name, t.status, to_char(coalesce(t.ended_at, t.started_at),'YYYY-MM-DD'),"
            "       coalesce(t.minutes,0), left(coalesce(t.description,''), 260)"
            "  from ods.task t"
            "  join ods.task_project tp on tp.task_key = t.task_key"
            "  join ods.project p on p.project_key = tp.project_key"
            " where p.name = '" + str(project).replace("'", "''") + "'"
            " order by coalesce(t.ended_at, t.started_at) desc nulls last"
            " limit " + str(CONTEXT_TASKS) + ";"
        )
        print(f"-- {project}")
        if rows is None:
            print("   unreadable")
            continue
        if not rows:
            print("   no logged tasks")
            continue
        for line in rows:
            name, status, date_s, mins, desc = (line.split("|") + [""] * 5)[:5]
            print(f"   {date_s} {int(float(mins or 0)):>4}m {status:<11} {name}")
            if desc.strip():
                print(f"      {desc.strip()}")
    rows = query(
        "select to_char(synced_at,'YYYY-MM-DD HH24:MI'), tasks, projects from ods.ods_meta limit 1;"
    )
    if rows:
        parts = (rows[0].split("|") + [""] * 3)[:3]
        print(f"\nODS snapshot: {parts[0]} ({parts[1]} tasks, {parts[2]} projects)")


def main():
    now = datetime.now(WIB)
    print(f"MORNING FACTS — {now:%a %Y-%m-%d %H:%M} WIB, horizon {HORIZON_H}h")
    events = section_schedule(now)
    projects = section_due(now)
    section_burn()
    # Expand calendar-summary projects too: a meeting tomorrow is about a project
    # even when no task on it is due.
    for summary in events:
        hit = query(
            "select p.name from ods.project p where p.name ilike '%' || "
            + "'" + str(summary).split(" - ")[0].replace("'", "''")[:20] + "' || '%' limit 1;"
        )
        if hit:
            name = hit[0].split("|")[0]
            if name not in projects:
                projects.append(name)
    section_context(projects)
    return 0


if __name__ == "__main__":
    sys.exit(main())
