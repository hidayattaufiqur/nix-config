#!/usr/bin/env python3
"""Deadlines, project MD burn rate, ODS freshness.

Read-only against the ODS (Postgres `ods` schema, reachable only through the
notion-helix container — it publishes no host port). Writes go to Notion, which
is the skill's job, not this script's.

Tiers (highest precedence first):
  1. chat_override job in jobs.d  -> T-24h, T-3h, overdue (daily)
  2. Notion Timeline Date         -> T-24h, overdue (daily)
  3. project burn >= MD_BURN_WARN_RATIO with >=1 open task -> once a day

Usage: check_deadlines.py [--check]   (--check is the only mode; default too)
"""

import json
import os
import subprocess
import pathlib
import shutil
import urllib.request
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import (  # noqa: E402
    WIB, already_sent, drop_job, emit, load_jobs, load_state, make_key,
    mark_sent, period_wib, save_state, today_wib,
)

CONTAINER = os.environ.get("ODS_CONTAINER", "notion-helix-notion-ods-1")
BURN_RATIO = float(os.environ.get("MD_BURN_WARN_RATIO", "0.80"))
# Hourly sync 08:00-20:00 means 3h of age is a broken sync, not a quiet period.
# At 15h (the twice-daily setting) the threshold could never fire on the 13.7h
# gap it was supposed to guard, so a real failure looked identical to normal.
MAX_ODS_AGE_H = float(os.environ.get("MAX_ODS_AGE_HOURS", "3.0"))
# The sync runs hourly 08:00-20:00 WIB, so overnight the age of the last snapshot is
# expected to grow. Comparing age to the wall clock made a healthy box alert every
# night at 22:00. Grace is the longest normal gap plus slack: 12h from 20:00 to
# 08:00, plus the 3h failure threshold.
ODS_SYNC_HOURS = range(8, 21)
ODS_NIGHT_GRACE_H = float(os.environ.get("ODS_NIGHT_GRACE_HOURS", "15.0"))


def _ods_threshold_h(now_utc):
    """Allowed age before a stale snapshot means a broken sync."""
    local = now_utc.astimezone(WIB)
    if local.hour in ODS_SYNC_HOURS:
        return MAX_ODS_AGE_H
    return max(MAX_ODS_AGE_H, ODS_NIGHT_GRACE_H)
# How often a finding that persists may repeat. Deadlines are per-day: T-24h,
# T-3h and overdue are each a one-shot per calendar day, which is the useful
# cadence. A standing condition — burn over budget, an overdue task that has
# been ignored for weeks — is per-week: repeating it daily trains the user to
# scroll past the channel, and the fact does not change overnight anyway.
STANDING_PERIOD = os.environ.get("STANDING_NOTIFY_PERIOD", "week")
# A project is only "burning" while someone is still on it: an estimate blown
# on work that stopped months ago is history, not a live alert.
BURN_ACTIVE_WINDOW_D = int(os.environ.get("BURN_ACTIVE_WINDOW_DAYS", "45"))
# Delegated work belongs to whoever it was handed to, so it is excluded from
# every lane below — a Delegated leftover must not keep a project in the burn
# lane nor show up as an overdue task.
DEAD_STATUSES = ("Completed", "Discarded", "Delegated")
DEAD_PROJECT_STATUSES = ("Done", "Delegated/Dropped")
JOB_LIFETIME_AFTER_DUE = timedelta(hours=48)
# How far back an overdue Timeline Date still counts as a live deadline.
OVERDUE_ALERT_WINDOW_H = int(os.environ.get("OVERDUE_ALERT_WINDOW_HOURS", str(24 * 45)))
STALE_DIGEST_MIN = 3

SQL_FRESH = "select to_char(synced_at at time zone 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS') from ods.ods_meta order by id desc limit 1;"

