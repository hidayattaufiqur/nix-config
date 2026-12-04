#!/usr/bin/env python3
"""weekly_card.py — weekly Nine Dots card (JSON collector).

Delegates the ODS half to ``timesheet_card.collect`` so the weekly image and the
daily image are the same picture from the same SQL — two collectors for one
number is how they drift. What this adds for the weekly cadence:

  * the week closes on Sunday, not today, so future days render as empty
  * client split, which the daily card does not carry
  * calendar meetings, marked logged / not-in-Notion

Usage:
    weekly_card.py [--json PATH] [--week YYYY-MM-DD]
Output: JSON consumed by ``render_report.py weekly``.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta

import timesheet_card as tc
import gcal_meetings as gm

WIB = tc.WIB


def _client_split(ms: str, ss: str) -> list[dict]:
    rows = tc._psql(f"""
    WITH x AS (
      SELECT t.task_key, t.minutes,
             coalesce(
               (SELECT min(p.client_key) FROM task_project tp
                  JOIN project p ON p.project_key = tp.project_key
                 WHERE tp.task_key = t.task_key AND p.client_key IS NOT NULL),
               t.client_key) AS client_key
        FROM ods.task t
       WHERE t.category_key = 'cat:nine_dots' AND t.minutes > 0
         AND coalesce(t.timeline_date,
                      (t.started_at AT TIME ZONE 'Asia/Jakarta')::date)
             BETWEEN '{ms}' AND '{ss}')
    SELECT coalesce(c.name,'Unknown'), count(*), round(sum(x.minutes)/60.0, 2)
      FROM x LEFT JOIN client c ON c.client_key = x.client_key
     GROUP BY 1 ORDER BY 3 DESC;""")
    return [{"name": r[0], "tasks": int(r[1]), "hours": float(r[2])} for r in rows]


def main() -> int:
    anchor = datetime.now(WIB).date()
    if "--week" in sys.argv:
        anchor = date.fromisoformat(sys.argv[sys.argv.index("--week") + 1])

    doc = tc.collect(anchor)
    mon, sun = tc.week_bounds(anchor)
    doc["week_end"] = sun.isoformat()
    doc["clients"] = _client_split(doc["week_start"], sun.isoformat())

    try:
        mtgs = gm.get_meetings(
            datetime.combine(mon, datetime.min.time()).replace(tzinfo=WIB),
            datetime.combine(sun + timedelta(days=1),
                             datetime.min.time()).replace(tzinfo=WIB))
        # A meeting in the future has nothing to be missing from yet.
        today = datetime.now(WIB).date().isoformat()
        for m in mtgs:
            m["future"] = m["date"] > today
        doc["meetings"] = [m for m in mtgs if not m["future"]]
        doc["meetings_future"] = sum(1 for m in mtgs if m["future"])
        doc["meeting_minutes"] = sum(m["minutes"] for m in doc["meetings"])
        doc["meetings_unlogged"] = [m for m in doc["meetings"] if not m["logged"]]
    except Exception as e:      # calendar down must never sink the hours card
        doc["meetings"] = []
        doc["meetings_error"] = str(e)[:160]

    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w",
                  encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=1))
    else:
        print(json.dumps(doc, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
