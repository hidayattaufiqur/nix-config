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
    INTEREST_WEIGHTS, STACK_KEYWORDS, WIB, already_sent, emit, load_jobs,
    load_state, make_key, mark_sent, save_state, today_wib,
)

KEV_URL = ("https://www.cisa.gov/sites/default/files/feeds/"
           "known_exploited_vulnerabilities.json")
HN_URL = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=40"
# HN's front page is 30-40 stories and >=180 points passes about five of them, of
# which maybe one is his. Raw popularity is the wrong gate: it lets a store-music
# story through and holds back a niche MCP bug that matters to him. Score by
# interest instead, and keep a much lower points floor as a crude spam guard.
HN_MIN_POINTS = int(os.environ.get("RADAR_HN_MIN_POINTS", "40"))
HN_MIN_SCORE = int(os.environ.get("RADAR_HN_MIN_SCORE", "3"))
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
# Per feed: how many items one tick may deliver, and how many are swallowed when a
# feed is seen for the first time so installing it does not replay its history.
MAX_FEED_ITEMS = int(os.environ.get("RADAR_MAX_FEED_ITEMS", "2"))
MAX_FEED_BACKFILL = int(os.environ.get("RADAR_FEED_BACKFILL", "25"))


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
    scored = []
    for hit in doc.get("hits", []):
        points = hit.get("points") or 0
        if points < HN_MIN_POINTS:
            continue
        title = hit.get("title") or ""
        if not title:
            continue
        score, matched = interest_score(title)
        if score < HN_MIN_SCORE:
            continue
        scored.append((score, points, hit, matched))
    # Most relevant first, not most upvoted: he wants the story about his stack
    # even when the crowd ranks a funny one higher.
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)

    shown = 0
    for score, points, hit, matched in scored:
        if shown >= MAX_DIGEST_ITEMS:
            break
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
        # The matched terms ride along so the copy step can say WHY this one, and
        # so a bad score is visible instead of mysterious.
        why = f" [{'/'.join(matched[:3])}]" if matched else ""
        emit("digest", f"HN {points}p/{comments}c{why} — {title} {url}")
        shown += 1


def interest_score(title):
    """Weighted keyword score for one headline. Returns (score, matched terms).

    Longest terms match first and consume their span, so "nixos" does not also
    score as "nix" and "postgresql" does not also score as "postgres". Without
    this the same word counts twice and a single mention looks like two topics.
    """
    low = " " + title.lower() + " "
    score, matched = 0, set()
    for term in sorted(INTEREST_WEIGHTS, key=len, reverse=True):
        if term in low:
            score += INTEREST_WEIGHTS[term]
            matched.add(term)
            low = low.replace(term, " \0 ")
    return score, sorted(matched)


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
        items = _rss_items(raw)
        # FIRST CONTACT. With no prior state every item in the feed looks new, so
        # a fresh install would dump 10 items per feed (24 in one tick). Record
        # the current items as already-seen and stay silent; the next genuinely
        # new entry is what deserves a line.
        #
        # The flag is its own key because dedupe keys are HASHED, so scanning
        # _sent_keys for a "feed <slug>" prefix can never match and would make
        # this branch true on every run, silencing the lane permanently.
        seen_flag = make_key(f"feedbackfill {slug}")
        if not already_sent(state, seen_flag):
            for title, link, _ in items[:MAX_FEED_BACKFILL]:
                mark_sent(state, make_key(f"feed {slug} {link or title}"))
            mark_sent(state, seen_flag)
            continue
        shown = 0
        for title, link, date in items:
            if keywords and not any(k.lower() in title.lower() for k in keywords):
                continue
            key = make_key(f"feed {slug} {link or title}")
            if already_sent(state, key):
                continue
            mark_sent(state, key)
            emit("digest", f"{job.get('title') or slug} — {title} {link}".strip())
            shown += 1
            if shown >= MAX_FEED_ITEMS:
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
