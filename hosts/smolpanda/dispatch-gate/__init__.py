"""dispatch-gate — a fan-out must fit in the host before it starts.

The problem
-----------
On a 7.9 GB box the gateway, its MCP children, hindsight-api, postgres, chromium
and a couple of stray node servers already hold ~3.5 GB before any work starts.
A ``delegate_task`` batch of three then adds three in-process agents to the SAME
cgroup — there is no cgroup per subagent, so one batch can pull the gateway over
the cliff and every child dies mid-run with the parent, which is exactly the
failure that keeps showing up as "workers died and the card retried".

Kanban worker dispatch has its own cap and no veto hook, so it is governed by
static config (``kanban.max_in_progress``). ``delegate_task`` is the surface where
a static number is not enough: three children are cheap on an idle host and fatal
next to a nix eval, and only a live read can tell the difference.

Design
------
  * ``pre_tool_call`` on ``delegate_task`` only. Hermes passes ``tool_name`` and
    ``args``; a returned ``{"action": "block", "message": ...}`` becomes the tool
    result the model sees, so the model — not the gate — decides what to do next.
    Nothing is queued: "serialize" here means "refuse the batch, keep the one".

  * Blocks only a MULTI-task batch. ``len(tasks) <= 1`` always passes. One
    subagent on a loaded host is slow; three is an OOM. Gating the single case
    would make delegation unusable during exactly the work that needs it.

  * Decides on ``MemAvailable``, never ``free``. ``MemAvailable`` counts
    reclaimable page cache; ``MemTotal - MemUsed`` does not, and on this host the
    difference was 745 MB free vs 3011 MB available in the same ``free -m``.

  * CPU is LOGGED, never gated. Load 4.4 on 4 cores is this host's resting state
    when it is healthy; a CPU gate would refuse every batch permanently, which
    trains the operator to disable the gate rather than trust it.

  * Fails OPEN. An unreadable /proc, a missing key, or any exception allows the
    call. Asymmetry: a wrongly-allowed spawn costs one retry, a wrongly-blocking
    gate silently halts all delegation on a headless gateway. The refusal path
    is itself wrapped so a malformed message cannot turn into a crash.

  * Budget: pure ``open()`` + ``read()``, no subprocess, no psutil, ~1 ms. A slow
    hook would stall the tool path it is meant to protect.

Tuning (env, no rebuild needed)
-------------------------------
    DISPATCH_GATE_MODE        enforce | dry-run | off   (default: enforce)
    DISPATCH_GATE_MIN_AVAIL_MB  int, default 1228       -> below this a batch is refused
    DISPATCH_GATE_LOG         path to the JSONL verdict log (default: next to this file)
    DISPATCH_GATE_HEAVY       comma-separated regexes; a task whose goal/context
                              matches any of them is never delegated, even alone

``dry-run`` logs what it WOULD have blocked and allows everything — ship it that
way first if the threshold is ever in doubt; ``decisions.jsonl`` is the record
that proves whether the number is right.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

logger = logging.getLogger("dispatch-gate")

MODE = (os.environ.get("DISPATCH_GATE_MODE", "enforce") or "enforce").strip().lower()
MIN_AVAIL_MB = int(os.environ.get("DISPATCH_GATE_MIN_AVAIL_MB", "1228") or 1228)
LOG_PATH = Path(
    os.environ.get("DISPATCH_GATE_LOG")
    or str(Path(__file__).resolve().parent / "decisions.jsonl")
)

# Commands with a >2 GB peak. A subagent is a THREAD in the gateway's own
# cgroup, so one of these inside a child is not "a slow child" — it is the
# gateway and every sibling dying together. Measured on this host: a
# `npm run build` inside a 1200M worker cgroup produced 280,988 throttle events
# and never finished; a flake `nix eval` needs ~6 GB.
#
# This is a pattern match on the task TEXT, not a memory measurement — a
# pre_tool_call hook cannot know a future RSS. It is safe *because* of which way
# it can be wrong: a false positive runs the work in the parent session
# instead, which is where it belonged anyway. A false negative falls through to
# the MemoryMax backstop on the unit.
DEFAULT_HEAVY = (
    r"\bnixos-rebuild\b",
    r"\bnix\s+(build|eval|develop|shell)\b",
    r"\bnpm\s+(install|ci|run\s+build)\b",
    r"\byarn\s+(install|build)\b",
    r"\bpnpm\s+(install|build)\b",
    r"\b(cargo|go|gradle|maven)\s+(build|test)\b",
    r"\bdocker\s+(build|compose\s+build)\b",
    r"\bnix-store\s+--?gc\b",
    r"\bsystemd-run\b",
)
HEAVY = tuple(
    p.strip()
    for p in (os.environ.get("DISPATCH_GATE_HEAVY") or ",".join(DEFAULT_HEAVY)).split(",")
    if p.strip()
)
_HEAVY_RE = re.compile("|".join(f"(?:{p})" for p in HEAVY), re.IGNORECASE) if HEAVY else None

GATED_TOOL = "delegate_task"


def _task_texts(args: dict) -> list[str]:
    """Every piece of user-supplied text in a delegate_task call."""
    out: list[str] = []
    for key in ("goal", "context"):
        val = args.get(key)
        if isinstance(val, str):
            out.append(val)
    tasks = args.get("tasks")
    if isinstance(tasks, list):
        for t in tasks:
            if isinstance(t, dict):
                for key in ("goal", "context"):
                    val = t.get(key)
                    if isinstance(val, str):
                        out.append(val)
    return out


def _heavy_hit(args: dict) -> str | None:
    """First heavy-pattern match across the call's texts, or None."""
    if _HEAVY_RE is None:
        return None
    for text in _task_texts(args):
        m = _HEAVY_RE.search(text)
        if m:
            return m.group(0)
    return None



