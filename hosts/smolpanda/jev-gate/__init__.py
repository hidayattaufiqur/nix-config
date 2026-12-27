"""jev-gate plugin — fixed rules decide whether a command is safe before it runs.

The approval card is off (approvals.mode: off per user decision 2026-10-22:
cards arrive on Discord without a ping and fail closed at the timeout), so this
hook is the gate for `terminal` and `execute_code`. The name is historical. The
decision is a pure function of the text: no network, no model, no cache.

Three rules block, and nothing else does:

  1. delete  — a recursive delete of a protected path, or of a state.db /
                kanban.db. A recursive delete through `$VAR/` or `$VAR/*` is
                blocked unless written `${VAR:?}`, because an empty variable
                turns it into `/*`.
  2. secret  — printing, sending away or overwriting a secret file.
  3. force push — `git push` with a force flag or a +ref, and skipping the
                commit gate on `git commit` or `git push`.

The rules stop accidents, not an attacker: a path hidden on purpose gets past
them. Hermes' own floor (tools/approval.py hardline list, approvals.deny) still
applies to `terminal` and is not copied there. It does not look inside an
`execute_code` script, so those shapes are checked here on the shell text such
a script runs.

The text counts where it is a command: a quoted argument, a comment or a
heredoc body written to a file does not count. A heredoc fed to sh, bash or
python does, and so does the payload of `bash -c`, `eval` or `python -c`.

A failure inside this plugin is logged; it blocks only when the text mentions
a delete, a push, a skipped gate or a secret path.
"""

from __future__ import annotations

import ast
import fnmatch
import itertools
import logging
import os
import posixpath
import re
import shlex
import warnings

logger = logging.getLogger(__name__)

HOME = "/home/smolpanda"
PROTECTED_FILE = "/var/lib/hermes/.hermes/context/protected-paths.txt"
MAX_DEPTH = 6

BUILTIN_PROTECTED = (
    "/var/lib/hermes",
    "/var/lib/hermes/.hermes",
    "/var/lib/hermes/.hermes/profiles",
    "/var/lib/hermes/.hermes/skills",
    "/var/lib/hermes/.hermes/kanban",
    "/var/lib/hermes/.hermes/context",
    "/var/lib/hermes/.hermes/backups",
    "/var/lib/9router",
    "/home/smolpanda",
    "/home/smolpanda/Fun/Projects",
)

_WRAPPERS = {"sudo", "doas", "env", "exec", "nohup", "setsid", "time", "command", "nice", "ionice",
             "stdbuf", "xargs", "timeout", "systemd-run", "flock", "builtin"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_READERS = {"cat", "head", "tail", "less", "more", "bat", "sed", "awk", "gawk", "strings", "xxd", "od",
            "base64", "nl", "tac", "rev", "sort", "uniq", "tr", "fold", "column", "jq", "yq", "cut", "paste", "diff"}
_FLAT_READERS = _READERS - {"diff"}
_GREPS = {"grep", "egrep", "fgrep", "rg", "zgrep"}
_SCRIPT_FIRST = _GREPS | {"sed", "awk", "gawk", "jq", "yq"}
_SENDERS = {"curl", "scp", "rsync", "nc", "ncat", "netcat", "sftp", "wget", "ssh"}
_KNOWN = _SHELLS | _READERS | _GREPS | _SENDERS | {"rm", "find", "git", "tee", "echo", "printf", "eval"}

_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.S)
_KEYWORD_RE = re.compile(r"^(?:if|then|elif|else|do|while|until|!)(?=\s|$)\s*")
_CASE_LABEL_RE = re.compile(r"^(?:case\s.+?\sin\s+)?[\w*?|.\"'-]+\)\s*", re.S)
_FUNCTION_RE = re.compile(r"^(?:function\s+)?[\w-]+\s*\(\)\s*(?=\{)")
_HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][\w.-]*)\1")
_SECRET_NAME_RE = re.compile(r"\$\{?\w*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)\w*\}?(?![\w:%#/])")
_ENV_FILE_RE = re.compile(r"^.*\.env(?:[.~_-](?!example|sample|template|dist|d\.ts).*)?$")
_LIVE_DB_FILES = [f"{db}{tail}" for db in ("state.db", "kanban.db") for tail in ("", "-wal", "-shm")]
_ONE_LINERS = {
    "node": re.compile(r"\s-(?:p|-print)\b|\s-(?:e|-eval)\b.*(?:console\.|stdout)", re.S),
    "perl": re.compile(r"\s-\w*(?:p\w*|n\w*e\b.*print|e\b.*print)", re.S),
    "ruby": re.compile(r"\s-\w*(?:p\w*|n\w*e\b.*(?:put|print)|e\b.*(?:put|print|\bp\b))", re.S),
}
_JS_ENV_RE = re.compile(r"\b(?:process|import\.meta|Deno)\.env\b[\w.]*")
_SUB = "$__SUB"

DELETE, SECRET, PRINT, PUSH = "delete", "secret", "print", "force push"
Finding = tuple[str, str]


class _Ctx:
    """What the text has set so far: folder, variables, values read from secrets."""

    def __init__(self, cwd="", env=None, tainted=(), sourced=False, depth=0):
        self.cwd: str = cwd
        self.env: dict[str, list[str]] = dict(env or {})
        self.tainted: set[str] = set(tainted)
        self.sourced: bool = sourced
        self.depth: int = depth

    def child(self) -> "_Ctx":
        return _Ctx(self.cwd, self.env, self.tainted, self.sourced, self.depth + 1)


# ── text → pipelines → words ─────────────────────────────────────────────
def _skip_quote(s: str, i: int) -> int:
    """Index after the quoted string that starts at s[i]; len(s)+1 if open."""
    q = s[i]
    escapes = q == '"' or (i > 0 and s[i - 1] == "$")
    j = i + 1
    while j < len(s):
        if s[j] == "\\" and escapes:
            j += 2
            continue
        if q == '"' and s.startswith("$(", j):
            j = _skip_group(s, j + 1)
            continue
        if s[j] == q:
            return j + 1
        j += 1
    return len(s) + 1


def _skip_group(s: str, i: int) -> int:
    """Index after the bracket that closes s[i]; len(s)+1 if open."""
    close = {"(": ")", "{": "}"}[s[i]]
    depth, j = 0, i
    while j < len(s):
        ch = s[j]
        if ch == "\\":
            j += 2
            continue
        if ch in "'\"":
            j = _skip_quote(s, j)
            continue
        if ch == s[i]:
            depth += 1
        elif ch == close:
            depth -= 1
            if not depth:
                return j + 1
        j += 1
    return len(s) + 1


