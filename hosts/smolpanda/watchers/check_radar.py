#!/usr/bin/env python3
"""Anti-doomscroll radar.

Three lanes, two channels:
  notifications — CISA KEV entries added in the last 14 days that name a
                  product the user actually runs. Nothing else: a KEV for
                  some appliance firmware is not signal.
  digest        — HN front page over the points floor, local (Jakarta / BSD /
                  Bandung) developer events, and user-wired feeds from
                  jobs.d/*.json with type=watch_feed.

No API keys. Missing network => one daily-capped finding, exit 0.

Usage: check_radar.py [--check]
"""

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import (  # noqa: E402
    STACK_KEYWORDS, WIB, already_sent, emit, load_jobs, load_state, make_key,
    mark_sent, save_state, today_wib,
)

KEV_URL = ("https://www.cisa.gov/sites/default/files/feeds/"
           "known_exploited_vulnerabilities.json")
HN_URL = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=40"
HN_MIN_POINTS = int(os.environ.get("RADAR_HN_MIN_POINTS", "180"))
KEV_WINDOW_DAYS = 14
UA = {"User-Agent": "hermes-proactive-radar/1.0"}
LOCAL_WORDS = (
    "jakarta", "bsd", "bumi serpong", "tangerang", "bandung", "indonesia",
    "jakarta selatan", "scbd", "kemang", "depok", "bekasi",
)
EVENT_WORDS = (
    "meetup", "conference", "workshop", "talks", "summit", "hackathon",
    "webinar", "community", "event", "bootcamp", "conference 20",
)
MAX_DIGEST_ITEMS = 8


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def kev_lane(state, today, cutoff_date):
    try:
        doc = json.loads(fetch(KEV_URL))
    except Exception:
        key = make_key("radar kev down", today)
        if not already_sent(state, key):
            mark_sent(state, key)
            emit("notifications",
                 "CISA KEV feed unreachable — CVE radar is blind until it recovers.")
        return

    for item in doc.get("vulnerabilities", []):
        added = (item.get("dateAdded") or "")[:10]
        try:
            if datetime.strptime(added, "%Y-%m-%d").date() < cutoff_date:
                continue
        except Exception:
            continue
        blob = f"{item.get('vendorProject','')} {item.get('product','')} " \
               f"{item.get('vulnerabilityName','')}".lower()
        if not any(kw in blob for kw in STACK_KEYWORDS):
            continue
        cve = item.get("cveID") or "?"
        key = make_key(f"kev {cve}")
        if already_sent(state, key):
            continue
        mark_sent(state, key)
        emit("notifications",
             f"KEV {cve} — {item.get('vendorProject','?')} {item.get('product','?')}: "
             f"{item.get('vulnerabilityName','?')}. "
             f"Known exploited since {added}. "
             f"{(item.get('shortDescription') or '')[:180]} "
             f"({item.get('requiredAction','')[:120]})")


def hn_lane(state):
    try:
        doc = json.loads(fetch(HN_URL))
    except Exception:
        return
    shown = 0
    for hit in doc.get("hits", []):
        if shown >= MAX_DIGEST_ITEMS:
            break
        points = hit.get("points") or 0
        if points < HN_MIN_POINTS:
            continue
        title = hit.get("title") or ""
        if not title:
            continue
        obj_id = hit.get("objectID") or ""
        key = make_key(f"hn {obj_id}")
        if already_sent(state, key):
            continue
        mark_sent(state, key)
        url = hit.get("url") or f"https://news.ycombinator.com/item?id={obj_id}"
        comments = hit.get("num_comments") or 0
        emit("digest", f"HN {points}p/{comments}c — {title} {url}")
        shown += 1


def _strip_tags(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _rss_items(raw):
    """Minimal RSS/Atom item extraction — no feedparser on this box."""
    text = raw.decode("utf-8", "replace")
    blocks = re.findall(r"<item[\s>].*?</item>", text, re.S | re.I) + \
        re.findall(r"<entry[\s>].*?</entry>", text, re.S | re.I)
    items = []
    for block in blocks:
        m = re.search(r"<title[^>]*>(.*?)</title>", block, re.S | re.I)
        title = _strip_tags(m.group(1)) if m else ""
        link = ""
        m = re.search(r"<link[^>]*href=\"([^\"]+)\"", block, re.I) or \
            re.search(r"<link[^>]*>(.*?)</link>", block, re.S | re.I)
        if m:
            link = _strip_tags(m.group(1))
        if title:
            items.append((title, link, ""))
    return items


def feed_lane(state, today):
    for job in load_jobs("watch_feed"):
        url = job.get("url")
        slug = job.get("slug")
        if not url:
            continue
        try:
            raw = fetch(url)
        except Exception:
            key = make_key(f"feed down {slug}", today)
            if not already_sent(state, key):
                mark_sent(state, key)
                emit("notifications",
                     f"Watched feed '{job.get('title') or slug}' is unreachable: {url}")
            continue
        keywords = job.get("keywords") or []
        shown = 0
        for title, link, date in _rss_items(raw):
            if keywords and not any(k.lower() in title.lower() for k in keywords):
                continue
            key = make_key(f"feed {slug} {link or title}")
            if already_sent(state, key):
                continue
            mark_sent(state, key)
            emit("digest", f"{job.get('title') or slug} — {title} {link}".strip())
            shown += 1
            if shown >= 5:
                break


def main():
    today = today_wib()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEV_WINDOW_DAYS)).date()
    state = load_state("radar")
    kev_lane(state, today, cutoff)
    hn_lane(state)
    feed_lane(state, today)
    save_state("radar", state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