SQL_TIMELINE = """
select t.task_key, t.name, t.status, to_char(t.timeline_date,'YYYY-MM-DD'),
       coalesce(to_char(t.started_at at time zone 'Asia/Jakarta','YYYY-MM-DD"T"HH24:MI'), '')
  from ods.task t
 where t.timeline_date is not null
   and t.status not in ('Completed','Discarded','Delegated')
   and t.timeline_date between current_date - {window} and current_date + 2
 order by t.timeline_date
 limit 50;
""".format(window=OVERDUE_ALERT_WINDOW_H // 24)

HERMES_HOME = os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes")

NOTION_DS_TASKS = "fd88b4e2-bb79-4944-91e3-0fd88473bbff"
NOTION_VERSION = "2025-09-03"


def _notion_token():
    """The watcher unit has no NOTION_TOKEN in its environment, so read .env."""
    tok = os.environ.get("NOTION_TOKEN", "").strip()
    if tok:
        return tok
    for line in (pathlib.Path(HERMES_HOME) / ".env").read_text().splitlines():
        line = line.strip()
        if line.startswith("NOTION_TOKEN=") and not line.startswith("#"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def timeline_live():
    """Open tasks with a Timeline Date, straight from Notion.

    The ODS is an hourly snapshot, so a task completed at 17:15 still reads open
    at 17:20. This returns the same pipe-joined rows SQL_TIMELINE does, so the
    lane logic is shared. Returns None when Notion cannot be reached, and the
    caller falls back to the ODS.
    """
    tok = _notion_token()
    if not tok:
        return None
    body = {"page_size": 100, "filter": {"and": [
        {"property": "Status", "status": {"does_not_equal": "Completed"}},
        {"property": "Timeline Date", "date": {"is_not_empty": True}},
    ]}}
    out, cursor = [], None
    for _ in range(5):                      # 500 open+dated tasks is plenty
        if cursor:
            body["start_cursor"] = cursor
        try:
            req = urllib.request.Request(
                f"https://api.notion.com/v1/data_sources/{NOTION_DS_TASKS}/query",
                data=json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {tok}",
                         "Notion-Version": NOTION_VERSION,
                         "Content-Type": "application/json"}, method="POST")
            doc = json.load(urllib.request.urlopen(req, timeout=20))
        except Exception as exc:
            # Fall back to the ODS, but say why on stderr. A silent None here once
            # hid a missing import for several runs.
            print(f"check_deadlines: live Notion failed ({type(exc).__name__}: "
                  f"{str(exc)[:120]}), using the ODS snapshot", file=sys.stderr)
            return None
        for r in doc.get("results", []):
            pr = r.get("properties", {})
            name = "".join(t.get("plain_text", "") for t in
                           (pr.get("Name", {}).get("title") or [])) or "(untitled)"
            st = (pr.get("Status", {}).get("status") or {}).get("name", "")
            td = (pr.get("Timeline Date", {}).get("date") or {}).get("start", "")[:10]
            stt = (pr.get("Start Time", {}).get("date") or {}).get("start", "")[:16]
            if not td or st in DEAD_STATUSES:
                continue
            # Same window the SQL applies. Without it the live path resurfaces
            # months-old backlog that the ODS query deliberately bounds out.
            try:
                age = (datetime.now(WIB).date()
                       - datetime.strptime(td, "%Y-%m-%d").date()).days
            except Exception:
                continue
            if age > OVERDUE_ALERT_WINDOW_H // 24 or age < -2:
                continue
            out.append(f"{r.get('id','')}|{name.replace('|', '/')}|{st}|{td}|{stt}")
        if not doc.get("has_more"):
            break
        cursor = doc.get("next_cursor")
    return out


SQL_STALE_COUNT = """
select count(*)
  from ods.task t
 where t.timeline_date is not null
   and t.status not in ('Completed','Discarded','Delegated')
   and t.timeline_date < current_date - 21;
"""

SQL_BURN = """
with linked as (
  select tp.project_key,
         coalesce(sum(t.minutes), 0)                                    as linked_min,
         count(*) filter (where t.status not in ('Completed','Discarded','Delegated'))
                                                                       as open_mine,
         count(*) filter (where t.status = 'Delegated')                 as open_delegated,
         max(coalesce(t.ended_at, t.started_at))                        as last_activity
    from ods.task_project tp
    join ods.task t on t.task_key = tp.task_key
   group by 1
)
select p.project_key, p.name, round(p.mandays,1),
       -- The project row already carries Notion's own rollup of every task on
       -- the tracker, including tasks that were never linked through
       -- task_project (4 of the 15 TW PowerBI tasks live on TW - Internal
       -- instead). Summing only the linked ones under-reports the burn, which
       -- is what made this lane claim 251% was "already booked" with nothing
       -- left to do. GREATEST keeps a freshly logged unlinked task visible
       -- before Notion's rollup catches up.
       greatest(coalesce(p.total_minutes, 0), coalesce(l.linked_min, 0)),
       coalesce(l.open_mine, 0),
       coalesce(l.open_delegated, 0),
       to_char(l.last_activity, 'YYYY-MM-DD')
  from ods.project p
  left join linked l on l.project_key = p.project_key
 where p.mandays is not null and p.mandays > 0
   and p.status is not null and p.status not in ('Done','Delegated/Dropped')
   and greatest(coalesce(p.total_minutes, 0), coalesce(l.linked_min, 0))
       >= {ratio} * p.mandays * 8 * 60
   -- A project is only "burning" while someone is still on it. Without this,
   -- a stale estimate on an abandoned project keeps alerting forever.
   and coalesce(l.last_activity, p.created_at) >= now() - interval '{active_days} days'
 order by 4 desc
 limit 10;
""".format(ratio=BURN_RATIO, active_days=BURN_ACTIVE_WINDOW_D)

def query(sql):
    """Run one read-only query inside the ODS container. None => unreachable."""
    docker = shutil.which("docker") or "/run/current-system/sw/bin/docker"
    if not shutil.which(docker) and not os.path.exists(docker):
        return None
    try:
        out = subprocess.run(
            [docker, "exec", CONTAINER, "psql", "-U", "notion", "-d", "notion",
             "-AtF", "|", "-c", sql],
            capture_output=True, text=True, timeout=60,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return [line for line in out.stdout.splitlines() if line.strip()]


def rows(lines):
    parsed = []
    for line in lines or []:
        parsed.append(line.split("|"))
    return parsed


def upstream_down(state, period, what):
    key = make_key(f"upstream-down {what}", period)
    if already_sent(state, key):
        return
    mark_sent(state, key)
    emit("notifications",
         f"proactive watcher: {what} unreadable — deadlines/burn alerts are dark "
         f"until it recovers (checked {datetime.now(WIB):%H:%M} WIB).")


def chat_deadlines(state, day, now):
    """Tier 1. Also drops jobs that are past due by more than 48h."""
    for job in load_jobs("deadline"):
        due_raw = job.get("due") or job.get("due_at")
        title = job.get("title") or job.get("slug")
        slug = job.get("slug")
        try:
            due = datetime.fromisoformat(str(due_raw))
        except Exception:
            emit("notifications",
                 f"deadline job '{slug}' has an unparseable due date ({due_raw!r}) — fix jobs.d/{slug}.json")
            continue
        if due.tzinfo is None:
            due = due.replace(tzinfo=WIB)
        hours = (due - now).total_seconds() / 3600.0

        if hours <= 0:
            if now - due > JOB_LIFETIME_AFTER_DUE:
                drop_job(slug)
                continue
            key = make_key(f"overdue chat {title}", day)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"OVERDUE (said in chat): {title} — was due {due:%a %d %b %H:%M} WIB "
                     f"({abs(hours):.0f}h ago). Reply 'done' or give a new date.")
            continue

        if hours <= 3:
            key = make_key(f"t3 chat {title}", day)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"T-3h: {title} — due {due:%H:%M} WIB today. Still open?")
        if hours <= 24:
            key = make_key(f"t24 chat {title}", day)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"T-24h: {title} — due {due:%a %d %b %H:%M} WIB. "
                     f"Not in Notion's Timeline Date; this comes from what you said in chat.")


