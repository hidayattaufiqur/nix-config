#!/usr/bin/env python3
"""Mirror the live runtime skills into a clone of enigma on branch `hermes/live`, push.

DECISION (operator, 2026-12-06, enigma d94f4a2): enigma is PRIVATE and is allowed to hold
personal data. The runtime skills are mirrored AS THEY ARE. A stub on `main` is replaced by
the real file on `hermes/live`, deliberately, because the branch is the state of the live
harness and the human merges it.

That is why this script has no content inspection at all. Earlier revisions carried a
curated exclusion list, then a stub/redaction detector, then a "stub created over real
content" regression check. Every one of them was a filter that had to be right forever, and
they got in the way of the actual job: recording what the harness is running. The repo's
privacy comes from being private, not from guessing which bytes are personal.

What is still enforced, because these are not content judgements:
  * it never writes to `main`; it only ever pushes `hermes/live`
  * it only refreshes files enigma already tracks, so a diff stays reviewable
  * `.archive/` is skipped; those are dead skill versions, not live state
  * a refused commit says so and notifies, rather than failing silently

Scope is deliberately small: copy, commit, push, stop. No digest, no deleting files that
exist only in enigma, no rewriting history.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

LIVE_SKILLS = Path("/var/lib/hermes/.hermes/skills")

# Every path below is overridable so a test can run entirely against a throwaway tree and a
# LOCAL bare repository. A test that can reach the real remote is not a test of anything.
CLONE = Path(os.environ.get("HERMES_SYNC_CLONE", "/var/lib/hermes/.hermes/enigma-live"))
BRANCH = os.environ.get("HERMES_SYNC_BRANCH", "hermes/live")
LIVE_SKILLS = Path(os.environ.get("HERMES_SYNC_LIVE", str(LIVE_SKILLS)))
REMOTE = os.environ.get("HERMES_SYNC_REMOTE", "git@github.com:hidayattaufiqur/enigma.git")
OFFLINE = os.environ.get("HERMES_SYNC_OFFLINE") == "1"
SUBJECT = "chore(hermes): sync runtime skills"

# Dead skill versions kept for rollback. Not live state, and they would swamp the diff.
SKIP_PREFIXES = (".archive/",)

SKIP_DIRS = {".git", "__pycache__", ".cache", ".ipynb_checkpoints"}


def run(args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if args and args[0] == "git":
        env["GIT_SSH_COMMAND"] = (
            "ssh -F /home/smolpanda/.ssh/config -o IdentitiesOnly=yes "
            "-i /home/smolpanda/.ssh/enigma_deploy")
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(args)} failed ({r.returncode}):\n{r.stderr.strip()[:2000]}")
    return r


def action_notice(msg: str) -> None:
    """Post to the operator with an explicit mention. Info-only: never raises."""
    if OFFLINE:
        print(f"notice(offline, not sent): {msg}")
        return
    env = dict(os.environ)
    env["HERMES_HOME"] = "/var/lib/hermes/.hermes"
    hermes = "/run/current-system/sw/bin/hermes"
    try:
        r = subprocess.run(
            [hermes, "send", "--to", "discord:1534949397044138045", "--quiet",
             f"<@384880233288957952> {msg}"],
            capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0:
            print(f"notice: hermes send failed rc={r.returncode}: {r.stderr.strip()[:300]}",
                  file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"notice: could not send: {e}", file=sys.stderr)


def ensure_clone() -> None:
    if not (CLONE / ".git").exists():
        CLONE.parent.mkdir(parents=True, exist_ok=True)
        if CLONE.exists():
            shutil.rmtree(CLONE)
        run(["git", "clone", "--quiet", REMOTE, str(CLONE)])
    run(["git", "fetch", "--quiet", "origin"], cwd=CLONE)
    # The branch that matters is the REMOTE's. A local branch existing says nothing about
    # origin having one, and resetting to a non-existent origin/<branch> aborts the sync.
    has_remote_branch = run(["git", "rev-parse", "--verify", "--quiet", f"origin/{BRANCH}"],
                            cwd=CLONE, check=False).returncode == 0
    if has_remote_branch:
        run(["git", "checkout", "--quiet", "-B", BRANCH, f"origin/{BRANCH}"], cwd=CLONE)
        run(["git", "reset", "--hard", "--quiet", f"origin/{BRANCH}"], cwd=CLONE)
    else:
        run(["git", "checkout", "--quiet", "-B", BRANCH, "origin/main"], cwd=CLONE)


def sync() -> list[str]:
    """Copy every tracked runtime skill file into the clone, verbatim.

    Enigma holds a curated subset (~600 files) of the ~2600 in the runtime tree, so the
    sync refreshes what is tracked rather than adding new paths: a diff with 2000 additions
    is not reviewable, and a newly created skill stays local until someone decides it
    belongs in the repo.
    """
    dest_root = CLONE / "hermes" / "skills"
    tracked = {q.relative_to(dest_root).as_posix()
               for q in dest_root.rglob("*") if q.is_file()}
    copied: list[str] = []
    for src in LIVE_SKILLS.rglob("*"):
        if not src.is_file():
            continue
        if any(part in SKIP_DIRS for part in src.parts):
            continue
        rel = src.relative_to(LIVE_SKILLS).as_posix()
        if rel not in tracked or rel.startswith(SKIP_PREFIXES):
            continue
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() or dest.read_bytes() != src.read_bytes():
            shutil.copy2(src, dest)
            copied.append(rel)
    return copied


def commit_body(changed: list[str]) -> str:
    """A body the commit gate accepts: 8-17 non-blank lines, technical, no first person."""
    shown = changed[:6]
    lines = [
        f"{len(changed)} file(s) under hermes/skills/ changed at runtime since the last sync.",
        "",
        "Runtime skills are edited in place by whichever agent is working, so the live tree",
        "drifts from what this repo records. This commit is that drift, captured verbatim.",
        "",
        f"Checked out from {BRANCH}, so nobody's main is touched: this is a proposal to",
        "review and merge, not a publication.",
        "",
        "Changed:",
    ]
    lines += [f"  {p}" for p in shown]
    if len(changed) > len(shown):
        lines.append(f"  ... and {len(changed) - len(shown)} more")
    return "\n".join(lines) + "\n"


def main() -> int:
    dry = "--dry-run" in sys.argv
    ensure_clone()
    copied = sync()
    status = run(["git", "status", "--porcelain"], cwd=CLONE).stdout.strip()
    if not status:
        print(f"sync: nothing changed; {BRANCH} is up to date")
        return 0

    changed = [l[3:] for l in status.splitlines() if l.strip()]
    print(f"sync: {len(changed)} path(s) changed")
    for p in changed[:20]:
        print(f"  {p}")
    if dry:
        print("sync: --dry-run, not committing")
        return 0

    run(["git", "add", "-A"], cwd=CLONE)
    msg = SUBJECT + "\n\n" + commit_body(changed)
    msgfile = CLONE / ".git" / "SYNC_MSG"
    msgfile.write_text(msg, encoding="utf-8")
    r = run(["git", "commit", "-F", str(msgfile)], cwd=CLONE, check=False)
    print(r.stdout.strip() or r.stderr.strip()[:1500])
    if r.returncode != 0:
        # A blocked commit and a crash both exit nonzero, and under systemd the only visible
        # difference was `status=1/FAILURE`. An uncommitted sync must say so rather than
        # look like a successful one.
        staged = len(run(["git", "diff", "--cached", "--name-only"], cwd=CLONE).stdout.split())
        print(
            f"sync: COMMIT BLOCKED (git exit {r.returncode}). Nothing was pushed. "
            f"{staged} file(s) remain staged; the commit message or content needs fixing. "
            "Re-run to retry: the sync is idempotent.",
            file=sys.stderr)
        action_notice(
            f"**{BRANCH} sync blocked at commit** — nothing pushed. The commit was refused "
            f"(git exit {r.returncode}); see journalctl --user -u hermes-live-sync. "
            "Retrying is safe: the sync is idempotent.")
        return r.returncode

    sha = run(["git", "rev-parse", "HEAD"], cwd=CLONE).stdout.strip()
    push = run(["git", "push", "--quiet", "origin", f"{BRANCH}:{BRANCH}"], cwd=CLONE, check=False)
    if push.returncode != 0:
        print(f"sync: COMMIT {sha} created but push failed:\n{push.stderr.strip()[:1500]}")
        return 1
    print(f"sync: pushed {sha} to {BRANCH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
