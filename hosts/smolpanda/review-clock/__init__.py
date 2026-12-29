"""review-clock plugin: a model cannot feel time pass, so its card's clock is put in front of it.
A change that keeps failing review goes to eris, who asks if the approach is wrong."""

import json
import logging
import os
import re
import sqlite3
import time

logger = logging.getLogger(__name__)

BOARD = "/var/lib/hermes/.hermes/kanban.db"
STOP_AT = 0.75
FINISHING = {"kanban_complete", "kanban_block", "kanban_comment", "kanban_show", "kanban_heartbeat"}
FAILS_BEFORE_ERIS = 2
FAILED = re.compile(r"(\A|\bverdict\b)\W*(FAIL|BLOCK)", re.IGNORECASE)
VERDICT_FILE = re.compile(r"(-janus(-\d+)?|/verdict)\.md\Z")

_run: tuple[float, float] | None = None
_looked = False


def _board() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{os.environ.get('HERMES_KANBAN_DB') or BOARD}?mode=ro", uri=True, timeout=2)


def _card_run() -> tuple[float, float] | None:
    global _run, _looked
    if _looked:
        return _run
    _looked = True
    run_id = os.environ.get("HERMES_KANBAN_RUN_ID", "").strip()
    if not run_id:
        return None
    try:
        board = _board()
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
    if tool_name == "kanban_create" and isinstance(args, dict) and args.get("assignee") == "eris":
        return None
    path = args.get("path") if isinstance(args, dict) else None
    if tool_name == "write_file" and isinstance(path, str) and VERDICT_FILE.search(f"/{path}"):
        return None
    return {
        "action": "block",
        "message": "review-clock: the time for checks is over. Write the verdict file now with write_file, from what "
                   "you have; name what you could not check. Then complete the card.",
    }


def _failed(args: dict, metadata: dict) -> bool:
    verdict = metadata.get("verdict")
    if isinstance(verdict, str) and verdict.strip():
        return FAILED.match(verdict) is not None
    return any(isinstance(args.get(k), str) and FAILED.search(args[k][:300]) for k in ("summary", "result"))


def _from_this_review(entry, metadata: dict) -> bool:
    if not isinstance(entry, str):
        return False
    if entry.strip() == metadata.get("commit"):
        return True
    run = _card_run()
    try:
        return run is not None and os.path.getmtime(entry.strip()) >= run[0]
    except (OSError, ValueError):
        return False


def _is_eris_card(card) -> bool:
    try:
        board = _board()
        try:
            return board.execute(
                "select 1 from tasks where id = ? and assignee = 'eris'", (str(card),)
            ).fetchone() is not None
        finally:
            board.close()
    except sqlite3.Error as exc:
        logger.warning("review-clock: eris card %s not checked: %s", card, exc)
        return True


def _ask_eris(*, tool_name: str = "", args=None, **_) -> dict | None:
    if tool_name != "kanban_complete" or not isinstance(args, dict) or not _reviewer():
        return None
    if not os.environ.get("HERMES_KANBAN_RUN_ID", "").strip():
        return None
    metadata = args.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            metadata = None
    metadata = metadata if isinstance(metadata, dict) else {}
    if not _failed(args, metadata):
        return None
    earlier = metadata.get("earlier_fails")
    if not isinstance(earlier, list):
        return {
            "action": "block",
            "message": "review-clock: a FAIL needs metadata.earlier_fails: a list of every earlier FAIL of this change "
                       "since its last eris card, as verdict file or commit, or [] if there is none. A FAIL counts even "
                       "if its finding is fixed by now and yours is a different one. Add it and complete the card again.",
        }
    fails = sum(not _from_this_review(e, metadata) for e in earlier) + 1
    if fails < FAILS_BEFORE_ERIS or _is_eris_card(metadata.get("eris_card")):
        return None
    return {
        "action": "block",
        "message": f"review-clock: this change has failed {fails} times, so eris looks at the approach before the next "
                   "fix. Create a card with kanban_create: assignee eris, title 'Rethink: <the change>', "
                   "max_runtime_seconds 600, the paths of all verdicts so far in the body. Then complete this card "
                   "with its id in metadata.eris_card. If the card cannot be created, use kanban_block and say why.",
    }


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _stop_checks)
    ctx.register_hook("pre_tool_call", _ask_eris)
    ctx.register_hook("transform_tool_result", _show_time)