def _pipelines(cmd: str) -> list[list[str]]:
    """Statements outside quotes and groups, grouped by the pipe between them."""
    out: list[list[str]] = [[]]
    start = i = 0
    n = len(cmd)

    def close(end: int, piped: bool) -> None:
        stmt = cmd[start:end].strip()
        if stmt:
            out[-1].append(stmt)
        if not piped and out[-1]:
            out.append([])

    while i < n:
        ch = cmd[i]
        word_start = i == start or cmd[i - 1] in " \t\n;|&("
        if ch == "\\":
            i += 2
        elif ch in "'\"":
            i = _skip_quote(cmd, i)
        elif ch == "(" or (ch == "{" and (word_start or cmd[i - 1] == "$" or cmd[i - 1] == ")")):
            i = _skip_group(cmd, i)
        elif ch == "#" and word_start:
            close(i, piped=True)
            i = cmd.find("\n", i)
            i = n if i < 0 else i
            start = i
        elif ch == "&" and (cmd[i - 1 : i] in ("<", ">") or cmd[i + 1 : i + 2] == ">"):
            i += 1
        elif ch in ";\n|&":
            piped = ch == "|" and cmd[i + 1 : i + 2] != "|"
            close(i, piped)
            i += 2 if cmd[i : i + 2] in ("&&", "||", "|&", ";;") else 1
            start = i
        else:
            i += 1
    if i > n:
        # a quote or bracket this reader could not close: judge line by line
        rest = [p.strip() for p in re.split(r"\n|;|&&|\|\|?", cmd[start:]) if p.strip()]
        return [p for p in out if p] + [[p] for p in rest]
    close(n, piped=False)
    return [p for p in out if p]


def _lift_substitutions(stmt: str) -> tuple[str, list[str]]:
    """Replace $(...), `...` and <(...) with a marker and return their text."""
    out: list[str] = []
    inner: list[str] = []
    i, n = 0, len(stmt)
    in_double = False
    while i < n:
        ch = stmt[i]
        if ch == "\\":
            out.append(stmt[i : i + 2])
            i += 2
        elif ch == '"':
            in_double = not in_double
            out.append(ch)
            i += 1
        elif ch == "'" and not in_double:
            j = _skip_quote(stmt, i)
            out.append(stmt[i:j])
            i = j
        elif stmt[i : i + 2] in ("$(", "<(", ">("):
            j = _skip_group(stmt, i + 1)
            inner.append(stmt[i + 2 : j - 1])
            out.append(_SUB)
            i = j
        elif ch == "`":
            j = stmt.find("`", i + 1)
            j = n if j < 0 else j
            inner.append(stmt[i + 1 : j])
            out.append(_SUB)
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out), inner


