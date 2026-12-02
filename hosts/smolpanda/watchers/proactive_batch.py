#!/usr/bin/env python3
"""Deterministic batch runner for the proactive watchers.

Runs every check_*.py. If none prints anything, exits 0 without touching the
network — that is the whole point: an LLM session must never be woken to
discover there is nothing to say.

When there IS output, each line is routed by its ``[channel]`` prefix and
POSTed to the matching Hermes webhook route (HMAC-signed), where the
proactive-wire skill does the judgement work.

Routing table (line prefix -> route -> Discord channel):
  [notifications] -> proactive-notify -> #notifications (pings d9s)
  [digest]        -> proactive-digest -> #digest       (never pings)

Both routes are declared in $HERMES_HOME/webhook_subscriptions.json by the
NixOS activation script, sharing the secret at $WATCHERS_DIR/webhook-secret.

Env:
  WATCHERS_DIR            default /var/lib/hermes/watchers
  HERMES_WEBHOOK_PORT     default 8644
  QUOTA_WATCH_INCLUDE=1   also run quota_watch.sh (see note in main())
"""

import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from watcher_core import recent_examples  # noqa: E402

WATCHERS_DIR = Path(os.environ.get("WATCHERS_DIR", "/var/lib/hermes/watchers"))
BIN_DIR = WATCHERS_DIR / "bin"
STATE_DIR = WATCHERS_DIR / "state"
PYTHON = os.environ.get("WATCHERS_PYTHON") or "/run/current-system/sw/bin/python3"
PORT = os.environ.get("HERMES_WEBHOOK_PORT", "8644")
SECRET_FILE = WATCHERS_DIR / "webhook-secret"
# Personal data lives outside the repo (which is public) at $HERMES_HOME/context.
HERMES_HOME = Path(os.environ.get("HERMES_HOME", "/var/lib/hermes/.hermes"))
# check_horizon is last: it is the only lane that sees dated things
# (birthdays, certification expiries) the other lanes are blind to by design.
CHECKERS = ("check_deadlines.py", "check_gcal.py", "check_radar.py", "check_horizon.py")
ROUTES = {"notifications": "proactive-notify", "digest": "proactive-digest"}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def run_checker(name):
    path = BIN_DIR / name
    if not path.exists():
        log(f"proactive-batch: missing {path} — skipping")
        return ""
    env = dict(os.environ)
    env.update({
        "WATCHERS_STATE_DIR": str(STATE_DIR),
        "WATCHERS_JOBS_DIR": str(WATCHERS_DIR / "jobs.d"),
        "WATCHERS_PYTHON": PYTHON,
        "PYTHONPATH": str(BIN_DIR),
    })
    try:
        out = subprocess.run([PYTHON, str(path), "--check"], capture_output=True,
                             text=True, timeout=180, env=env)
    except Exception as exc:
        log(f"proactive-batch: {name} crashed: {exc}")
        return ""
    if out.returncode != 0:
        # A broken checker must be visible, not silent: the watcher's own
        # unreadable-upstream path already emits a daily-capped finding, so a
        # nonzero exit means a code bug — surface it once a day via journald
        # and let the notification lane carry the user-facing line.
        log(f"proactive-batch: {name} exit {out.returncode}: {out.stderr.strip()[:400]}")
        return f"[notifications] Watcher {name} failed (exit {out.returncode}) — that check is blind until fixed.\n"
    if out.stderr.strip():
        log(f"proactive-batch: {name} stderr: {out.stderr.strip()[:400]}")
    return out.stdout


def split_lines(blob):
    buckets = {}
    for raw in blob.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and "]" in line:
            channel, _, body = line[1:].partition("]")
            channel = channel.strip().lower()
        else:
            channel, body = "notifications", line
        body = body.strip()
        if body:
            buckets.setdefault(channel, []).append(body)
    return buckets


