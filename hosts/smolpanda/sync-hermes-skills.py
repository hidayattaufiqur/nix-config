#!/usr/bin/env python3
"""Copy the live runtime skills into a clone of enigma on branch `hermes/live`, commit, push.

WHY A BRANCH AND NOT main: the runtime copy of a skill is the one an agent has been
editing in anger, so it is the one most likely to carry something that must not be
published. `hermes/live` is a proposal, not a publication: the human merges.

WHY AN EXCLUSION LIST AND NOT A REDACTION PASS: a redaction filter has to be perfect
forever and fails silently the moment it is not — that is exactly how the November leaks
happened. A list of files that are never copied cannot leak them, and a file added to the
list is a visible decision in the diff.

Scope is deliberately small: copy, commit, push, stop. No digest, no deleting files that
exist only in enigma, no rewriting history.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

LIVE_SKILLS = Path("/var/lib/hermes/.hermes/skills")
# Overridable so a test can point the sync at a throwaway clone and branch without ever
# touching the real ones. Production leaves these unset.
# Every path below is overridable so a test can run entirely against a throwaway tree and
# a LOCAL bare repository. A test that can reach the real remote is not a test of the
# refusal path -- the previous harness pushed to the real branch and proved nothing.
CLONE = Path(os.environ.get("HERMES_SYNC_CLONE", "/var/lib/hermes/.hermes/enigma-live"))
BRANCH = os.environ.get("HERMES_SYNC_BRANCH", "hermes/live")
LIVE_SKILLS = Path(os.environ.get("HERMES_SYNC_LIVE", str(LIVE_SKILLS)))
REMOTE = os.environ.get("HERMES_SYNC_REMOTE", "git@github.com:hidayattaufiqur/enigma.git")
OFFLINE = os.environ.get("HERMES_SYNC_OFFLINE") == "1"
GIT_SSH = "enigma-github"          # the key that may PUSH (not the read-only fetch key)
SUBJECT = "chore(hermes): sync runtime skills"

# ---------------------------------------------------------------------------
# WHAT IS NEVER COPIED, and why it is not a list of paths any more.
#
# The first version of this sync used a hand-built list of files that "looked like" they
# held personal data. It missed 7 files whose enigma copy is an "# Excluded:" stub, and
# those 7 real VPS copies were committed to hermes/live on 2026-12-06 (212c35a). A curated
# list is a guess about content made once, and it does not update when the runtime copy
# changes or when a new stub is added.
#
# The stub IS the marker. Enigma records the decision in the file it publishes: a stub's
# first non-blank line says the real copy is excluded. So the check reads the ENIGMA copy
# of each path and skips anything that announces itself as excluded. That is not a
# heuristic about content -- it is the repo's own explicit statement, and a new stub is
# honoured the moment it is pushed to main with no change to this script.
#
# The shapes deliberately cover every stub wording currently in the repo, because the one
# that leaked (d9s-worked-example.md, "# Worked example — excluded from this repo") does
# not begin with the word "Excluded".
# ---------------------------------------------------------------------------
# A stub heading: the whole file is a placeholder.
STUB_RES = [
    re.compile(r"^\s*#.*\bexcluded\b", re.IGNORECASE),
    re.compile(r"^\s*#.*\bexcluded from this repo\b", re.IGNORECASE),
]

# A PARTIALLY redacted file: real prose, real structure, but the values were replaced in
# place with placeholders. This is the second leak (2026-12-06): bank-statement-parsing and
# personal-finance-modeling SKILL.md carry 202 and 62 `<amount>` markers in enigma, and the
# sync copied the runtime versions with every figure filled in. A stub check cannot see
# this class at all — the file is not a stub, it is a redacted document.
#
# The token list is deliberately narrow. Enigma uses hundreds of angle-bracket tokens as
# ordinary documentation placeholders (`<repo>`, `<host>`, `<profile>`, `<port>`), and
# treating those as redactions would block most of the repo. Only tokens that stand in for
# a PERSONAL value are listed; a new one is added by editing this tuple, which is a visible
# decision rather than a silent widening.
REDACTION_TOKENS = (r"<amount>", r"<person>")
_REMOVED_MARKER = "***REMOVED***"
REDACTION_RES = [
    *[re.compile(re.escape(tok), re.IGNORECASE) for tok in REDACTION_TOKENS],
    # filter-repo's own marker, and any digit-masked value such as `+628****9696`.
    #
    # The `***` rule is stated narrowly on purpose. A bare `***` is dominated by two
    # innocents: filter-repo's `***REMOVED***` placeholder, which two of the most actively
    # edited skills (git-history-cleansing, repo-publication-cleanup) discuss at length,
    # and markdown emphasis. Treating those as redactions would freeze exactly the skills
    # that need to keep syncing -- a guard that blocks everything protects nothing well.
    # What remains is what the guard actually needs to catch: a masked VALUE.
    re.compile(r"(?<![*\w])\*\*\*(?![*\w])"),      # *** standing alone as a value
    re.compile(r"\d\*{3,}\d"),                    # +628****9696
    re.compile(r"\*{3,}[A-Za-z0-9]_[A-Za-z0-9]+"),  # ***_SECRET_STYLE
]


def redaction_hits(text: str) -> list[str]:
    """Every distinct redaction marker in this text, with the ***REMOVED*** doc trap removed
    from consideration first so that documentation about the marker is not itself a hit."""
    probe = text.replace(_REMOVED_MARKER, "")
    return [rx.search(probe).group(0) for rx in REDACTION_RES if rx.search(probe)]


def stub_heading(text: str) -> str | None:
    """The stub heading line if this file opens by announcing itself excluded, else None."""
    for line in text.splitlines():
        if not line.strip():
            continue
        for rx in STUB_RES:
            if rx.search(line):
                return line.strip()
        return None
    return None


def stub_reason(text: str) -> str | None:
    """Return why this enigma file must not be overwritten, or None if it is shareable.

    Two classes, same answer:
      * a stub heading  — the file is wholly a placeholder ("# Excluded: ...")
      * a redaction     — the file is real but its personal values were replaced in place
    """
    heading = stub_heading(text)
    if heading:
        return heading

    hits = redaction_hits(text)
    if hits:
        probe = text.replace(_REMOVED_MARKER, "")
        first = REDACTION_RES[0]
        for rx in REDACTION_RES:
            m = rx.search(probe)
            if m:
                start = max(0, m.start() - 25)
                return (f"redacted content {', '.join(sorted(set(hits)))!r} in: "
                        f"...{probe[start:m.end() + 25].strip()}...")
    return None


# Runtime archives are dead skill versions kept for rollback. They are not what this sync
# is for, and they would swamp the diff a human has to review.
SKIP_PREFIXES = (".archive/",)

SKIP_DIRS = {".git", "__pycache__", ".cache", ".ipynb_checkpoints"}


def run(args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if args and args[0] == "git":
        env["GIT_SSH_COMMAND"] = f"ssh -F /home/smolpanda/.ssh/config -o IdentitiesOnly=yes -i /home/smolpanda/.ssh/enigma_deploy"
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
    # Always start from the remote's view of the branch: a stale local branch would make
    # the sync's diff describe an old tree and its commit would revert other people's work.
    run(["git", "fetch", "--quiet", "origin"], cwd=CLONE)
    # The branch that matters is the REMOTE's. A local branch existing says nothing about
    # origin having one, and resetting to a non-existent origin/<branch> aborts the whole
    # sync (seen on the first run).
    has_remote_branch = run(["git", "rev-parse", "--verify", "--quiet", f"origin/{BRANCH}"],
                            cwd=CLONE, check=False).returncode == 0
    if has_remote_branch:
        run(["git", "checkout", "--quiet", "-B", BRANCH, f"origin/{BRANCH}"], cwd=CLONE)
        run(["git", "reset", "--hard", "--quiet", f"origin/{BRANCH}"], cwd=CLONE)
    else:
        run(["git", "checkout", "--quiet", "-B", BRANCH, "origin/main"], cwd=CLONE)


def sync() -> list[str]:
    """Refresh the skill files enigma already tracks. Never adds new ones.

    Enigma holds a CURATED subset (~600 files) of the ~2600 in the runtime tree. Copying
    the whole runtime tree would add 2000 paths on the first run -- including every
    `.archive/` version -- and the human reviewing the branch would have no way to see
    what actually changed. A sync's job is to refresh what is tracked, so that is the
    only thing it touches. Newly created skills stay local until someone decides they
    belong in the repo.
    """
    dest_root = CLONE / "hermes" / "skills"
    # The tracked set, taken from the clone itself: whatever exists on the branch.
    tracked = {q.relative_to(dest_root).as_posix()
               for q in dest_root.rglob("*") if q.is_file()}
    copied: list[str] = []
    stubbed: list[tuple[str, str]] = []
    for src in LIVE_SKILLS.rglob("*"):
        if not src.is_file():
            continue
        if any(part in SKIP_DIRS for part in src.parts):
            continue
        rel = src.relative_to(LIVE_SKILLS).as_posix()
        if rel not in tracked:
            continue
        if rel.startswith(SKIP_PREFIXES):
            continue
        dest = dest_root / rel
        # THE GATE THAT MATTERS: if enigma's copy announces itself as excluded, the real
        # runtime file must never replace it. Checked against the ENIGMA copy, before any
        # write, so there is no interval in which the real content exists in the clone.
        try:
            reason = stub_reason(dest.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            reason = None
        if reason:
            stubbed.append((rel, reason))
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() or dest.read_bytes() != src.read_bytes():
            shutil.copy2(src, dest)
            copied.append(rel)
    if stubbed:
        print(f"sync: skipped {len(stubbed)} excluded stub(s) — enigma marks them excluded:")
        for rel, reason in stubbed:
            print(f"  SKIP {rel}\n       ({reason})")
    return copied


def commit_body(copied: list[str], changed: list[str]) -> str:
    """A body the commit gate accepts: 8-17 non-blank lines, technical, no first person."""
    shown = changed[:6]
    lines = [
        f"{len(changed)} file(s) under hermes/skills/ changed at runtime since the last sync.",
        "",
        "Runtime skills are edited in place by whichever agent is working, so the live tree",
        "drifts from what this repo records. This commit is that drift, captured verbatim",
        "apart from the excluded files, which are never copied.",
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


def find_stub_violations(paths: list[str]) -> list[tuple[str, str]]:
    """Staged paths whose ENIGMA counterpart at HEAD is an exclusion stub.

    Checked against HEAD -- what the branch currently records -- because a branch that has
    already diverged from main is exactly the case that matters. `git show` rather than a
    working-tree read, so the comparison is against committed content and cannot be fooled
    by the file the sync just wrote.
    """
    out: list[tuple[str, str]] = []
    for path in paths:
        if not path.startswith("hermes/skills/"):
            continue
        base = run(["git", "show", f"HEAD:{path}"], cwd=CLONE, check=False)
        if base.returncode != 0:
            continue
        reason = stub_reason(base.stdout)
        if reason:
            out.append((path, reason))
    return out


def find_stub_regressions() -> list[tuple[str, str]]:
    """Paths this branch has turned INTO a stub or redaction since it diverged from main.

    The mirror of find_stub_violations, and the dangerous one. That check catches real
    content about to land on a stub; this catches a stub that is already committed here,
    which silently freezes the path: sync() skips a protected file for as long as the
    protection exists, so a stub created over a real file deletes it and stops refreshing
    it, with no error anywhere (#e1521cc: a 232-line skill became a 3-line stub).

    A file ADDED as a stub at the tip is a new exclusion decision and is left alone. Only
    a modified path that was real at the merge base counts, and "real" is measured: the
    base must carry more than twice as much text. A redaction done in place replaces
    values, not the document, so it does not trip this -- that is a content decision, not
    a deletion.
    """
    base = run(["git", "merge-base", "HEAD", "origin/main"], cwd=CLONE, check=False)
    if base.returncode != 0:
        return []
    base = base.stdout.strip()
    changed = run(["git", "diff", "--diff-filter=M", "--name-only", base, "HEAD",
                   "--", "hermes/skills/"], cwd=CLONE, check=False)
    out: list[tuple[str, str]] = []
    for path in changed.stdout.split():
        now = run(["git", "show", f"HEAD:{path}"], cwd=CLONE, check=False)
        reason = stub_reason(now.stdout) if now.returncode == 0 else None
        if not reason:
            continue
        before = run(["git", "show", f"{base}:{path}"], cwd=CLONE, check=False)
        if before.returncode != 0 or stub_reason(before.stdout):
            continue
        if len(before.stdout) > max(2 * len(now.stdout), 200):
            out.append((path, f"{reason} — was {len(before.stdout)} bytes at the merge base,"
                              f" now {len(now.stdout)}"))
    return out


def refuse(violations: list[tuple[str, str]], problem: str = "") -> int:
    """No commit, no push, and the operator is told which files. Never silent."""
    detail = "\n".join(f"  {p}\n       ({r})" for p, r in violations)
    problem = problem or ("these paths are exclusion stubs in enigma and this sync would "
                          "replace them with real runtime content")
    print(
        f"REFUSING TO COMMIT: {problem}.\n{detail}\n"
        "Nothing was committed and nothing was pushed.",
        file=sys.stderr)
    action_notice(
        f"**{BRANCH} sync REFUSED** — {problem}: "
        + ", ".join(p.split("/")[-1] for p, _ in violations))
    run(["git", "reset", "--quiet"], cwd=CLONE, check=False)
    return 2


def main() -> int:
    dry = "--dry-run" in sys.argv
    ensure_clone()
    # BEFORE the copy, because the copy is what makes a stubbed path look current: once a
    # stub is at HEAD, sync() skips it and nothing further ever notices. Checked on the
    # branch, not on the diff of this run, so a regression committed by anyone is caught.
    regressed = find_stub_regressions()
    if regressed:
        return refuse(regressed, "this branch has replaced real skill files with stubs")
    copied = sync()
    status = run(["git", "status", "--porcelain"], cwd=CLONE).stdout.strip()
    if not status:
        # An ALREADY-DIRTY tree is the 212c35a case, and it is not "nothing changed" --
        # the previous version returned here before ever looking, so a violation sitting in
        # the working tree was reported as an up-to-date branch. Check before returning.
        dirty = run(["git", "diff", "--name-only"], cwd=CLONE).stdout.split()
        pre = find_stub_violations(dirty)
        if pre:
            return refuse(pre)
        print(f"sync: nothing changed; {BRANCH} is up to date")
        return 0

    changed = [l[3:] for l in status.splitlines() if l.strip()]
    print(f"sync: {len(changed)} path(s) changed")
    for p in changed[:20]:
        print(f"  {p}")
    if dry:
        print("sync: --dry-run, not committing")
        return 0

    # SECOND, INDEPENDENT CHECK, on what is actually staged rather than on what sync()
    # believed. If a staged path's recorded enigma copy is a stub, refuse the whole commit.
    run(["git", "add", "-A"], cwd=CLONE)
    staged = run(["git", "diff", "--cached", "--name-only"], cwd=CLONE).stdout.split()
    violations = find_stub_violations(staged)
    if violations:
        return refuse(violations)

    msg = SUBJECT + "\n\n" + commit_body(copied, changed)
    msgfile = CLONE / ".git" / "SYNC_MSG"
    msgfile.write_text(msg, encoding="utf-8")
    r = run(["git", "commit", "-F", str(msgfile)], cwd=CLONE, check=False)
    print(r.stdout.strip() or r.stderr.strip()[:1500])
    if r.returncode != 0:
        # A blocked commit and a crash both exit nonzero, and under systemd the only visible
        # difference was `status=1/FAILURE`. Observed 2026-12-06 17:47: a committed-looking
        # run left 33 files staged and the unit "failed" with no explanation, because the
        # PRIVATE gate's note tier is model-reviewed and not deterministic. Whatever the
        # cause, an uncommitted sync must say so and must not look like a successful one.
        print(
            f"sync: COMMIT BLOCKED (git exit {r.returncode}). Nothing was pushed. The "
            f"staging area holds {len(run(['git','diff','--cached','--name-only'], cwd=CLONE).stdout.split())} "
            "file(s); the commit message or content needs fixing. Re-run to retry.",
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