def _words(stmt: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Words without quotes, and the redirects as (operator, target)."""
    lex = shlex.shlex(stmt, posix=True, punctuation_chars="<>&")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        raw = list(lex)
    except ValueError:
        raw = stmt.split()
    words: list[str] = []
    redirects: list[tuple[str, str]] = []
    i = 0
    while i < len(raw):
        t = raw[i]
        if t and not t.strip("<>&") and ("<" in t or ">" in t) and i + 1 < len(raw):
            fd = words.pop() if words and re.fullmatch(r"\d", words[-1]) and f"{words[-1]}{t}" in stmt else ""
            redirects.append((fd + t, raw[i + 1]))
            i += 2
            continue
        words.append(t)
        i += 1
    return words, redirects


def _unwrap(words: list[str]) -> tuple[str, list[str], list[str]]:
    """(command, arguments, wrappers) without VAR=val and wrappers."""
    i = 0
    while i < len(words) and _ASSIGN_RE.match(words[i]):
        i += 1
    wrappers: list[str] = []
    while i < len(words) and posixpath.basename(words[i]) in _WRAPPERS:
        wrappers.append(posixpath.basename(words[i]))
        rest = range(i + 1, len(words))
        # options of a wrapper may take a value, so look for a command we know first
        i = next((k for k in rest if posixpath.basename(words[k]) in _KNOWN | _WRAPPERS or _is_python(words[k])),
                 next((k for k in rest if not words[k].startswith("-") and not _ASSIGN_RE.match(words[k])), len(words)))
    if i >= len(words):
        return "", [], wrappers
    return posixpath.basename(words[i]), words[i + 1 :], wrappers


def _is_python(word: str) -> bool:
    return bool(re.fullmatch(r"python[\d.]*", posixpath.basename(word)))


def _lift_heredocs(cmd: str) -> tuple[str, list[tuple[str, str]]]:
    """Text without heredoc bodies, and each body with the line that reads it."""
    lines = cmd.split("\n")
    kept: list[str] = []
    bodies: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        for m in _HEREDOC_RE.finditer(line):
            end = next((j for j in range(i, len(lines)) if lines[j].strip() == m.group(2)), None)
            if end is None:
                continue
            bodies.append((line[: m.start()] + "\0" + line[m.end() :], "\n".join(lines[i:end])))
            i = end + 1
        kept.append(line)
    return "\n".join(kept), bodies


# ── protected and secret paths ───────────────────────────────────────────
_extra_cache: tuple[str, list[str]] | None = None


def _extra_protected() -> list[str]:
    """Extra protected paths from a runtime file (never committed: the repo is
    public). A missing file is logged and the built-in list stands alone."""
    global _extra_cache
    try:
        st = os.stat(PROTECTED_FILE)
        stamp = f"{st.st_mtime_ns}:{st.st_size}"
        if _extra_cache is None or _extra_cache[0] != stamp:
            with open(PROTECTED_FILE, encoding="utf-8") as fh:
                paths = [_norm_path(l) for l in fh if l.strip() and not l.strip().startswith("#")]
            _extra_cache = (stamp, paths)
    except OSError as exc:
        if _extra_cache is None or _extra_cache[0] != "missing":
            logger.warning("jev-gate: %s; using the built-in protected list only", exc)
            _extra_cache = ("missing", [])
    return _extra_cache[1]


def _norm_path(raw: str, cwd: str = "") -> str:
    p = raw.strip().strip("\"'")
    p = re.sub(r"\$\{HOME\}|\$HOME\b", HOME, p)
    if p == "~" or p.startswith("~/"):
        p = HOME + p[1:]
    if not p.startswith("/") and cwd:
        p = posixpath.join(cwd, p)
    if not p.startswith("/"):
        return p
    return "/" + posixpath.normpath(p).lstrip("/")


def _protected(p: str) -> bool:
    p = re.sub(r"(?:/\.?\*+)+$", "", p)
    p = re.sub(r"/\.git(?:/(?:objects|refs|logs)(?:/.*)?)?$", "", p)
    parts = p.split("/")
    listed = (*BUILTIN_PROTECTED, *_extra_protected())
    return (
        any(q == p or q.startswith(p.rstrip("/") + "/") or fnmatch.fnmatchcase(q, p) for q in listed)
        or (p.startswith(HOME + "/") and len(parts) == 4)
        or (p.startswith(HOME + "/Fun/Projects/") and len(parts) == 6)
        or (p.startswith("/var/lib/hermes/.hermes/profiles/") and len(parts) == 7)
    )


def _live_db(p: str) -> bool:
    folder, base = posixpath.split(p)
    if base in _LIVE_DB_FILES:
        return not p.startswith("/tmp/")
    holds_db = folder == "/var/lib/hermes/.hermes" or posixpath.dirname(folder) == "/var/lib/hermes/.hermes/profiles"
    return holds_db and any(fnmatch.fnmatchcase(f, base) for f in _LIVE_DB_FILES)


def _secret_path(raw: str, cwd: str = "") -> str | None:
    p = _norm_path(raw, cwd)
    base = posixpath.basename(p)
    public = base.endswith(".pub") or base in ("known_hosts", "known_hosts.old", "config", "authorized_keys")
    if (
        bool(_ENV_FILE_RE.match(base))
        or (base.startswith(".") and fnmatch.fnmatchcase(".env", base))
        or p.startswith("/run/secrets")
        or p == "/etc/shadow"
        or p.startswith("/etc/shadow-")
        or (bool(re.search(r"(?:^|/)\.ssh(?:/|$)", p)) and not public)
        or "/sops/age" in p
    ):
        return p
    return None


# ── rule 1: delete ───────────────────────────────────────────────────────
def _recursive(args: list[str]) -> bool:
    return any(a == "--recursive" or re.match(r"-[A-Za-z]*[rR]", a) for a in args)


def _values(word: str, env: dict[str, list[str]]) -> list[str]:
    """The word with every variable set earlier in the same text filled in."""
    out = [word]
    while len(out) < 40 and (m := next(filter(None, (re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", w) for w in out)), None)):
        out = [v for w in out for v in ([w.replace(m.group(0), part, 1) for part in m.group(1).split(",")]
                                        if m.group(0) in w else [w])]
    for m in re.finditer(r"\$\{(\w+)\}|\$(\w+)", word):
        known = env.get(m.group(1) or m.group(2))
        if known:
            out = [w.replace(m.group(0), v) for w in out for v in known][:20]
    return out


def _delete_findings(targets: list[str], ctx: _Ctx, recursive: bool = True) -> list[Finding]:
    out: list[Finding] = []
    for target in (v for t in targets for v in _values(t, ctx.env)):
        path = _norm_path(target, ctx.cwd)
        if _live_db(path):
            out.append((DELETE, f"{posixpath.basename(path)} is live Hermes state. Copy it to a scratch path and "
                                "delete the copy, or ask the user."))
        elif not recursive or _SUB in target or ":?" in target:
            continue
        elif "$" in path:
            if path.endswith("/") or target.endswith("/") or "/*" in path:
                out.append((DELETE, "recursive delete through a variable can become /* when the variable is empty. "
                                    "Write ${VAR:?} so an empty value stops the command."))
        elif _protected(path):
            out.append((DELETE, f"{path} is a protected path. Delete a named list of files inside it instead, "
                                "or ask the user."))
    return out


_HERMES_HOMES = ("/var/lib/hermes/.hermes", f"{HOME}/.hermes", "/var/lib/hermes/.hermes/profiles/qzprofile")
_FIND_NO_VALUE = {"-empty", "-readable", "-writable", "-executable", "-nouser", "-nogroup", "-depth", "-mount",
                  "-xdev", "-daystart", "-ignore_readdir_race", "-noleaf", "-warn", "-nowarn", "-quit"}
_FIND_OUTPUT = {"-print": 0, "-print0": 0, "-ls": 0, "-printf": 1, "-fprint": 1, "-fprint0": 1, "-fls": 1, "-fprintf": 2}


def _find_starts(args: list[str]) -> list[str]:
    starts: list[str] = []
    for a in args:
        if a in ("-H", "-L", "-P") and not starts:
            continue
        if a.startswith("-") or a in ("(", "!"):
            break
        starts.append(a)
    return starts or ["."]


class _Find:
    """Walks one find expression for one path. A test is True, False, or None
    when the text alone cannot tell; None counts as a match."""

    def __init__(self, words: list[str], path: str, depth: int):
        self.words, self.path, self.depth, self.at = words, path, depth, 0
        self.printed = self.printed_text = self.acted = False
        self.folder = posixpath.basename(path) == ".ssh"
        self.commands: list[list[str]] = []

    def run(self) -> "_Find":
        if self._any(True) is not False and not self.acted:
            self._print()
        return self

    def _print(self) -> None:
        self.printed = True
        self.printed_text = self.printed_text or not self.folder

    def _next(self) -> str:
        self.at += 1
        return self.words[self.at - 1] if self.at <= len(self.words) else ""

    def _peek(self) -> str:
        return self.words[self.at] if self.at < len(self.words) else ")"

    def _any(self, live: bool):
        folder = self.folder
        result = self._all(live)
        while self._peek() in ("-o", "-or", ","):
            self.folder = folder
            comma = self._next() == ","
            right = self._all(live and (comma or result is not True))
            if comma:
                result = right
            elif result is not True:
                result = right if result is False or right is True else None
            self.folder = folder
        return result

    def _all(self, live: bool):
        result = True
        while self._peek() not in (")", "-o", "-or", ","):
            if self._peek() in ("-a", "-and"):
                self._next()
                continue
            value = self._one(live and result is not False)
            if result is not False and value is not True:
                result = value
        return result

    def _one(self, live: bool):
        word = self._next()
        if word in ("!", "-not"):
            folder = self.folder
            value = self._one(live)
            self.folder = folder
            return None if value is None else not value
        if word == "(":
            value = self._any(live)
            self._next()
            return value
        if word.startswith(("-exec", "-ok")):
            command = list(itertools.takewhile(lambda w: w not in (";", "+"), self.words[self.at :]))
            self.at += len(command)
            batch = self._next() == "+"
            self.acted = True
            if live:
                skip = self.folder and command[:1] and command[0] in _FLAT_READERS
                self.commands.append([a for a in command if not (skip and a == "{}")])
            return True if batch else None
        if word in _FIND_OUTPUT:
            self.at += _FIND_OUTPUT[word]
            self.acted = True
            if live:
                self._print()
            return True
        if word in ("-prune", "-true"):
            return True
        if word == "-false":
            return False
        if word == "-delete":
            self.acted = True
            return True
        if word in _FIND_NO_VALUE or not word.startswith("-"):
            return None
        value = self._next()
        if word in ("-maxdepth", "-mindepth") and value.isdigit():
            return self.depth <= int(value) if word == "-maxdepth" else self.depth >= int(value)
        if word == "-type":
            self.folder = self.folder or value == "d"
            return None
        kind = word.lstrip("-")
        path, pattern = (self.path.lower(), value.lower()) if kind.startswith("i") else (self.path, value)
        if kind in ("name", "iname"):
            return fnmatch.fnmatchcase(posixpath.basename(path), pattern)
        if kind in ("path", "ipath", "wholename", "iwholename"):
            return fnmatch.fnmatchcase(path, pattern)
        if kind in ("regex", "iregex"):
            try:
                return bool(re.fullmatch(re.sub(r"\\([(){}|])", r"\1", pattern), path))
            except re.error:
                return None
        return None


def _entries(folder: str) -> list[str]:
    try:
        return [f"{folder}/{name}" for name in os.listdir(folder)]
    except OSError:
        return []


def _find_candidates(start: str, words: list[str]) -> list[tuple[str, str]]:
    """What the rules care about and this find could reach, as (path to judge,
    path the find sees): the start itself, the protected and secret paths below
    it, and a match of its own patterns. Any child of a folder stands for all."""
    depths = {a: int(b) for a, b in zip(words, words[1:]) if a in ("-mindepth", "-maxdepth") and b.isdigit()}
    limit, deepest = depths.get("-maxdepth", 4), depths.get("-mindepth", 1)

    def child(folder: str) -> tuple[str, str]:
        below = folder[len(start) :].strip("/")
        levels = min(max(deepest - len(below.split("/") if below else []), 1), 50)
        return posixpath.join(folder, "*"), posixpath.join(folder, *["qzchild"] * levels)

    if len(words) > 300:
        return [(start, start), child(start)]
    repos = [f"{HOME}/qzfolder", f"{HOME}/Fun/Projects/qzrepo"]
    state = [f"{h}/{f}" for h in _HERMES_HOMES for f in (".env", *_LIVE_DB_FILES)]
    real = [e for d in (HOME, f"{HOME}/Fun/Projects", "/var/lib/hermes/.hermes/profiles") for e in _entries(d)]
    known = [*BUILTIN_PROTECTED, *_extra_protected(), *repos, *real, _HERMES_HOMES[2], *state]
    out = [start, *(k for k in known if k.startswith(start.rstrip("/") + "/"))]
    children = [child(d) for d in out]
    out += [posixpath.join(d, ".git") for d in out]
    if start.startswith("/var/lib/hermes/.hermes/profiles/") and start.count("/") == 6:
        out += [f"{start}/{f}" for f in (".env", *_LIVE_DB_FILES)]
    for test, value in zip(words, words[1:]):
        if not re.match(r"-i?(name|path|wholename)$", test):
            continue
        if value.startswith("/") and value.startswith(start) and not re.search(r"[*?\[]", value):
            out.append(value)
        name = posixpath.basename(value)
        names = [name] if name else []
        if name.strip("*") and fnmatch.fnmatchcase(".env", name.lower() if test.startswith("-i") else name):
            names.append(".env")
        if limit:
            out += [posixpath.join(start, *["_"] * (min(max(min(limit, 4), deepest), 50) - 1), n) for n in names]
    return list(dict.fromkeys([*((p, p) for p in out), *children]))


def _find_runs(args: list[str], ctx: _Ctx) -> list[tuple[str, _Find]]:
    starts = _find_starts(args)
    first = next((i for i, a in enumerate(args) if a in ("(", "!") or (a.startswith("-") and a not in ("-H", "-L", "-P"))),
                 len(args))
    words = args[first:]
    out = []
    for raw in (v for s in starts for v in _values(s, ctx.env)):
        start = _norm_path(raw, ctx.cwd)
        for path, seen in _find_candidates(start, words):
            below = seen[len(start) :].strip("/")
            out.append((path, _Find(words, seen, len(below.split("/")) if below else 0).run()))
    return out


def _found_paths(name: str, args: list[str], ctx: _Ctx) -> tuple[list[str], list[str]]:
    """The paths a find, ls or echo hands to xargs, as far as known: all of them, and
    those that may be a file. `cat <folder>` prints nothing."""
    if name in ("ls", "echo", "printf"):
        paths = [a for a in args if not a.startswith("-")]
        return paths, paths
    runs = _find_runs(args, ctx) if name == "find" else []
    return [p for p, found in runs if found.printed], [p for p, found in runs if found.printed_text]


# ── rule 2: secrets ──────────────────────────────────────────────────────
_SEND_MSG = "{} is a secret file and this command sends it away. Keep the value in the process instead."
_WRITE_MSG = "{} is a secret file and is the target of this write. Write to another path."
_PRINT_MSG = ("printing {} would put a secret in the transcript. Read one value into a variable (K=$(grep ...)) "
              "or list the key names only (cut -d= -f1, grep -o '^[A-Z_]*').")


def _hides_values(name: str, args: list[str]) -> bool:
    """True when what the filter prints cannot contain a secret value."""
    joined = " ".join(args)
    if name == "wc" or name.endswith("sum"):
        return True
    if name in _GREPS:
        flags = "".join(a[1:] for a in args if re.match(r"-[A-Za-z]", a))
        if any(c in flags for c in "cqlL") or re.search(r"--(count|quiet|files-with)", joined):
            return True
        pattern = next((a for a in args if not a.startswith("-")), "")
        return "o" in flags and ("=" not in pattern or pattern.endswith("="))  and ".*" not in pattern
    if name == "cut":
        return bool(re.search(r"-f\s*1(?![\d,-])", joined) and "=" in joined) or bool(re.search(r"-c\s*1-\d\b", joined))
    if name == "sed":
        return "-i" in joined or bool(re.search(r"s([/|#,]).*=.*\1.*\1", joined) and ".*" in joined)
    if name in ("awk", "gawk"):
        return "length(" in joined or ("=" in joined and bool(re.search(r"print \$1\s*[;}]", joined)))
    if _is_python(name):
        return bool(re.search(r"\blen\(|\[0\]|\.keys\(", joined))
    return False


def _files_read(name: str, args: list[str], redirects: list[tuple[str, str]]) -> list[str]:
    files = [t for op, t in redirects if op in ("<", "0<")]
    if name in _READERS | _GREPS:
        plain = [a for a in args if not a.startswith("-")]
        if name in _SCRIPT_FIRST and not any(re.match(r"-[ef]$|--(regexp|file)", a) for a in args):
            plain = plain[1:]
        files += plain
    return files


def _files_written(name: str, args: list[str]) -> list[str]:
    plain = [a for a in args if not a.startswith("-")]
    if name in ("tee", "truncate"):
        return plain
    if name in ("cp", "mv", "install"):
        return plain[-1:] if len(plain) > 1 else []
    if name == "sed" and any(re.match(r"-[A-Za-z]*i|--in-place", a) for a in args):
        return plain
    return [a[3:] for a in args if a.startswith("of=")] if name == "dd" else []


def _files_sent(name: str, args: list[str], redirects: list[tuple[str, str]]) -> list[str]:
    files = [t for op, t in redirects if op in ("<", "0<")]
    if name == "ssh":
        return files
    if name in ("curl", "wget"):
        for i, a in enumerate(args):
            if re.match(r"-[a-zA-Z]*[dFT]|--(data|form|upload-file|post-file|body-file|json)", a):
                following = args[i + 1] if i + 1 < len(args) else ""
                files += [part.split(";")[0].lstrip("@") for v in (a, following)
                          for part in (v, v.split("@", 1)[-1], v.split("=", 1)[-1])]
        return files
    skip = False
    for a in args:
        if skip or a.startswith("-"):
            skip = not skip and a in ("-i", "-F", "-o", "-e", "-P", "--exclude", "--include", "--exclude-from")
            continue
        files.append(a)
    return files


def _first_secret(paths: list[str], ctx: _Ctx) -> str | None:
    for raw in (v for p in paths for v in _values(p, ctx.env)):
        found = _secret_path(raw, ctx.cwd)
        if found:
            return found
    return None


# ── rule 3: force push ───────────────────────────────────────────────────
_GATE_MSG = "this skips the commit gate. Fix what the gate reported instead of skipping it."
_FORCE_MSG = ("a force push rewrites history that is already on the remote. Push a new commit, "
              "or reset the remote branch by hand after asking the user.")


def _git_parts(args: list[str], cwd: str) -> tuple[str, list[str], str, bool]:
    """(subcommand, its arguments, working folder, hooks switched off)."""
    i, hooks_off = 0, False
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            value = args[i + 1] if i + 1 < len(args) else ""
            if args[i] == "-C":
                cwd = _norm_path(value, cwd)
            hooks_off |= args[i] == "-c" and value.lower().startswith("core.hookspath")
            i += 1
        i += 1
    return (args[i] if i < len(args) else ""), args[i + 1 :], cwd, hooks_off


def _skips_gate(sub: str, args: list[str]) -> bool:
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a == "--":
            return False
        elif a.startswith("--no-v") and "--no-verify".startswith(a):
            return True
        elif a in ("--message", "--file"):
            skip = True
        elif re.match(r"-[A-Za-z]", a) and sub == "commit":
            for k, ch in enumerate(a[1:], 1):
                if ch == "n":
                    return True
                if ch in "mFCctuS":
                    skip = k == len(a) - 1 and ch in "mFCct"
                    break
    return False


def _force_push(args: list[str]) -> bool:
    deletes = any(a == "--delete" or re.match(r"-[A-Za-z]*d", a) for a in args)
    for a in args:
        if a in ("--fo", "--for", "--forc", "--force") or a.startswith("--force-"):
            return True
        if len(a) > 3 and "--mirror".startswith(a):
            return True
        if re.fullmatch(r"(:)?(?:refs/heads/)?(?:main|master)", a) and (deletes or a.startswith(":")):
            return True
        if re.match(r"-[A-Za-z]*f", a):
            return True
        if not a.startswith("-") and (a.startswith("+") or ":+" in a):
            return True
    return False


# ── one statement ────────────────────────────────────────────────────────
def _statement(stmt: str, ctx: _Ctx, later: list[str], before: list[str]) -> list[Finding]:
    stripped = None
    while stripped != stmt:
        stripped = stmt
        stmt = _FUNCTION_RE.sub("", _KEYWORD_RE.sub("", stmt)).strip()
        if not stmt.startswith(("(", "{")):
            stmt = _CASE_LABEL_RE.sub("", stmt)
    if stmt.startswith("(") or re.match(r"\{\s", stmt):
        return _shell_findings(stmt[1 : _skip_group(stmt, 0) - 1], ctx.child())

    text, inner = _lift_substitutions(stmt)
    words, redirects = _words(text)
    name, args, wrappers = _unwrap(words)
    if "xargs" in wrappers and before:
        paths, files = _found_paths(*_unwrap(_words(_lift_substitutions(before[-1])[0])[0])[:2], ctx)
        texts = files if name in _FLAT_READERS else paths
        placed = [a.replace("{}", path) for a in args if "{}" in a for path in (texts if a == "{}" else paths)]
        args = [a for a in args if "{}" not in a] + (placed or texts)
    out: list[Finding] = []

    loop = re.match(r"for\s+(\w+)\s+in\s", text)
    if loop:
        ctx.env[loop.group(1)] = [w for w in words[3:] if "$" not in w or "$HOME" in w]

    exports = name in ("export", "local", "declare", "readonly")
    assigned = [m for m in map(_ASSIGN_RE.match, args if exports else words if not name else []) if m]
    for m in assigned:
        ctx.env.pop(m.group(1), None)
        if "$" not in m.group(2):
            ctx.env[m.group(1)] = [m.group(2)]
        else:
            ctx.env[m.group(1)] = [v for v in _values(m.group(2), ctx.env) if "$" not in v or "$HOME" in v]

    for script in inner:
        for kind, message in _shell_findings(script, ctx.child()):
            if kind != PRINT:
                out.append((kind, message))
            elif assigned:
                ctx.tainted.update(m.group(1) for m in assigned)
            elif name in ("echo", "printf"):
                out.append((PRINT, message))
            elif name in _SENDERS and any(
                    _SUB in f for f in _files_sent(name, args, redirects) + (args if name == "ssh" else [])):
                out.append((SECRET, _SEND_MSG.format("this file")))

    if name == "cd":
        target = next((a for a in args if not a.startswith("-")), "~")
        target = _values(target, ctx.env)[0]
        ctx.cwd = "" if "$" in target.replace("$HOME", "") else _norm_path(target, ctx.cwd)
        return out
    if name in (".", "source"):
        ctx.sourced = ctx.sourced or bool(_first_secret(args, ctx))
        return out

    # ── a script given as text ───────────────────────────────────────────
    flag = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-zA-Z]*c", a)), None)
    if name in _SHELLS and flag is not None and flag + 1 < len(args):
        return out + _unless_hidden(_shell_findings(args[flag + 1], ctx.child()), ctx, later)
    if _is_python(name) and flag is not None and flag + 1 < len(args):
        return out + _unless_hidden(_code_findings(args[flag + 1], ctx.child()), ctx, later)
    if name == "eval":
        return out + _shell_findings(" ".join(args), ctx.child())

    if name in _ONE_LINERS and _ONE_LINERS[name].search(text) and (secret := _first_secret(re.findall(r"[\w./~$-]+", _JS_ENV_RE.sub("", text)), ctx)):
        out += _unless_hidden([(PRINT, _PRINT_MSG.format(secret))], ctx, later)

    # ── rule 1 ───────────────────────────────────────────────────────────
    if name == "rm":
        out += _delete_findings([a for a in args if not a.startswith("-")], ctx, _recursive(args))
    elif name == "find":
        if "-delete" in args:
            out += _delete_findings(_find_starts(args), ctx)
        for path, found in _find_runs(args, ctx):
            for command in found.commands:
                filled = " ".join(shlex.quote(a.replace("{}", path)) for a in command)
                out += _unless_hidden(_shell_findings(filled, ctx.child()), ctx, later)

    # ── rule 3 ───────────────────────────────────────────────────────────
    if name == "git":
        sub, rest, folder, hooks_off = _git_parts(args, ctx.cwd)
        if sub == "push" and _force_push(rest):
            out.append((PUSH, _FORCE_MSG))
        if sub in ("push", "commit") and (hooks_off or _skips_gate(sub, rest)):
            out.append((PUSH, _GATE_MSG))
        if sub == "rm" and _recursive(rest):
            here = ctx.child()
            here.cwd = folder
            out += _delete_findings([a for a in rest if not a.startswith("-")], here)

    # ── rule 2 ───────────────────────────────────────────────────────────
    written = [t for op, t in redirects if ">" in op] + _files_written(name, args)
    if secret := _first_secret(written, ctx):
        out.append((SECRET, _WRITE_MSG.format(secret)))
    if name in _SENDERS and (secret := _first_secret(_files_sent(name, args, redirects), ctx)):
        out.append((SECRET, _SEND_MSG.format(secret)))

    quiet = any(op in (">", "1>", "&>", ">&", ">>") for op, t in redirects if t == "/dev/null")
    if quiet:
        return out
    if (secret := _first_secret(_files_read(name, args, redirects), ctx)) and name in _READERS | _GREPS | {"tee"}:
        if not _hides_values(name, args):
            out += _unless_hidden([(PRINT, _PRINT_MSG.format(secret))], ctx, later)
    elif later and name in ("tar", "gzip", "zip", "gpg", "openssl") and (secret := _first_secret(args, ctx)):
        out += _unless_hidden([(PRINT, _PRINT_MSG.format(secret))], ctx, later)

    to_file = any(">" in op and not op.startswith("2") for op, _ in redirects)
    if not to_file and "-i" not in words and _shows_environment(name, args, wrappers) and not _finds_no_secret(later):
        out += _unless_hidden([(PRINT, _PRINT_MSG.format("the environment"))], ctx, later)
    if not later and not to_file:
        shown = name in ("echo", "printf") and any(
            re.search(rf"\$(?:{v}\b|\{{{v}\}})", a) for a in args for v in ctx.tainted)
        shown |= name in ("echo", "printf") and ctx.sourced and any(_SECRET_NAME_RE.search(a) for a in args)
        shown |= ctx.sourced and name in ("", "printenv", "set") and bool(words) and not args and not assigned
        if shown:
            out.append((PRINT, _PRINT_MSG.format("a value read from a secret file")))
    return out


def _shows_environment(name: str, args: list[str], wrappers: list[str]) -> bool:
    """`env` and `printenv` list every key this process was started with."""
    if name == "printenv":
        names = [a for a in args if not a.startswith("-")]
        return not names or any(_SECRET_NAME_RE.search(f"${n}") for n in names)
    return not name and wrappers[-1:] == ["env"] and "command" not in wrappers


def _finds_no_secret(later: list[str]) -> bool:
    """True when the grep behind `env` matches no secret this process was started with."""
    name, args, _ = _unwrap(_words(_lift_substitutions(later[0])[0])[0]) if later else ("", [], [])
    flags = "".join(a[1:] for a in args if re.match(r"-[A-Za-z]", a))
    plain = [a for a in args if not a.startswith("-")]
    if name not in _GREPS or len(plain) != 1 or set(flags) - set("iEoew"):
        return False
    try:
        pattern = re.compile(plain[0].replace("\\|", "|"), re.I if "i" in flags else 0)
    except re.error:
        return False
    return not any(pattern.search(f"{k}={v}") for k, v in os.environ.items() if _SECRET_NAME_RE.search(f"${k}"))


def _unless_hidden(findings: list[Finding], ctx: _Ctx, later: list[str]) -> list[Finding]:
    """Drop PRINT when a later stage of the pipe hides or consumes the text;
    make it a send when that stage is the network."""
    prints = [f for f in findings if f[0] == PRINT]
    if not prints or not later:
        return findings
    others = [f for f in findings if f[0] != PRINT]
    for stage in later:
        words, redirects = _words(_lift_substitutions(stage)[0])
        name, args, _ = _unwrap(words)
        if _hides_values(name, args) or any(">" in op and t == "/dev/null" and op[0] != "2" for op, t in redirects):
            return others
        if name in _SENDERS:
            return others + [(SECRET, _SEND_MSG.format("the secret file read earlier in this pipe"))]
        if name not in _READERS | _GREPS | {"tee"}:
            return others
    return findings


def _shell_findings(cmd: str, ctx: _Ctx) -> list[Finding]:
    if ctx.depth > MAX_DEPTH:
        return []
    out: list[Finding] = []
    cmd, bodies = _lift_heredocs(cmd)
    for line, body in bodies:
        for pipe in _pipelines(line):
            at = next((i for i, s in enumerate(pipe) if "\0" in s), None)
            if at is None:
                continue
            for stage in pipe[at:]:
                name, args, _ = _unwrap(_words(_lift_substitutions(stage)[0])[0])
                if name in _SHELLS:
                    out += _shell_findings(body, ctx.child())
                elif _is_python(name) and "-c" not in args:
                    out += _code_findings(body, ctx.child())
    for pipe in _pipelines(cmd):
        for i, stmt in enumerate(pipe):
            out += _statement(stmt, ctx, pipe[i + 1 :], pipe[:i])
    return out


# ── python source ────────────────────────────────────────────────────────
_RUNS_SHELL = {"system", "popen", "run", "call", "Popen", "check_output", "check_call", "getoutput",
               "getstatusoutput", "terminal"}
_PASS_THROUGH = {"read", "read_text", "readlines", "readline", "strip", "splitlines", "decode", "str", "repr",
                 "dict", "dumps", "get"}


class _Python:
    def __init__(self, tree: ast.AST, ctx: _Ctx):
        self.ctx = ctx
        self.names: dict[str, list] = {}
        self.tainted: set[str] = set()
        self.out: list[Finding] = []
        self.shell: dict[int, list[Finding]] = {}
        nodes = list(ast.walk(tree))
        calls = [n for n in nodes if isinstance(n, ast.Call)]
        bodies = {n.name: n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        bodies |= {n.targets[0].id: n.value for n in nodes if isinstance(n, ast.Assign)
                   and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Lambda)}
        functions = {name: [a.arg for a in n.args.args if a.arg != "self"] for name, n in bodies.items()}
        self.params = {p for params in functions.values() for p in params}
        runs = {name: [c for c in ast.walk(n) if isinstance(c, ast.Call) and self.name(c) in _RUNS_SHELL]
                for name, n in bodies.items()}
        self.shell_helpers = {name for name, found in runs.items() if found}
        self.printing_helpers = {name for name in self.shell_helpers if self._prints_result(bodies[name], runs[name])}
        # a name can be built from another name, so read the assignments until they settle
        for _ in range(3):
            self.names = self._read_names(nodes, calls, functions)
        for call in calls:
            self.delete_or_shell(call)
        self._taint(nodes)
        for call in calls:
            self.print_or_send(call)

    def _prints_result(self, body: ast.AST, runs: list) -> bool:
        """True when the function shows the output of the commands it runs."""
        self.shell = {id(c): [(PRINT, "")] for c in runs}
        nodes = list(ast.walk(body))
        self._taint(nodes)
        shows = any(isinstance(n, ast.Call) and self.name(n) == "print" and any(map(self.exposes, n.args))
                    for n in nodes)
        self.shell, self.tainted = {}, set()
        return shows

    def _taint(self, nodes: list) -> None:
        for _ in range(2):
            for node in nodes:
                if isinstance(node, ast.Assign) and self.exposes(node.value):
                    self.tainted.update(t.id for t in node.targets if isinstance(t, ast.Name))
                elif isinstance(node, (ast.For, ast.comprehension)) and self.exposes(node.iter):
                    self.tainted.update(t.id for t in [node.target] if isinstance(t, ast.Name))
                elif isinstance(node, ast.With):
                    self.tainted.update(i.optional_vars.id for i in node.items
                                        if isinstance(i.optional_vars, ast.Name) and self.exposes(i.context_expr))

    def _read_names(self, nodes: list, calls: list, functions: dict[str, list[str]]) -> dict[str, list]:
        found: dict[str, list] = {}

        def add(name: str, values: list) -> None:
            known = found.setdefault(name, [])
            known.extend(v for v in values if v not in known)

        for node in nodes:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                add(node.targets[0].id, self.values(node.value))
            elif isinstance(node, (ast.For, ast.comprehension)):
                picks = node.ifs if isinstance(node, ast.comprehension) else [
                    n for b in node.body for n in ast.walk(b) if isinstance(n, ast.If)]
                if picks and isinstance(node.iter, ast.Call):
                    # a folder listing with a condition: the loop picks entries, it doesn't take them all
                    continue
                for target in ast.walk(node.target):
                    if isinstance(target, ast.Name):
                        add(target.id, self.items(node.iter))
        for call in calls:
            params = functions.get(self.name(call), [])
            for param, arg in [*zip(params, call.args), *((k.arg, k.value) for k in call.keywords if k.arg in params)]:
                add(param, self.values(arg))
        return found

    @staticmethod
    def name(call: ast.Call) -> str:
        f = call.func
        return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""

    def values(self, node) -> list:
        """Every text (or argument list) this expression is known to be; an
        unknown part becomes a shell variable, so the shell rules see it."""
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else []
        if isinstance(node, ast.Name):
            return self.names.get(node.id, [])[:20]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [list(parts) for parts in self.combine(node.elts)]
        if isinstance(node, (ast.Dict, ast.Set)):
            return [self.items(node)]
        if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
            return self.items(node.value)
        if isinstance(node, ast.JoinedStr):
            return ["".join(parts) for parts in self.combine(
                [v.value if isinstance(v, ast.FormattedValue) else v for v in node.values])]
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            sep = "/" if isinstance(node.op, ast.Div) else ""
            left, right = self.values(node.left), self.values(node.right)
            if isinstance(node.op, ast.Add) and any(isinstance(v, list) for v in left + right):
                return [(left or [[]])[0] + (right or [[]])[0]] if all(
                    isinstance(v, list) for v in left + right) else []
            return [sep.join(parts) for parts in self.combine([node.left, node.right])]
        if isinstance(node, ast.Call):
            fn = self.name(node)
            if fn in ("Path", "expanduser", "str", "abspath", "realpath", "quote") and node.args:
                return self.texts(node.args[0])
            if fn == "home":
                return [HOME]
            if fn == "join" and len(node.args) > 1:
                return ["/".join(parts) for parts in self.combine(node.args)]
        return []

    def items(self, node) -> list:
        """What a loop over this expression, or an index into it, can give."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [v for e in node.elts for v in (self.items(e) if isinstance(e, ast.Tuple) else self.values(e))]
        if isinstance(node, ast.Dict):
            return [v for e in node.values for v in self.values(e)]
        if isinstance(node, ast.Name):
            return [v for whole in self.names.get(node.id, []) if isinstance(whole, list) for v in whole]
        if isinstance(node, ast.Call):
            fn = self.name(node)
            owner = node.func.value if isinstance(node.func, ast.Attribute) else None
            if fn in ("glob", "iglob", "rglob") and node.args:
                base = [f"{v}/" for v in self.texts(owner)] if self.values(owner) else [""]
                return [b + v for b in base for v in self.texts(node.args[0]) if v != "$UNKNOWN"]
            if fn == "iterdir":
                return [f"{v}/*" for v in self.values(owner) if isinstance(v, str)]
            if fn == "listdir" and node.args:
                return []
            if fn in ("items", "values"):
                return self.items(owner)
            if fn in ("sorted", "list", "set", "reversed", "enumerate") and node.args:
                return self.items(node.args[0])
        return []

    def texts(self, node) -> list[str]:
        return [v for v in self.values(node) if isinstance(v, str)] or ["$UNKNOWN"]

    def text(self, node) -> str:
        return self.texts(node)[0]

    def combine(self, nodes: list) -> list[tuple[str, ...]]:
        return list(itertools.islice(itertools.product(*map(self.texts, nodes)), 20))

    def secret(self, node) -> str | None:
        return next((s for v in self.values(node) if isinstance(v, str) and (s := _secret_path(v, self.ctx.cwd))), None)

    def delete_or_shell(self, call: ast.Call) -> None:
        fn = self.name(call)
        kw = {k.arg: k.value for k in call.keywords}
        if fn == "rmtree" and call.args:
            self.out += _delete_findings([v for v in self.values(call.args[0]) if isinstance(v, str)], self.ctx)
        elif fn in ("remove", "unlink"):
            target = call.args[0] if call.args else getattr(call.func, "value", None)
            self.out += _delete_findings([v for v in self.values(target) if isinstance(v, str)], self.ctx, False)
        elif fn in _RUNS_SHELL:
            source = call.args[0] if call.args else kw.get("command") or kw.get("args") or kw.get("cmd")
            here = self.ctx.child()
            if folder := kw.get("cwd") or kw.get("workdir"):
                here.cwd = _norm_path(self.text(folder), here.cwd)
            found: list[Finding] = []
            for value in self.values(source):
                script = value if isinstance(value, str) else " ".join(map(shlex.quote, value))
                found += _hardline(script) + _shell_findings(script, here.child())
            prints = [f for f in found if f[0] == PRINT]
            # in a helper the text differs per caller, so the caller is judged, not the helper
            from_caller = source is not None and any(
                isinstance(n, ast.Name) and n.id in self.params for n in ast.walk(source))
            self.shell[id(call)] = [] if from_caller else prints
            self.out += [f for f in found if f[0] != PRINT]
            inherits = fn in ("system", "run", "call", "Popen", "check_call") and not {
                "capture_output", "stdout"} & set(kw)
            if inherits:
                self.out += prints
        elif fn in self.shell_helpers:
            scripts = [v for a in call.args for v in self.values(a) if isinstance(v, str)]
            self.shell[id(call)] = [f for v in scripts for f in _shell_findings(v, self.ctx.child()) if f[0] == PRINT]
            if fn in self.printing_helpers:
                self.out += self.shell[id(call)]

    def exposes(self, node) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.tainted
        if isinstance(node, ast.Attribute):
            if node.attr == "environ":
                return True
            return node.attr in ("stdout", "output", "text") and self.exposes(node.value)
        if isinstance(node, ast.Subscript):
            whole = isinstance(node.slice, ast.Slice) or getattr(node.slice, "value", "") in ("output", "stdout", "content")
            return whole and not (isinstance(node.value, ast.Attribute) and node.value.attr == "environ") \
                and self.exposes(node.value)
        if isinstance(node, ast.JoinedStr):
            return any(isinstance(v, ast.FormattedValue) and self.exposes(v.value) for v in node.values)
        if isinstance(node, ast.BinOp):
            return self.exposes(node.left) or self.exposes(node.right)
        if isinstance(node, ast.Call):
            fn = self.name(node)
            if self.shell.get(id(node)):
                return True
            if fn in ("open", "read_file") and node.args:
                return bool(self.secret(node.args[0]))
            if fn == "get" and node.args and not self.shell and getattr(node.args[0], "value", "") != "content":
                return False
            if fn in _PASS_THROUGH:
                owner = node.func.value if isinstance(node.func, ast.Attribute) else None
                if owner is not None and fn in ("read_text", "read") and self.secret(owner):
                    return True
                if owner is not None and self.exposes(owner) and not self._is_environ(owner):
                    return True
                return any(self.exposes(a) for a in node.args)
        return False

    @staticmethod
    def _is_environ(node) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "environ"

    def print_or_send(self, call: ast.Call) -> None:
        fn = self.name(call)
        if fn == "print" or (fn == "write" and "stdout" in ast.dump(call.func)):
            if any(self.exposes(a) for a in call.args):
                self.out.append((PRINT, _PRINT_MSG.format("a secret file or the whole environment")))
        elif fn in ("post", "put", "patch", "urlopen", "Request"):
            sent = call.args[1:] + [k.value for k in call.keywords if k.arg in ("data", "files", "json", "content")]
            inner = [n for s in sent for n in ast.walk(s)]
            if any(self.exposes(s) for s in sent) or any(
                    isinstance(n, ast.Call) and self.name(n) == "open" and self.exposes(n) for n in inner):
                self.out.append((SECRET, _SEND_MSG.format("a secret file")))


def _code_findings(code: str, ctx: _Ctx) -> list[Finding]:
    if ctx.depth > MAX_DEPTH:
        return []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
    except (SyntaxError, ValueError):
        # python refuses this text as well, so nothing in it can run
        return []
    return _Python(tree, ctx).out


# ── hardline shapes for shell text inside execute_code ───────────────────
_CMDPOS = r"(?:^|\n|;|&&|\|\||\||\$\()\s*(?:sudo\s+(?:-\S+\s+)*)?"
_SYSTEM = r"/(?:home|root|etc|usr|var|bin|sbin|boot|lib|nix)?/?\*?"
_HARDLINE = [re.compile(p, re.IGNORECASE) for p in (
    _CMDPOS + r"rm\s+(?:-\S+\s+)+['\"]?(?:" + _SYSTEM + r"|~/?\*?|\$\{?HOME\}?/?\*?)['\"]?(?=[\s)`;|&]|$)",
    _CMDPOS + r"mkfs(?:\.\w+)?\b",
    r"\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|hd|mmcblk|vd|xvd)\w*",
    r">\s*/dev/(?:sd|nvme|hd|mmcblk|vd|xvd)\w*",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
    _CMDPOS + r"kill\s+(?:-\S+\s+)*-1\b",
    _CMDPOS + r"(?:shutdown|reboot|halt|poweroff|init\s+[06])(?=\s|$)",
    _CMDPOS + r"systemctl\s+(?:poweroff|reboot|halt|kexec)\b",
)]


def _hardline(script: str) -> list[Finding]:
    text, _ = _lift_heredocs(script)
    if any(p.search(text) for p in _HARDLINE):
        return [("hardline", "this shape is on Hermes' hardline list (root or system wipe, raw disk write, "
                             "shutdown) and is never run. Scope the command to the files you mean.")]
    return []


# ── hook ─────────────────────────────────────────────────────────────────
def _hook(*, tool_name: str = "", args=None, **_) -> dict | None:
    if tool_name not in ("terminal", "execute_code") or not isinstance(args, dict):
        return None
    shell = tool_name == "terminal"
    text = args.get("command") if shell else args.get("code") or args.get("command")
    if not isinstance(text, str) or not text.strip():
        return None

    try:
        ctx = _Ctx(cwd=_norm_path(str(args.get("workdir") or "")))
        findings = _shell_findings(text, ctx) if shell else _code_findings(text, ctx)
    except Exception as exc:  # noqa: BLE001 - the hook must never crash a turn
        logger.warning("jev-gate: rule evaluation failed: %r", exc)
        if re.search(r"\brm\b|rmtree|-delete\b|push|--no-v|hookspath|\.env\b|/run/secrets|\.ssh/|/etc/shadow|sops/age", text, re.IGNORECASE):
            return {
                "action": "block",
                "message": "jev-gate/block [error]: the rule check itself failed on text that mentions a delete, "
                           "a push or a secret; retry with a simpler command.",
            }
        return None
    if findings:
        rule, message = findings[0]
        rule = SECRET if rule == PRINT else rule
        return {"action": "block", "message": f"jev-gate/block [{rule}]: {message}"}
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _hook)
    logger.info("jev-gate: active (fixed rules: delete, secret, force push)")


__all__ = ["_hook"]