def post(route, message, secret):
    """Signed POST to the local gateway. Returns (ok, detail)."""
    body = json.dumps({
        "event_type": "proactive",
        "message": message,
        "source": "hermes-proactive-watchers",
    }).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/webhooks/{route}",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": ts,
            "X-Webhook-Signature-V2": sig,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return True, f"{resp.status} {resp.read()[:200].decode(errors='replace')}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} {exc.read()[:200].decode(errors='replace')}"
    except Exception as exc:
        return False, str(exc)


def main():
    blob = "".join(run_checker(name) for name in CHECKERS)

    # quota_watch.sh is deliberately NOT in the default set: its findings are
    # already delivered by the "Subscription watch" and "Subscription digest"
    # cron jobs (e54bee57d631 / 512937b2f5d7). Including it here would double-
    # post every quota alert. Set QUOTA_WATCH_INCLUDE=1 to fold it in anyway.
    if os.environ.get("QUOTA_WATCH_INCLUDE") == "1":
        script = Path("/var/lib/hermes/.hermes/scripts/quota_watch.sh")
        if script.exists():
            try:
                out = subprocess.run([str(script)], capture_output=True, text=True, timeout=180)
                blob += out.stdout
            except Exception as exc:
                log(f"proactive-batch: quota_watch crashed: {exc}")

    # Findings are deduped by the checkers BEFORE delivery, so a failed POST
    # would otherwise lose them until the TTL expires. Spool instead: an
    # undelivered line is re-sent on the next tick and dropped only once the
    # gateway accepts it.
    pending = WATCHERS_DIR / "pending.log"
    if pending.exists():
        try:
            blob = pending.read_text(encoding="utf-8") + blob
        except Exception:
            pass

    buckets = split_lines(blob)
    if not buckets:
        return 0

    if not SECRET_FILE.exists():
        log(f"proactive-batch: no secret at {SECRET_FILE} — cannot deliver, findings follow")
        print(blob)
        return 1
    secret = SECRET_FILE.read_text(encoding="utf-8").strip()

    # Voice feedback: d9s's own edits to past deliveries, injected as context so
    # the agent matches what he actually changed instead of what we assumed.
    # Added per bucket AFTER routing, so a non-prefixed line cannot be misfiled
    # as a finding.
    examples = recent_examples(3)
    if examples:
        block = ["[VOICE CORRECTIONS — his own edits to earlier notifications.",
                 "These are style reference, NOT findings. Do not deliver them, do not",
                 "treat them as things to report. Match the 'after' voice.]"]
        for ex in examples:
            block.append(f"before: {ex['before']}")
            block.append(f"after:  {ex['after']}")
        voice_context = "\n".join(block) + "\n\n"

    # Who he is. Lives at ~/.hermes/context/me-digest.md, NOT in the flake: it is
    # personal data, the repo is public, and a horizon or model edit must not need
    # a commit and a switch. Absent or unreadable is not fatal — the copy contract
    # still produces correct output, just less tailored.
    model_context = ""
    model_file = HERMES_HOME / "context" / "me-digest.md"
    try:
        model_context = model_file.read_text(encoding="utf-8").strip()
        if model_context:
            head = "[WHO YOU ARE TALKING TO — from his own model. Style and "
            head += "judgement reference, NOT findings. Do not deliver any of it.]\n"
            model_context = head + model_context + "\n\n"
    except OSError:
        log(f"proactive-batch: no model at {model_file}, delivering without it")

    failed_lines = []
    for channel, lines in buckets.items():
        route = ROUTES.get(channel)
        if not route:
            log(f"proactive-batch: unknown channel {channel!r}, folded into notifications")
            route = ROUTES["notifications"]
        payload = model_context + (voice_context if examples else "") + "\n".join(lines)
        ok, detail = post(route, payload, secret)
        log(f"proactive-batch: {channel} -> {route}: {'ok' if ok else 'FAILED'} ({detail})")
        if not ok:
            failed_lines.extend(f"[{channel}] {line}" for line in lines)

    if failed_lines:
        pending.write_text("\n".join(failed_lines) + "\n", encoding="utf-8")
        return 1
    if pending.exists():
        pending.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