def _read_mem_available_mb() -> int | None:
    """MemAvailable in MiB. None when /proc/meminfo is unreadable/odd."""
    try:
        with open("/proc/meminfo", "r", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _read_pressure() -> dict:
    """PSI memory pressure. Empty dict when unavailable (kernels < 4.20)."""
    out: dict[str, float] = {}
    try:
        with open("/proc/pressure/memory", "r", encoding="ascii", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if not parts:
                    continue
                kind = parts[0]  # "some" | "full"
                for kv in parts[1:]:
                    if kv.startswith("avg10="):
                        out[kind] = float(kv.split("=", 1)[1])
    except (OSError, ValueError, IndexError):
        return {}
    return out


def _cpu_load() -> float | None:
    """1-minute load average, for the log only. Never a gate."""
    try:
        with open("/proc/loadavg", "r", encoding="ascii") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _log(record: dict) -> None:
    """Append one verdict. Best-effort: a broken log never blocks a call."""
    try:
        record.setdefault("ts", round(time.time(), 3))
        record.setdefault("mode", MODE)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":")) + "\n")
    except Exception:  # pragma: no cover - log must never raise
        pass


def _on_pre_tool_call(tool_name: str = "", args: dict | None = None, **_: object):
    # Cheapest possible rejection first: one string compare, zero syscalls.
    if tool_name != GATED_TOOL:
        return None
    if MODE == "off":
        return None

    started = time.monotonic()
    try:
        # The real caller coerces non-dict args to {} before the hook fires, but
        # tolerate a JSON string anyway: a payload that arrives as text must not
        # turn the heavy-command rule into a silent fail-open.
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                args = {}
        args = args if isinstance(args, dict) else {}

        # Heavy-command check runs FIRST and applies to a single task too: this
        # is the ">2 GB must be done by the parent, not a subagent" rule, and it
        # is not a headroom question. A child is a thread in the gateway's
        # cgroup; a build inside it kills the parent, not just itself.
        hit = _heavy_hit(args)
        if hit is not None:
            if MODE == "dry-run":
                _log({"tool": tool_name, "verdict": "would_block",
                      "reason": f"heavy_command:{hit}", "elapsed_ms": _ms(started)})
                return None
            _log({"tool": tool_name, "verdict": "block",
                  "reason": f"heavy_command:{hit}", "elapsed_ms": _ms(started)})
            return {"action": "block", "message": _heavy_message(hit)}

        tasks = args.get("tasks")
        n_tasks = len(tasks) if isinstance(tasks, list) and tasks else 1
        if n_tasks <= 1:
            # A single child doing light work is never the thing that OOMs.
            # Stay out of the way and don't pay for a log line on the hot path.
            return None

        avail = _read_mem_available_mb()
        if avail is None:
            # Fail OPEN: unreadable /proc means no protection, not no work.
            _log({"tool": tool_name, "tasks": n_tasks, "verdict": "allow",
                  "reason": "meminfo_unreadable", "elapsed_ms": _ms(started)})
            return None

        pressure = _read_pressure()
        load = _cpu_load()
        short = avail < MIN_AVAIL_MB

        base = {
            "tool": tool_name,
            "tasks": n_tasks,
            "mem_available_mb": avail,
            "min_avail_mb": MIN_AVAIL_MB,
            "psi_mem_some": pressure.get("some"),
            "psi_mem_full": pressure.get("full"),
            "load1": load,
        }

        if not short:
            _log({**base, "verdict": "allow",
                  "reason": "headroom_ok", "elapsed_ms": _ms(started)})
            return None

        if MODE == "dry-run":
            _log({**base, "verdict": "would_block",
                  "reason": "low_mem_available", "elapsed_ms": _ms(started)})
            return None

        # Enforcement. Message is a directive, not an apology: the model has to
        # know the fallback or it retries the same batch and burns the turn this
        # gate exists to protect.
        msg = (
            f"dispatch-gate: refusing a {n_tasks}-task batch — "
            f"MemAvailable {avail} MB < {MIN_AVAIL_MB} MB floor"
            + (f", PSI memory full avg10={pressure['full']:.0f}%" if "full" in pressure else "")
            + ". Nothing was spawned. Retry now with ONE task (goal=…, no batch "
              "array); do the rest after the first child returns, or do the work "
              "in this session instead if the task needs more than ~2 GB of RAM "
              "(builds, nix eval, npm install, indexer runs). Do not re-issue the "
              "same batch in this turn."
        )
        _log({**base, "verdict": "block",
              "reason": "low_mem_available", "elapsed_ms": _ms(started)})
        return {"action": "block", "message": msg}
    except Exception as exc:  # pragma: no cover - fail open, always
        try:
            _log({"tool": tool_name, "verdict": "allow",
                  "reason": f"gate_error: {type(exc).__name__}: {exc}",
                  "elapsed_ms": _ms(started)})
        except Exception:
            pass
        logger.warning("dispatch-gate: allow (internal error: %s)", exc)
        return None


def _heavy_message(hit: str) -> str:
    return (
        f"dispatch-gate: '`{hit}`' must not run inside a subagent. A child agent "
        "is a THREAD in this gateway's cgroup, so a >2 GB command kills the "
        "gateway and every sibling with it — that is the OOM shape here. "
        "Nothing was spawned. Do this work in the current session instead: "
        "`terminal(background=True, notify_on_complete=True)` with the command "
        "pinned out of the gateway cgroup, e.g. `systemd-run --user --scope "
        "--collect -p MemoryMax=6G -- <command>`. Delegate only the reading, "
        "analysis, or reporting around the build — never the build itself."
    )


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    logger.info(
        "dispatch-gate: active mode=%s min_avail=%dMB log=%s",
        MODE, MIN_AVAIL_MB, LOG_PATH,
    )
