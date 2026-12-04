#!/usr/bin/env python3
"""Weekly Nine Dots work-hours report, read from the local ODS.

Same window (Mon 00:00 -> now, GMT+7), same filters (Category = Nine Dots,
Minutes Consumed > 0), same client attribution and the same output layout as
the Notion version it replaces. The only change is where the rows come from:
the ODS in Postgres instead of paginated Notion API calls.

Equivalence was proven before this switch: over 40 weeks the ODS and the Notion
path produced identical per-client AND per-day totals with zero divergence
(~/hermes-work/notion-helix/verify_equivalence.py).

Why bother: one SQL round trip instead of ~8 Notion queries, no rate limits, and
the numbers are reproducible by anyone with the schema.

Prints nothing when there is no data (no_agent cron semantics: empty stdout is
silent).
"""
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

CONTAINER = "notion-helix-notion-ods-1"
TZ = timezone(timedelta(hours=7))
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]



def psql(sql):
    """Rows as lists of strings, tab separated, no header."""
    r = subprocess.run(
        ["/run/current-system/sw/bin/docker", "exec", CONTAINER, "psql", "-U", "notion", "-d", "notion",
         "-t", "-A", "-F", "\t", "-c", sql],
        capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:400] or "psql failed")
    return [line.split("\t") for line in r.stdout.strip().splitlines() if line]


def fmt_hours(minutes):
    return f"{minutes / 60:.2f}h"


def week_rows(start, end):
    """Per (client, day, task) minutes for the window, via the ODS."""
    sql = f"""
    WITH tc AS (
      SELECT t.task_key, t.name, t.minutes, t.status, t.started_at,
             coalesce(
               (SELECT min(p.client_key) FROM task_project tp
                  JOIN project p ON p.project_key = tp.project_key
                 WHERE tp.task_key = t.task_key AND p.client_key IS NOT NULL),
               t.client_key) AS client_key
        FROM task t
       WHERE t.category_key = 'cat:nine_dots'
         AND t.minutes > 0
         AND t.started_at >= '{start.isoformat()}'
         AND t.started_at <= '{end.isoformat()}'
    )
    SELECT coalesce(c.name, 'Unknown') AS client,
           extract(isodow from tc.started_at at time zone 'Asia/Jakarta')::int AS dow,
           tc.name, tc.minutes::int, tc.status
      FROM tc LEFT JOIN client c ON c.client_key = tc.client_key
     ORDER BY 1, 2, tc.started_at, tc.task_key;
    """
    return psql(sql)


def freshness():
    """When the ODS was last swapped, as 'YYYY-MM-DD HH:MM WIB' or None.

    Every report footer carries this: an ODS answer is only as true as its last
    sync, and a silent timer failure should be visible in the output rather than
    implied away.
    """
    rows = psql("SELECT to_char(synced_at AT TIME ZONE 'Asia/Jakarta', "
                "'YYYY-MM-DD HH24:MI') FROM ods.ods_meta "
                "ORDER BY id DESC LIMIT 1;")
    return rows[0][0] if rows and rows[0] else None


def ytd_hours(year):
    """Tracked hours this year, from the month rows Notion states.

    Rounded in SQL, not in Python: the month values are numeric and sum to
    945.65, which Notion's own float accumulator renders as 945.7. Summing in
    Python instead gives 945.6 from binary-float representation, so the report
    would disagree with Notion by 0.1h for no reason.
    """
    rows = psql(f"SELECT coalesce(round(sum(hours),1),0) FROM month "
                f"WHERE name LIKE '% {year}';")
    try:
        return float(rows[0][0]) if rows else 0.0
    except (IndexError, ValueError):
        return 0.0


