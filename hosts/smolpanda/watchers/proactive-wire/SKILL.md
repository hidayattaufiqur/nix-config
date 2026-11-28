---
name: proactive-wire
description: Use when d9s states a deadline, asks to track a feed, or a proactive batch arrives.
version: 1.0.0
author: smolpanda
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [proactive, watchers, deadlines, notion, discord]
---

# Proactive wiring

Two modes. Both are cheap: one file write plus one Notion patch, or one triage
pass over a batch that a deterministic checker already filtered.

## Mode 1 — conversational wiring

Triggers: a deadline spoken in chat ("the NeoMax demo is Thursday 3pm",
"review PR before Friday"), or a request to watch something ("watch the
Tailscale releases", "keep an eye on Go CVEs").

**Deadline.** Write `/var/lib/hermes/watchers/jobs.d/<slug>.json`:

```json
{
  "slug": "neomax_demo",
  "type": "deadline",
  "title": "NeoMax demo",
  "due": "2026-12-04T15:00:00+07:00",
  "source": "chat_override",
  "created": "2026-11-28T17:00:00+07:00"
}
```

- `due` must be timezone-aware ISO 8601 with `+07:00`. Resolve relative words
  ("Thursday 3pm") against today's WIB date and state the resolved date back.
- `slug` = lowercase, underscores, unique. Ask nothing; pick one.
- If a Notion task with that name exists in `ods.task`, also patch its
  `Timeline Date` (see below) — the chat override still wins at alert time.

**Feed.** Same directory, `type: "watch_feed"`, plus `url` (RSS/Atom) and
optional `keywords`:

```json
{"slug": "tailscale_releases", "type": "watch_feed", "title": "Tailscale releases",
 "url": "https://github.com/tailscale/tailscale/releases.atom", "keywords": ["release"]}
```

**Confirmation.** Append one italic line to the reply and nothing more:

```
_Wired proactive check for Thu 04 Dec 15:00 WIB -> #notifications._
```

**Notion patch.** `Timeline Date` lives on the Tasks DB data source
`fd88b4e2-bb79-4944-91e3-0fd88473bbff`. Find the task by title, then:

```
PATCH https://api.notion.com/v1/pages/<page_id>
{"properties": {"Timeline Date": {"date": {"start": "2026-12-04"}}}}
```

Never write to Postgres `ods`; it is a read-only replica rebuilt at 06:00 and
19:45 WIB.

## Mode 2 — batch triage (`[PROACTIVE_WATCHER_BATCH]`)

The batch message is already deduplicated and threshold-filtered. No polling,
no discovery — only judgement, then delivery.

1. **Resolve before delivering.** For each finding, check Hindsight
   (`hindsight_recall`, called directly — never through `tool_call`) for a later
   commitment that supersedes it ("already told him", "task shipped Tuesday",
   "deadline moved"). Drop superseded findings silently.
2. **Verify a live task only when the finding is a deadline and the clock is
   inside the ODS swap gap (06:00–19:45 WIB).** Query the Tasks data source
   `fd88b4e2-bb79-4944-91e3-0fd88473bbff` filtered to that task, or
   `mcp__notion__API_retrieve_a_page` if you already hold the page id. One
   query per task, no paging through the whole database. Completed / Discarded
   ⇒ drop the finding.
3. **Free-block framing.** For deadline findings, check today's calendar for a
   free block (`gws calendar events list`, or the google-workspace
   `google_api.py` fallback) and say when he can actually do it. If the
   calendar is unavailable, say so in one clause; do not guess.
4. **Nothing survives ⇒ reply exactly** `NO_REPLY` and stop. No explanation,
   no "nothing to report".
5. **Delivery is handled by the webhook route** (the finding text is posted to
   #notifications with the mention prefix already applied, or #digest without
   one). Your job is the final text; do not call send_message.
6. **Budget: at most 4 tool calls per batch.** The checker already did the
   counting. Never re-derive its numbers by listing database rows — if you want
   a breakdown, use `check_deadlines.py`'s own SQL in one query.

## Hard rules

- `#notifications` messages must start with `<@384880233288957952>`.
  `#digest` must never contain that mention.
- One line per finding. Lead with the verdict (overdue / burn % / CVE id).
- Never invent a Notion status, a calendar slot, or a quota number you did not
  read from a tool in this turn.
- Burn rate is project-level: `SUM(task.minutes)` through `task_project`
  against `project.mandays * 8 * 60`. Never sum via `task.client_key`.
- Task `Status` vocabulary is exactly `Do Later`, `Do Today`, `In-Progress`,
  `Delegated`, `Discarded`, `Completed`. Project status adds `To Do`,
  `Pending User Testing`, `Done`, `Delegated/Dropped`. `Done` is not a task
  status — the API rejects it.
