---
name: research-sources
description: Use for X/Twitter post reads, Hacker News, YouTube transcripts, App Store reviews via rsrc.
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [research, x, twitter, hackernews, youtube, appstore, rsrc]
    category: research
---

# research-sources (`rsrc`)

`rsrc` is a read-only CLI that returns one JSON object per call. Installed
declaratively at `hosts/smolpanda/research-sources.nix`; binary at
`/run/current-system/sw/bin/rsrc`.

**This skill is ours, not upstream's.** Upstream ships its own SKILL.md, which
documents seven channels — four of which cannot run on this host and one of
which lies. Do not install upstream's skill.

## Which channels work here

| Need | Command | Status |
|---|---|---|
| Read specific X posts / threads / replies | `rsrc x read URL [URL…]`, `rsrc x thread URL`, `rsrc x replies URL` | works, no account (FxTwitter) |
| HN stories / one thread with comments | `rsrc hn search Q [--since DATE] [--limit N]`, `rsrc hn read ID [--comments N]` | works, Algolia public API |
| YouTube details + transcript | `rsrc youtube read URL [--words N]`, `rsrc youtube search Q` | works, `yt-dlp` + `deno` on PATH |
| App Store listing + reviews | `rsrc appstore search NAME [--country CC]`, `rsrc appstore read ID` | works |
| Public LinkedIn post | `rsrc linkedin read URL` | untested success path |
| X search | `rsrc x search Q` | **dead** — FxTwitter returns `upstream_error` |
| Reddit anything | `rsrc reddit …` | **do not use** — see below |
| Instagram | `rsrc instagram read URL` | **unavailable** — needs Ego Lite, macOS-only |

## Reddit is a citation hazard — never quote it

`rsrc reddit read` on the only Linux backend (`arctic-shift`) returns the
**wrong post** and reports success. Verified 2026-11-29, two for two:

```
asked  reddit.com/r/LocalLLaMA/comments/1f2xh0b/
got    reddit.com/r/Femboys4real/comments/1f2xh0b/      ok:true  rejected:[]
```

Arctic Shift keys posts by id alone, so an id resolves to whichever subreddit
actually owns it. `ok: true`, exit `0`, `meta.rejected` empty. If a Reddit URL
must be used, fetch it through `web_extract` and verify the subreddit yourself.

`rsrc reddit search` is unavailable anyway: it requires Ego Lite.

## Reading the envelope

- Exit `0` = at least one item. `66` = ran fine, zero items. `2` = bad args or
  setup. `1` = runtime failure with `error.code`.
- Always check `meta.failed` on multi-URL reads: a bad URL lands there while the
  rest still return and `error` stays `null`.
- `meta.truncated: "request_cap"` = partial answer, budget ran out.
- **Cite only URLs that came back in `items`.** A URL from a summary or another
  model gets `rsrc x read` before it is quoted.
- `error.code` `rate_limited` or `blocked` on X means stop that channel for the
  session; do not retry or route around it.

Full output shape and every error code: `documents/output.md` in the derivation,
or upstream `docs/output.md`.

## Not what this is for

No web search, no ranking, no merging across sites, no caching. Pair with
`web_search`. For GitHub use `gh`. These routes are unofficial; X, Reddit and
LinkedIn restrict automated access, so keep volume low — a search is capped at
25 requests and a timeline at 5.

skipped: per-command reference files (upstream's `references/*.md` describe
channels that do not run here); add when a channel actually gets used.