def notion_deadlines(state, period, now, lines, stale_count):
    """Tier 2. Tasks whose Timeline Date is populated and still open.

    Only a RECENT overdue window alerts (the SQL already bounds it to 21 days).
    The ODS carries years of Delegated tasks whose Timeline Date was never
    cleared; pinging about a 2024 task is noise that trains the user to ignore
    the channel. Older ones collapse into one digest line a day.
    """
    chat_titles = {(j.get("title") or "").strip().lower() for j in load_jobs("deadline")}
    for task_key, name, status, date_s, started_s in rows(lines):
        if name.strip().lower() in chat_titles:
            continue  # Tier 1 already owns this one
        try:
            due = datetime.strptime(date_s, "%Y-%m-%d").replace(hour=17, tzinfo=WIB)
        except Exception:
            continue
        hours = (due - now).total_seconds() / 3600.0
        # A task he is provably ON RIGHT NOW is not forgotten. Two cases:
        #   started today  -> an OVERDUE ping is noise, he has it open
        #   started long ago and still In-Progress -> that is a real stall, keep it
        # Status alone cannot tell them apart, which is how a 3h-into-it task got
        # paged as overdue at 17:00.
        active_today = False
        if started_s:
            try:
                started = datetime.strptime(started_s, "%Y-%m-%dT%H:%M").replace(tzinfo=WIB)
                active_today = started.date() == now.date()
            except Exception:
                active_today = False

        if hours <= 0:
            if active_today:
                continue  # being worked today; not a deadline miss
            key = make_key(f"overdue notion {task_key}", period)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"OVERDUE in Notion: {name} (Timeline Date {date_s}, status {status}).")
        elif hours <= 24:
            key = make_key(f"t24 notion {task_key}", period)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"T-24h: {name} — Notion Timeline Date {date_s} (status {status}).")

    if stale_count >= STALE_DIGEST_MIN:
        key = make_key("stale timeline dates", period)
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("digest",
                 f"{stale_count} open Notion tasks carry a Timeline Date older than "
                 f"{OVERDUE_ALERT_WINDOW_H // 24}d — abandoned dates, not deadlines. "
                 f"Clear them in the Tasks DB so the notification lane stays trustworthy.")


