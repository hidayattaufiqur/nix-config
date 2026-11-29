"""Shared helpers for the proactive watchers.

Contract every ``check_*.py`` follows, copied from
``quota_watch.sh -> quota_snapshot.py --check``:

  * silent stdout + exit 0 when nothing crossed a threshold
  * one ``[notifications] ...`` or ``[digest] ...`` line per finding
  * state loaded BEFORE evaluating and saved AFTER, so a daily marker can
    never be wiped by the save that follows it
  * unreadable upstream => one daily-capped finding, never a silent failure
  * missing binary => exit 0 silently

State lives under /var/lib/hermes/watchers (writable by the agent); /etc and
/var/lib root are read-only outside a rebuild, so nothing here may live there.
"""

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

WIB = ZoneInfo("Asia/Jakarta")
STATE_DIR = Path(os.environ.get("WATCHERS_STATE_DIR", "/var/lib/hermes/watchers/state"))
JOBS_DIR = Path(os.environ.get("WATCHERS_JOBS_DIR", "/var/lib/hermes/watchers/jobs.d"))
SENT_TTL_DAYS = 14

# Stack the user actually runs. A KEV entry that matches none of these is
# noise: the catalog covers ~1300 CVEs across every product on earth.
# What Hidayat actually works on and reads about, grouped so a story can be
# scored by which lane it lands in rather than by raw popularity. Weights exist
# because "microsoft" appears in ordinary business news while "x++" appears
# nowhere else, and HN points measure the crowd, not his interests.
INTEREST_WEIGHTS = {
    # day job
    "x++": 5, "d365": 5, "dynamics 365": 5, "axapta": 5, "f&o": 4,
    "finance and operations": 4, "dataverse": 3, "power bi": 3, "powerbi": 3,
    "power platform": 3, "erp": 3, "ssrs": 4,
    # toolchain, where he spends his own time
    "nixos": 4, "nix": 2, "flake": 2, "home-manager": 3, "tailscale": 3,
    "wireguard": 3, "systemd": 2,
    # languages and data
    "golang": 3, "rust": 3, "sqlite": 4, "postgres": 4, "postgresql": 4,
    "typescript": 2, "zig": 2, "elixir": 2,
    # infra and security
    "docker": 2, "podman": 2, "kubernetes": 3, "linux kernel": 3,
    "openssh": 3, "openssl": 3, "supply chain": 3, "cve": 4,
    # ai agents: his side-project lane
    "llm": 3, "mcp": 4, "model context protocol": 4, "agent": 2,
    "agents": 2, "rag": 2, "embedding": 2, "inference": 2,
    "quantization": 2, "ollama": 3, "vllm": 3, "transformer": 2,
    "claude": 2, "codex": 2, "copilot": 2,
}
# Kept for the KEV lane, which asks a different question: is this a product I run.
STACK_KEYWORDS = tuple(INTEREST_WEIGHTS)


def load_state(name):
    """Load ``<name>.json`` defence-in-depth: any error => fresh state."""
    path = STATE_DIR / f"{name}.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            return {}
        doc.setdefault("_sent_keys", [])
        return doc
    except FileNotFoundError:
        return {"_sent_keys": []}
    except Exception:
        # A corrupt state file must not wedge the watcher forever. Keeping the
        # file means a second failure is still visible in journalctl.
        return {"_sent_keys": []}


def save_state(name, doc):
    """Atomic write (tmp + replace) with 14-day TTL pruning of ``_sent_keys``."""
    sent = doc.get("_sent_keys") or []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SENT_TTL_DAYS)).date()
    kept = []
    for key in sent:
        day = key.split("|", 1)[0] if "|" in key else ""
        if day:
            try:
                if datetime.strptime(day, "%Y-%m-%d").date() < cutoff:
                    continue
            except ValueError:
                pass
        kept.append(key)
    doc["_sent_keys"] = kept[-5000:]

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{name}.json"
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=STATE_DIR)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def make_key(text, day=None):
    """Stable identity for a finding: numbers erased, optionally day-scoped.

    Volatile numbers are the whole point — a burn ratio creeping 80.1 -> 80.4
    is the same finding, and re-hashing the digits re-notifies every tick.
    """
    norm = re.sub(r"\d+(?:[.,]\d+)?", "#", text or "")
    norm = re.sub(r"\s+", " ", norm).strip().lower()
    digest = hashlib.sha256(norm.encode()).hexdigest()[:16]
    return f"{day}|{digest}" if day else digest