def main():
    now = datetime.now(TZ)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)

    try:
        rows = week_rows(monday, now)
    except Exception as e:
        print(f"⚠️ Work report failed: ODS query error ({e})")
        sys.exit(1)

    if not rows:
        print(f"📊 **Work Hours — {monday.strftime('%b %d')}–{now.strftime('%b %d')}**"
              f"\n\nNo tracked Nine Dots hours this week.")
        return

    per_client, per_day, status_counts = {}, {}, {}
    for client, dow, name, minutes, status in rows:
        minutes = int(minutes)
        c = per_client.setdefault(client, {"minutes": 0, "tasks": 0})
        c["minutes"] += minutes
        c["tasks"] += 1
        day = DAY_NAMES[int(dow) - 1]
        per_day.setdefault(day, []).append((name, minutes))
        status_counts[status] = status_counts.get(status, 0) + 1

    total_min = sum(c["minutes"] for c in per_client.values())
    week_label = f"{monday.strftime('%b %d')} – {now.strftime('%b %d, %Y')}"

    lines = [f"📊 **Work Hours — Nine Dots ({week_label})**", ""]
    lines.append(f"**Total tracked: {fmt_hours(total_min)}** · {len(rows)} task(s)")
    lines.append("")
    lines.append("**By client:**")
    for client, c in sorted(per_client.items(), key=lambda kv: -kv[1]["minutes"]):
        plural = "s" if c["tasks"] != 1 else ""
        lines.append(f"- {client} — {fmt_hours(c['minutes'])} ({c['tasks']} task{plural})")
    lines.append("")
    lines.append("**By day:**")
    for day in DAY_NAMES:
        if day in per_day:
            detail = ", ".join(
                f"{n.split(' - ')[-1][:40]} ({fmt_hours(m)})"
                for n, m in per_day[day][:4])
            more = f" +{len(per_day[day]) - 4} more" if len(per_day[day]) > 4 else ""
            lines.append(f"- {day}: {fmt_hours(sum(m for _, m in per_day[day]))} — {detail}{more}")
    if status_counts.get("In-Progress"):
        lines.append("")
        lines.append(f"🔄 In-flight: {status_counts['In-Progress']} task(s) with tracked time this week")

    # Calendar meetings. Listed separately because they are NOT hours: a meeting
    # absent from Notion is invisible to every total above, so the only honest
    # thing to do is name it and say whether ODS already covers it. Never folded
    # into the totals — that would invent time.
    try:
        import gcal_meetings as gm
        mtgs = gm.get_meetings(monday, monday + timedelta(days=7))
        today = now.date().isoformat()
        mtgs = [m for m in mtgs if m["date"] <= today]
        if mtgs:
            missing = [m for m in mtgs if not m["logged"]]
            lines.append("")
            lines.append(f"**Meetings (GCal, non-cancelled):** {len(mtgs)}, "
                         f"logged {len(mtgs) - len(missing)}, "
                         f"not in Notion {len(missing)}")
            for m in mtgs:
                mark = "ok" if m["logged"] else "MISSING"
                lines.append(f"- {m['dow']} {m['start']}–{m['end']} "
                             f"{m['summary']} — {mark}")
            if missing:
                lines.append("_Meetings above are not included in the totals. "
                             "Log them in Notion to count them._")
    except Exception as e:
        lines.append("")
        lines.append(f"_Meetings unavailable (calendar error: {str(e)[:80]})_")

    try:
        ytd_h = ytd_hours(now.year)
        if ytd_h > 0:
            lines.append("")
            lines.append(f"**YTD (Notion-tracked tasks):** {ytd_h:.1f}h")
            lines.append("_Note: Notion YTD is the real tracked number "
                         "(BC timesheet may differ). Meetings logged directly "
                         "to BC are not counted here._")
    except Exception:
        pass  # YTD is bonus context; never fail the report over it

    # Always state how old the data is. A stale ODS otherwise looks identical to
    # a fresh one, and the timer failing silently is exactly the failure mode
    # worth surfacing.
    try:
        stamp = freshness()
    except Exception:
        stamp = None
    lines.append("")
    lines.append(f"_ODS data as of {stamp} WIB_" if stamp
                 else "_ODS freshness unknown_")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