def burn(state, period, lines):
    """Tier 3. Project-level manday burn, once per period per project.

    Two outcomes, deliberately different channels:

    * still live (open work of yours, or an open delegation) -> a notification,
      because it is a decision waiting on you;
    * finished but over budget -> one digest line for ALL such projects,
      because "mark it Done and fix the estimate" is bookkeeping, not a ping.
    """
    finished_over = []
    for project_key, name, mandays, used_min, open_mine, open_delegated, last_act in rows(lines):
        try:
            budget = float(mandays) * 8 * 60
            used = float(used_min)
        except Exception:
            continue
        if budget <= 0:
            continue
        pct = used / budget * 100.0
        mine, delegated = int(open_mine or 0), int(open_delegated or 0)

        if not mine and not delegated:
            finished_over.append(f"{name} {pct:.0f}%")
            continue

        key = make_key(f"burn {project_key}", period)
        if already_sent(state, key):
            continue
        mark_sent(state, key)
        # Used is the project's whole rollup, which includes tasks logged
        # against a sibling project (TW's PowerBI work sits partly on TW -
        # Internal). Never imply every booked hour is one of yours.
        if mine:
            ask = (f"{mine} of your own task(s) still open — finish and log them, "
                   f"or raise the estimate to match.")
        else:
            ask = (f"the only open task is Delegated, so the remaining work is not "
                   f"yours — raise the estimate to match or close the delegation.")
        emit("notifications",
             f"Burn {pct:.0f}% on {name} — {used/60:.1f}h booked against "
             f"{float(mandays)*8:.0f}h ({mandays} md). {ask} "
             f"Hours include every task on the tracker, not just the linked ones. "
             f"Last activity {last_act}.")

    if len(finished_over) >= 2:
        key = make_key("finished over budget", period)
        if not already_sent(state, key):
            mark_sent(state, key)
            # One finding per LINE. Three projects comma-spliced into one
            # sentence is unreadable on a phone even when every figure is right.
            emit("digest",
                 f"{len(finished_over)} projects are over their manday estimate "
                 f"with no open task left\n"
                 + "\n".join(f"- {p}" for p in finished_over)
                 + "\n*mark Done and fix the estimate*, or the burn lane keeps flagging them.")


def main():
    now = datetime.now(WIB)
    day = today_wib()
    period = period_wib(STANDING_PERIOD)   # standing conditions repeat per week
    state = load_state("deadlines")  # load BEFORE evaluating

    chat_deadlines(state, day, now)

    fresh = query(SQL_FRESH)
    if fresh is None:
        upstream_down(state, period, "the Notion ODS (Postgres)")
    else:
        try:
            synced = datetime.fromisoformat(fresh[0].strip()).replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - synced).total_seconds() / 3600.0
            if age_h > _ods_threshold_h(datetime.now(timezone.utc)):
                key = make_key("ods stale", period)
                if not already_sent(state, key):
                    mark_sent(state, key)
                    emit("notifications",
                         f"ODS is {age_h:.1f}h old and the sync runs hourly 08:00-20:00 WIB, "
                         f"so this one is broken rather than overnight. Deadline and burn alerts "
                         f"are using stale data. Check: systemctl --user status notion-ods-sync.service")
        except Exception:
            upstream_down(state, period, "the ODS sync timestamp")

        # Live first: an hourly snapshot cannot see a task completed minutes ago.
        # If Notion is unreachable the ODS still answers, so a live outage degrades
        # to the old behaviour instead of a dark lane.
        live_rows = timeline_live()
        timeline = live_rows if live_rows is not None else query(SQL_TIMELINE)
        if live_rows is not None:
            fresh = ""  # snapshot age is not a fact about live data
        if timeline is None:
            upstream_down(state, period, "ods.task")
        else:
            stale_rows = query(SQL_STALE_COUNT)
            try:
                stale_count = int(stale_rows[0].strip()) if stale_rows else 0
            except Exception:
                stale_count = 0
            notion_deadlines(state, period, now, timeline, stale_count)

        burn_lines = query(SQL_BURN)
        if burn_lines is None:
            upstream_down(state, period, "ods.project (burn rate)")
        else:
            burn(state, period, burn_lines)

    save_state("deadlines", state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
