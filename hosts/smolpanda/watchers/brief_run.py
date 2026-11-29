#!/usr/bin/env python3
"""Post the morning brief.

Run by a systemd timer at 06:30 WIB. Collects facts with check_briefing.py, then
POSTs them to the proactive-brief webhook route, where an agent with real tools
turns them into a brief.

Deliberately NOT part of proactive_batch.py: that runner is silence-first and
fans out to the two rewrite-only lanes. The brief always speaks, and it is the
one lane allowed a real agent turn, so it gets its own thin entry point.

Usage: brief_run.py [--dry-run]
  --dry-run prints the payload instead of posting it, for verifying the facts
  without pinging anyone.
"""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher_core import WIB  # noqa: E402
import hashlib
import hmac
import time

DIR = Path(os.environ.get("WATCHERS_DIR", "/var/lib/hermes/watchers"))
SECRET_FILE = Path(os.environ.get("WATCHERS_SECRET", str(DIR / "webhook-secret")))
PORT = os.environ.get("HERMES_WEBHOOK_PORT", "8644")
ROUTE = "proactive-brief"
PY = os.environ.get("WATCHERS_PYTHON") or "/run/current-system/sw/bin/python3"
BRIEFING = Path(__file__).resolve().parent / "check_briefing.py"
MAX_BODY = 200_000


def sign(secret, body, ts):
    """V2 signature: sha256(timestamp + '.' + body), hex."""
    return hmac.new(secret, f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def post(payload, secret):
    """Signed POST. The adapter routes on the JSON envelope's event_type, so a raw
    text body is accepted with HTTP 200 and silently discarded as 'unknown'."""
    ts = str(int(time.time()))
    if len(payload.encode("utf-8")) > MAX_BODY:
        payload = payload[:MAX_BODY] + "\n[truncated: facts sheet too long]"
    body = json.dumps({
        "event_type": "proactive",
        "message": payload,
        "source": "hermes-morning-brief",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/webhooks/{ROUTE}",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Signature-V2": sign(secret, body, ts),
            "X-Webhook-Timestamp": ts,
            "X-Request-ID": f"brief-{ts}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return True, resp.read().decode("utf-8", "replace")[:200]
    except Exception as exc:
        return False, str(exc)[:200]


def main():
    dry = "--dry-run" in sys.argv

    facts = subprocess.run(
        [PY, str(BRIEFING)],
        capture_output=True, text=True, timeout=300, env=dict(os.environ),
    )
    if facts.returncode != 0:
        # A broken collector must say so rather than deliver an empty brief: an
        # empty brief reads as "nothing to do today", which is a dangerous lie.
        detail = (facts.stderr or "").strip().splitlines()
        line = detail[-1] if detail else f"exit {facts.returncode}"
        payload = (f"[PROACTIVE_MORNING_BRIEF] channel=#notifications\n\n"
                   f"COLLECTOR FAILED: check_briefing.py exited {facts.returncode}: {line}\n\n"
                   f"Write one short line telling him the morning brief is unavailable "
                   f"and why, then stop.")
        if dry:
            print(payload)
            return 0
        if not SECRET_FILE.exists():
            print("no webhook secret", file=sys.stderr)
            return 1
        ok, detail2 = post(payload, SECRET_FILE.read_bytes().strip())
        print(f"brief(failed) -> {ROUTE}: {'ok' if ok else 'FAILED'} ({detail2})",
              file=sys.stderr)
        return 0 if ok else 1

    payload = (f"[PROACTIVE_MORNING_BRIEF] channel=#notifications\n\n"
               f"{facts.stdout.strip()}")
    if dry:
        print(payload)
        return 0

    if not SECRET_FILE.exists():
        print(f"missing {SECRET_FILE}", file=sys.stderr)
        return 1
    ok, detail = post(payload, SECRET_FILE.read_bytes().strip())
    print(f"brief -> {ROUTE}: {'ok' if ok else 'FAILED'} ({detail})", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