def already_sent(state, key):
    return key in (state.get("_sent_keys") or [])


def mark_sent(state, key):
    sent = state.setdefault("_sent_keys", [])
    if key not in sent:
        sent.append(key)


def period_wib(unit="day"):
    """A date-shaped dedupe scope: the same finding re-fires once per period.

    ``day``  -> today
    ``week`` -> the Monday of the current ISO week

    Date-shaped on purpose: ``save_state`` prunes ``_sent_keys`` by parsing the
    part before ``|`` as ``%Y-%m-%d``, so a scope has to look like a date or the
    key never expires.
    """
    now = datetime.now(WIB)
    if unit == "week":
        now -= timedelta(days=now.weekday())
    elif unit != "day":
        raise ValueError(f"unknown period unit {unit!r}")
    return now.strftime("%Y-%m-%d")


def today_wib():
    return period_wib("day")


# ── Voice feedback loop ──────────────────────────────────────────────────────
# The checker cannot know what the user changed in the delivered message, but the
# agent can. After a batch is delivered, the agent compares what it sent against
# what actually landed in Discord and records the diff here; proactive-copy reads
# the newest few at the start of the next batch. Append-only JSONL, capped, so a
# chatty week cannot grow it without bound.
EXAMPLES_FILE = STATE_DIR / "copy-examples.jsonl"
EXAMPLES_MAX = 40


def record_example(original, edited, note=""):
    """Append one before/after pair the agent learned from a real edit."""
    entry = {
        "at": datetime.now(WIB).strftime("%Y-%m-%dT%H:%M:%S"),
        "before": (original or "").strip()[:600],
        "after": (edited or "").strip()[:600],
        "note": (note or "").strip()[:200],
    }
    if not entry["before"] or not entry["after"] or entry["before"] == entry["after"]:
        return False
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        lines = []
        if EXAMPLES_FILE.exists():
            lines = [ln for ln in EXAMPLES_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
        lines.append(json.dumps(entry, ensure_ascii=False))
        EXAMPLES_FILE.write_text("\n".join(lines[-EXAMPLES_MAX:]) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


def recent_examples(limit=3):
    """Newest feedback pairs, oldest-first so the agent reads them in order."""
    try:
        lines = [ln for ln in EXAMPLES_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except Exception:
        return []
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


def emit(channel, text):
    """One finding line. The batch runner routes on the ``[channel]`` prefix."""
    print(f"[{channel}] {text.strip()}")


# Shipped defaults live beside the code; runtime additions go in jobs.d. Both are
# read, defaults first so a runtime job with the same slug wins (dedupe is by
# slug, last occurrence kept).
DEFAULT_JOBS_DIR = Path(os.environ.get(
    "WATCHERS_DEFAULT_JOBS_DIR", str(Path(__file__).resolve().parent / "feeds.d")))


def load_jobs(job_type=None):
    """Read feeds.d/*.json then jobs.d/*.json, skipping malformed instead of dying."""
    jobs = []
    by_slug = {}
    for directory in (DEFAULT_JOBS_DIR, JOBS_DIR):
        try:
            paths = sorted(directory.glob("*.json"))
        except Exception:
            continue
        for path in paths:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(doc, dict):
                continue
            doc.setdefault("slug", path.stem)
            by_slug[doc["slug"]] = doc
    for doc in by_slug.values():
        if job_type and doc.get("type") != job_type:
            continue
        jobs.append(doc)
    return jobs


def _unused_load_jobs(job_type=None):
    jobs = []
    try:
        paths = sorted(JOBS_DIR.glob("*.json"))
    except Exception:
        return jobs
    for path in paths:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        doc.setdefault("slug", path.stem)
        if job_type and doc.get("type") != job_type:
            continue
        jobs.append(doc)
    return jobs


def drop_job(slug):
    try:
        (JOBS_DIR / f"{slug}.json").unlink()
    except Exception:
        pass
