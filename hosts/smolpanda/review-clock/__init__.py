"""review-clock plugin: a model cannot feel time pass, so its card's clock is put in front of it."""

import logging
import os
import re
import sqlite3
import time

logger = logging.getLogger(__name__)

BOARD = "/var/lib/hermes/.hermes/kanban.db"
STOP_AT = 0.75
FINISHING = {"kanban_complete", "kanban_block", "kanban_comment", "kanban_show", "kanban_heartbeat"}
VERDICT_FILE = re.compile(r"(-janus(-\d+)?|/verdict)\.md\Z")

_run: tuple[float, float] | None = None
_looked = False


def _card_run() -> tuple[float, float] | None:
    global _run, _looked
    if _looked:
        return _run
    _looked = True
    run_id = os.environ.get("HERMES_KANBAN_RUN_ID", "").strip()
    if not run_id:
        return None
    try:
        board = sqlite3.connect(f"file:{os.environ.get('HERMES_KANBAN_DB') or BOARD}?mode=ro", uri=True, timeout=2)
        try:
            row = board.execute(
                "select started_at, max_runtime_seconds from task_runs where id = ?", (int(run_id),)
            ).fetchone()
        finally:
            board.close()
    except (sqlite3.Error, ValueError) as exc:
        logger.warning("review-clock: no clock for run %s: %s", run_id, exc)
        return None
    if row and row[0] and row[1]:
        _run = (float(row[0]), float(row[1]))
    return _run


def _reviewer() -> bool:
    return "janus" in (os.environ.get("HERMES_PROFILE"), os.path.basename(os.environ.get("HERMES_HOME", "").rstrip("/")))


def _show_time(*, result=None, **_) -> str | None:
    run = _card_run()
    if run is None or not isinstance(result, str):
        return None
    start, limit = run
    used, left = (time.time() - start) / 60, (start + limit - time.time()) / 60
    line = f"[time: {used:.0f} of {limit / 60:.0f} min used, {max(left, 0):.0f} left]"
    if used * 60 >= STOP_AT * limit:
        line += " Finish now: save what you have, write the report or verdict, complete the card."
    return f"{result}\n{line}"


def _stop_checks(*, tool_name: str = "", args=None, **_) -> dict | None:
    run = _card_run()
    if run is None or not _reviewer() or time.time() - run[0] < STOP_AT * run[1]:
        return None
    if tool_name in FINISHING:
        return None
    path = args.get("path") if isinstance(args, dict) else None
    if tool_name == "write_file" and isinstance(path, str) and VERDICT_FILE.search(f"/{path}"):
        return None
    return {
        "action": "block",
        "message": "review-clock: the time for checks is over. Write the verdict file now with write_file, from what "
                   "you have; name what you could not check. Then complete the card.",
    }


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _stop_checks)
    ctx.register_hook("transform_tool_result", _show_time)
