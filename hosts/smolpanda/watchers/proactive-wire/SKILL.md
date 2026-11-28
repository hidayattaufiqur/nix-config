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

The batch message is already deduplicated, threshold-filtered and resolved. No
polling, no discovery, no verification — only judgement, then text.

**This runs in a webhook session with no shell, no calendar and no Hindsight
tools.** The tool list is small and fixed; if you find yourself calling
`tool_search` to hunt for one, stop, because it is not there. Step 1 is the
whole job.

1. **Rewrite and return.** Each `[notifications]` / `[digest]` line is a finding
   the checker already proved against the database. Apply the copy contract and
   return the text. That is the entire task.
2. **Drop a finding only when it is self-evidently stale on its face** — the
   status in the line itself says Completed or Discarded. Do not go looking for
   a fresher status, because you cannot reach one.
3. **Nothing survives ⇒ reply exactly** `NO_REPLY` and stop. No explanation.
4. **Delivery is the route's job.** The finding text is posted to #notifications
   with the mention prefix, or #digest without one. Never call send_message.
5. **Budget: zero tool calls.** A batch that spends an API call is a bug. The
   deterministic layer did the work precisely so this step could be pure text.

### What NOT to do in a batch

Every one of these was tried in production and wasted the whole tick:

- `tool_search` for `hindsight`, `calendar`, `terminal`, `date` — not available
  in this session, and the batch needs none of them.
- Re-querying Notion to confirm a task is still open. The line already carries
  its status, quoted from the database.
- Checking the calendar for a free block. The checker does not supply a slot, so
  inventing the question produces an answer it cannot verify.
- Re-deriving a burn figure from task rows. `check_deadlines.py` already applied
  the rollup rule.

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
