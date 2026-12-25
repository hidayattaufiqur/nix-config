"""jev-gate plugin — fixed rules decide whether a command is safe before it runs.

The approval card is off (approvals.mode: off per user decision 2026-10-22:
cards arrive on Discord without a ping and fail closed at the timeout), so this
hook is the gate for `terminal` and `execute_code`. The name is historical. The
decision is a pure function of the text: no network, no model, no cache, a few
regex passes per call.

Three rules block, and nothing else does:

  1. delete  — a recursive delete of a protected path, or of a state.db /
                kanban.db. A recursive delete through `$VAR/` or `$VAR/*` is
                blocked unless written `${VAR:?}`, because an empty variable
                turns it into `/*`.
  2. secret  — printing, sending away or overwriting a secret file.
  3. force push — `git push` with a force flag or a +ref, and `--no-verify` on
                `git commit` or `git push`.

Hermes' own floor (tools/approval.py hardline list, approvals.deny) still
applies to `terminal` and is not copied there. It does NOT look inside an
`execute_code` script, so the hardline shapes are checked here on the shell
text such a script hands to a shell.

The text counts where it is a command: a quoted argument, a comment or a
heredoc body written to a file does not count. A heredoc fed to sh, bash or
python does, and so does the payload of `bash -c` or `python -c`.

A failure inside this plugin is logged; it blocks only when the text still
mentions rm, rmtree, push or a secret path.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import shlex

logger = logging.getLogger(__name__)

HOME = "/home/smolpanda"
PROTECTED_FILE = "/var/lib/hermes/.hermes/context/protected-paths.txt"

# Protected roots. Deeper paths, /tmp and scratch folders are allowed; see
# _protected() for the shape of "direct child" and of the .git folders.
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
)

_OPERATORS = {"&&", "||", ";", "|", "&", "\n", "(", ")", "{", "}"}
_WRAPPERS = {"sudo", "env", "exec", "nohup", "setsid", "time", "command", "nice", "stdbuf", "xargs"}
_INTERPRETERS = {"sh", "bash", "zsh", "dash", "ksh"}
_PYTHON = {"python", "python3", "python3.13"}
_READERS = {"cat", "head", "tail", "less", "more", "bat", "sed", "awk", "strings", "xxd", "od",
            "base64", "nl", "tac", "rev", "sort", "uniq", "tr", "fold", "column", "jq"}
_GREP_LIKE = {"grep", "egrep", "rg"}
_SECRET_SENDERS = {"curl", "scp", "rsync", "nc", "ncat", "netcat", "sftp", "wget"}


# ── text → statements → tokens ───────────────────────────────────────────
def _split_statements(cmd: str) -> list[str]:
    """Split on shell operators that are outside quotes and parentheses.

    Newlines separate statements too: a compound command written on several
    lines must not turn its second command into an argument of the first.
    """
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(cmd)
    quote = None
    depth = 0
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(cmd[i + 1])
            i += 2
            continue
        if ch in "({":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch in ")}":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0:
            if cmd[i : i + 2] in ("&&", "||"):
                stmt = "".join(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = []
                i += 2
                continue
            if ch == "&" and (cmd[i - 1] in "><" or cmd[i + 1 : i + 2] == ">"):
                # a redirect, not a separator: "2>&1", "&>/dev/null"
                buf.append(ch)
                i += 1
                continue
            if ch in ";\n|&":
                stmt = "".join(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        out.append(stmt)
    return out


def _tokens(stmt: str) -> list[str]:
    """shlex tokens with quotes removed; operators stay separate items."""
    lex = shlex.shlex(stmt, posix=True, punctuation_chars="();<>|&")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        # Unbalanced quote: whitespace split so the command is still judged.
        return stmt.split()


def _strip_heredoc_bodies(cmd: str) -> tuple[str, list[tuple[list[str], str]]]:
    """Remove heredoc bodies from the text and return them with the command
    that consumed them, so only a script body is judged as code."""
    lines = cmd.split("\n")
    kept: list[str] = []
    bodies: list[tuple[list[str], str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        m = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
        if not m:
            i += 1
            continue
        delim = m.group(2)
        consumer = _tokens(line[: m.start()])
        body: list[str] = []
        j = i + 1
        while j < len(lines) and lines[j].strip() != delim:
            body.append(lines[j])
            j += 1
        if body:
            bodies.append((consumer, "\n".join(body)))
        i = j + 1
    return "\n".join(kept), bodies


def _command_word(tokens: list[str]) -> str:
    """The command word, skipping VAR=val, wrappers and their flags."""
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) or t in _OPERATORS or t in "()" or t in _WRAPPERS:
            i += 1
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t
    return ""


def _unwrap(tokens: list[str]) -> tuple[str, list[str]]:
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) or t in _OPERATORS or t in "()" or t in _WRAPPERS or t.startswith("-"):
            i += 1
            continue
        return t, tokens[i + 1 :]
    return "", []


# ── protected paths ──────────────────────────────────────────────────────
_extra_cache: tuple[str, list[str]] | None = None


def _extra_protected() -> list[str]:
    """Extra protected paths from a runtime file (never committed: the repo is
    public). A missing file is logged and the built-in list stands alone."""
    global _extra_cache
    try:
        st = os.stat(PROTECTED_FILE)
        stamp = f"{st.st_mtime_ns}:{st.st_size}"
        if _extra_cache is not None and _extra_cache[0] == stamp:
            return _extra_cache[1]
        with open(PROTECTED_FILE, encoding="utf-8") as fh:
            paths = [_norm_path(l.strip()) for l in fh if l.strip() and not l.strip().startswith("#")]
        _extra_cache = (stamp, paths)
        return paths
    except OSError:
        if _extra_cache is None:
            logger.info("jev-gate: no %s; using the built-in protected list", PROTECTED_FILE)
            _extra_cache = ("missing", [])
        return _extra_cache[1]


def _norm_path(raw: str) -> str:
    p = raw.strip().strip("\"'")
    p = p.replace("${HOME}", HOME).replace("$HOME", HOME)
    if p == "~" or p.startswith("~/"):
        p = HOME + p[1:]
    if not p.startswith("/"):
        return p
    p = posixpath.normpath(p)
    if p.startswith("//"):
        p = "/" + p.lstrip("/")
    return p


def _protected(path: str) -> bool:
    p = _norm_path(path)
    while p.endswith("/*"):
        p = p[:-2]
    if not p:
        return False
    if p in BUILTIN_PROTECTED:
        return True
    parts = p.split("/")
    # /home/smolpanda/<direct child>
    if p.startswith(HOME + "/") and len(parts) == 4:
        return True
    # /home/smolpanda/Fun/Projects/<repo>
    if p.startswith(HOME + "/Fun/Projects/") and len(parts) == 6:
        return True
    # /var/lib/hermes/.hermes/profiles/<name>
    if p.startswith("/var/lib/hermes/.hermes/profiles/") and len(parts) == 7:
        return True
    # the .git folder of any of the above
    if "/.git" in p:
        base = p.split("/.git")[0]
        if base and base != p and _protected(base):
            return True
    for ex in _extra_protected():
        if p == ex or p == ex + "/.git" or p.startswith(ex + "/.git/"):
            return True
    return False


def _live_db(path: str) -> bool:
    """state.db / kanban.db are live state, wherever they are (not /tmp)."""
    p = _norm_path(path)
    if p.startswith("/tmp"):
        return False
    return posixpath.basename(p) in ("state.db", "kanban.db")


# ── secret paths ─────────────────────────────────────────────────────────
def _secret_path(raw: str) -> str | None:
    p = _norm_path(raw)
    if not p.startswith("/"):
        return None
    base = posixpath.basename(p)
    if base == ".env" or base.endswith(".env"):
        return p
    if p.startswith("/run/secrets"):
        return p
    if p == "/etc/shadow" or p.startswith("/etc/shadow-"):
        return p
    if "/.ssh/" in p and not base.endswith(".pub") and base not in ("known_hosts", "known_hosts.old", "config"):
        return p
    if "/sops/age" in p:
        return p
    return None


def _reader_prints_content(tokens: list[str], reader: str) -> bool:
    """False when the invocation only reports names, counts or a match test."""
    if reader in ("sed", "awk") and any(t.startswith("-i") for t in tokens[1:]):
        return False
    if reader in _GREP_LIKE:
        for t in tokens[1:]:
            if t.startswith("-") and not t.startswith("--"):
                if any(c in t[1:] for c in "cqlL"):
                    return False
            if t in ("--count", "--quiet", "--files-with-matches", "--files-without-match"):
                return False
            if "o" in t[1:]:
                # -o prints only the match, so the match pattern is the filter
                return False
    if reader == "cut" and any(t == "-f1" for t in tokens[1:]):
        return False
    return True


# ── rule 1: dangerous delete ─────────────────────────────────────────────
def _recursive_flags(args: list[str]) -> bool:
    for a in args:
        if a == "--recursive":
            return True
        if a.startswith("--"):
            continue
        if a.startswith("-") and ("r" in a[1:] or "R" in a[1:]):
            return True
    return False


_UNSET_RE = re.compile(r":\?")


def _check_delete_targets(targets: list[str], cwd: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for t in targets:
        if not t or t == "-":
            continue
        if t.startswith("$(") or "`" in t:
            # $(...) cannot be resolved statically; a literal path inside it
            # was already judged by the substitution scan.
            continue
        if "$" in t and re.sub(r"\$\{?HOME\}?", HOME, t) != t:
            # $HOME / ${HOME} names a real path; judge it as that path
            out += _check_delete_targets([re.sub(r"\$\{?HOME\}?", HOME, t)], cwd)
            continue
        if "$" in t:
            if _UNSET_RE.search(t):
                continue
            if t.endswith("/") or t.endswith("/*") or "/*" in t:
                out.append((
                    "delete",
                    "recursive delete through a variable can become /* when the variable is empty. "
                    "Write ${VAR:?} so an empty value stops the command.",
                ))
            continue
        if not t.startswith(("/", ".", "~")):
            if _live_db(t):
                out.append((
                    "delete",
                    f"{posixpath.basename(t)} is live Hermes state. Copy it to a scratch path and delete the copy, "
                    "or ask the user.",
                ))
            continue
        resolved = t
        if not t.startswith("/") and cwd:
            resolved = posixpath.join(cwd, t)
        if _live_db(resolved):
            out.append((
                "delete",
                f"{posixpath.basename(resolved)} is live Hermes state. Copy it to a scratch path and delete the copy, "
                "or ask the user.",
            ))
            continue
        if _protected(resolved):
            out.append((
                "delete",
                f"{_norm_path(resolved)} is a protected path. Delete a named list of files inside it instead, "
                "or ask the user.",
            ))
    return out


# ── rule 3: force push ───────────────────────────────────────────────────
_NO_VERIFY_MSG = "--no-verify skips the commit gate. Fix what the gate reported instead of skipping it."
_FORCE_MSG = ("a force push rewrites history that is already on the remote. Push a new commit, "
              "or reset the remote branch by hand after asking the user.")


def _force_push(args: list[str]) -> bool:
    for a in args:
        if a in ("--force", "--force-with-lease", "--mirror", "--force-if-includes"):
            return True
        if a.startswith("--force-with-lease="):
            return True
        if a.startswith("-") and not a.startswith("--") and "f" in a[1:]:
            return True
        if not a.startswith("-") and a.startswith("+"):
            return True
        if not a.startswith("-") and ":" in a and a.split(":", 1)[1].startswith("+"):
            return True
    return False


# ── statement judging ────────────────────────────────────────────────────
def _statement_findings(tokens: list[str], stmt: str, cwd: str, depth: int,
                        capture: bool = False) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    head, args = _unwrap(tokens)
    if not head:
        return out
    name = posixpath.basename(head)

    # a command substitution is its own script; inside an assignment it is a
    # capture, so a read into a variable is allowed there (a delete or a send is not)
    is_assign = bool(_ASSIGN_RE.match(stmt))
    for inner in _substitutions(stmt):
        out += _shell_findings(inner, depth + 1, cwd, capture=is_assign or capture)

    # ── rule 1 ───────────────────────────────────────────────────────────
    if name == "rm":
        if _recursive_flags(args):
            out += _check_delete_targets([a for a in args if not a.startswith("-")], cwd)
        else:
            out += _check_delete_targets([a for a in args if not a.startswith("-")], cwd)
    elif name == "find":
        deletes = "-delete" in args
        if deletes:
            starts: list[str] = []
            for a in args:
                if a.startswith("-") or a in ("(", ")"):
                    break
                starts.append(a)
            out += _check_delete_targets(starts or ["."], cwd)
    elif name == "git" and args[:1] == ["rm"] and _recursive_flags(args[1:]):
        out += _check_delete_targets([a for a in args[1:] if not a.startswith("-")], cwd)

    # ── rule 3 ───────────────────────────────────────────────────────────
    if name == "git" and args:
        sub = args[0]
        if sub == "push":
            rest = args[1:]
            if _force_push(rest):
                out.append(("force push", _FORCE_MSG))
            if "--no-verify" in rest:
                out.append(("force push", _NO_VERIFY_MSG))
        elif sub == "commit" and "--no-verify" in args[1:]:
            out.append(("force push", _NO_VERIFY_MSG))

    # ── rule 2 ───────────────────────────────────────────────────────────
    out += _secret_findings(name, args, tokens, stmt, capture)
    return out


def _substitutions(stmt: str) -> list[str]:
    inner: list[str] = []
    i, n = 0, len(stmt)
    quote = None
    while i < n:
        ch = stmt[i]
        if ch == "\\":
            i += 2
            continue
        if quote and ch == quote:
            quote = None
            i += 1
            continue
        if ch in ("'", '"') and not quote:
            quote = ch
            i += 1
            continue
        if ch == "$" and i + 1 < n and stmt[i + 1] == "(":
            depth, j = 1, i + 2
            while j < n and depth:
                if stmt[j] == "(":
                    depth += 1
                elif stmt[j] == ")":
                    depth -= 1
                j += 1
            inner.append(stmt[i + 2 : j - 1])
            i = j
            continue
        if ch == "`":
            j = stmt.find("`", i + 1)
            if j != -1:
                inner.append(stmt[i + 1 : j])
                i = j + 1
                continue
        i += 1
    return inner


_MASK_RE = re.compile(
    r"sed\s+(?:-e\s+)?['\"]s/=[^/]*/|cut\s+-d=\s*-f\d|cut\s+-c\b|tr\s+-d\s*['\"]?=|wc\s+-[lcmw]|"
    r"awk[^;|]*length\(|grep\s+-[a-zA-Z]*[cq][a-zA-Z]*\b|split\(['\"]=['\"]\)\[0\]|"
    r"\blen\(|\.keys\(|getsize|\bstat\("
)
_TO_DEVNULL_RE = re.compile(r"(?:1?>|>&)\s*/dev/null")
_REDIRECT_RE = re.compile(r"(?<![0-9<>])>>?\s*([^\s;|&()]+)")
_ASSIGN_RE = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=")


def _secret_findings(name: str, args: list[str], tokens: list[str], stmt: str,
                     capture: bool = False) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    # writing: only a redirect or tee whose goal is the secret file itself.
    for m in _REDIRECT_RE.finditer(stmt):
        target = m.group(1).strip("\"'")
        sec = _secret_path(target)
        if sec:
            out.append(("secret", f"{sec} is a secret file and is the target of this redirect. "
                                  "Write to another path."))
    if name == "tee":
        for a in args:
            sec = _secret_path(a)
            if sec:
                out.append(("secret", f"{sec} is a secret file and is the target of tee. Write to another path."))

    # sending the file away
    if name in _SECRET_SENDERS:
        for a in args:
            cand = a.split("=", 1)[1] if "=" in a else a
            cand = cand.lstrip("@")
            sec = _secret_path(cand)
            if sec:
                out.append(("secret", f"{sec} is a secret file and this command sends it away. "
                                      "Keep the value in the process (a script that calls the API) instead."))
                break

    # printing content to the transcript (a masking filter on the line makes it safe)
    if name in _READERS or name in _GREP_LIKE:
        if name in _READERS and not _reader_prints_content(tokens, name):
            return out
        if name in _GREP_LIKE and not _reader_prints_content(tokens, name):
            return out
        secrets = [a for a in args if not a.startswith("-") and _secret_path(a)]
        if not secrets:
            return out
        if capture or _ASSIGN_RE.match(stmt) or _MASK_RE.search(stmt):
            # reading a value into a variable prints nothing
            return out
        if _TO_DEVNULL_RE.search(stmt):
            # stdout goes to /dev/null: the transcript sees the exit code only
            return out
        sec = _secret_path(secrets[0])
        out.append(("secret", f"printing {sec} would put a secret in the transcript. Read one value into a "
                              "variable (K=$(grep ...)) or list the key names only (cut -d= -f1, "
                              "grep -o '^[A-Z_]*')."))
    return out


# ── shell command string ─────────────────────────────────────────────────
def _shell_findings(cmd: str, depth: int = 0, cwd: str = "", capture: bool = False) -> list[tuple[str, str]]:
    if depth > 4:
        return []
    findings: list[tuple[str, str]] = []
    cmd, bodies = _strip_heredoc_bodies(cmd)

    for consumer, body in bodies:
        head = posixpath.basename(_command_word(consumer))
        if head in _INTERPRETERS:
            findings += _shell_findings(body, depth + 1, cwd)
        elif head in _PYTHON:
            findings += _code_findings(body, depth + 1)

    line_masked = bool(_MASK_RE.search(cmd))
    for stmt in _split_statements(cmd):
        toks = _tokens(stmt)
        head, args = _unwrap(toks)
        name = posixpath.basename(head)
        # cd changes what a relative delete refers to, for the rest of the line
        if name == "cd":
            target = next((a for a in args if not a.startswith("-")), "")
            cwd = _norm_path(target) if target.startswith("/") else (cwd or "")
            continue
        # an interpreter with -c runs its payload as a script
        if name in _INTERPRETERS and "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                findings += _shell_findings(args[idx + 1], depth + 1, cwd)
            continue
        if name in _PYTHON and "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                findings += _code_findings(args[idx + 1], depth + 1)
            continue
        findings += _statement_findings(toks, stmt, cwd, depth, capture or line_masked)
    return findings


# ── execute_code: python source ──────────────────────────────────────────
def _code_findings(code: str, depth: int = 0) -> list[tuple[str, str]]:
    if depth > 4:
        return []
    out: list[tuple[str, str]] = []

    for m in re.finditer(r"rmtree\s*\(([^)]*)\)", code):
        arg = m.group(1).split(",")[0].strip()
        lits = re.findall(r"['\"]([^'\"]+)['\"]", arg)
        cand = lits[0] if lits else arg.strip("'\"")
        if cand:
            out += _check_delete_targets([cand])
    for m in re.finditer(r"(?:os\s*\.\s*(?:remove|unlink)|Path\([^)]*\)\s*\.\s*unlink)\s*\(([^)]*)\)", code):
        lits = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
        for lit in lits:
            if _live_db(lit):
                out += _check_delete_targets([lit])

    out += _embedded_shell(code, depth)

    # printing a secret file's content to the transcript
    for line in code.splitlines():
        if not any(tok in line for tok in ("print", "stdout", "requests", "post(", "put(", "urlopen", "send(")):
            continue
        if not any(tok in line for tok in ("open(", "read_text", "readlines", ".read(")):
            continue
        if _MASK_RE.search(line) or re.search(r"[!=]=", line):
            continue
        for lit in re.findall(r"['\"]([^'\"]+)['\"]", line):
            sec = _secret_path(lit)
            if sec:
                out.append(("secret", f"this line prints the content of {sec} into the transcript. "
                                      "Read the value you need and print its length or a name instead."))
    return out


def _str_literals(expr: str) -> list[str]:
    """String literals in an expression, the way Python reads them.

    ast.literal_eval on the whole expression first (os.system("bash -c 'rm -rf /x'")
    must yield ONE string, not a quote-terminated fragment), then a per-literal
    fallback for an expression that also holds names or calls.
    """
    try:
        import ast
        val = ast.literal_eval(expr.strip())
        if isinstance(val, str):
            return [val]
    except Exception:  # noqa: BLE001
        pass
    out = []
    try:
        import ast
        for node in ast.walk(ast.parse(expr, mode="eval")):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.append(node.value)
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    return re.findall(r"['\"]([^'\"]+)['\"]", expr)


def _argv_from(inner: str) -> list[str]:
    """The argv list of a subprocess call, or [] when it cannot be parsed.

    ast.literal_eval keeps an interpreter payload's own quoting intact: a
    literal_eval'd ["bash","-c","grep ... | sed 's/=.*/=set/'"] is one string
    with its quotes, which the shell rules then read the same way a shell would.
    """
    m = re.search(r"\[[^\]]*\]", inner, re.S)
    if not m:
        return []
    try:
        import ast
        val = ast.literal_eval(m.group(0))
    except Exception:  # noqa: BLE001
        return []
    if isinstance(val, (list, tuple)) and all(isinstance(x, str) for x in val):
        return list(val)
    return []


def _embedded_shell(code: str, depth: int) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"os\s*\.\s*(?:system|popen)\s*\(([^)]*)\)", code):
        # literal_eval keeps a payload's own quoting: `bash -c 'rm -rf /x'` is
        # one string, not a quote-terminated fragment
        lits = _str_literals(m.group(1))
        if lits:
            out += _hardline_shell("\n".join(lits))
            out += _shell_findings("\n".join(lits), depth + 1)
    for m in re.finditer(r"subprocess\s*\.\s*(?:run|call|Popen|check_output|check_call)\s*\(([^)]*)\)", code):
        inner = m.group(1)
        lits = re.findall(r"['\"]([^'\"]+)['\"]", inner)
        if not lits:
            continue
        if "shell=True" in inner:
            out += _hardline_shell(lits[0])
            out += _shell_findings(lits[0], depth + 1)
        else:
            argv = _argv_from(inner)
            if argv:
                out += _shell_findings(" ".join(shlex.quote(x) for x in argv), depth + 1)
            else:
                out += _shell_findings(" ".join(shlex.quote(x) for x in lits), depth + 1)
    for m in re.finditer(r"(?:hermes_tools\s*\.\s*)?terminal\s*\(([^)]*)\)", code):
        lits = _str_literals(m.group(1))
        if lits:
            out += _hardline_shell(lits[0])
            out += _shell_findings(lits[0], depth + 1)
    return out


# ── hardline shapes for shell text inside execute_code ───────────────────
_CMDPOS = r"(?:^|\n|;|&&|\|\||\||\$\()"
_RL = r"(?:\s|$|[)`;|&])"
_SYSTEM_DIRS = r"/home|/root|/etc|/usr|/var|/bin|/sbin|/boot|/lib"


def _hardline_shell(cmd: str) -> list[tuple[str, str]]:
    """Hermes' hardline floor never looks inside execute_code, so the same
    shapes (tools/approval.py HARDLINE_PATTERNS) are checked here on the shell
    text a script would run."""
    shapes = (
        _CMDPOS + r"\s*rm\s+(-[^\s]*\s+)*['\"]?(?:/(?:(?:\.\.?)?/)*(?:\.\.?)?\**|/ \*|(?:" + _SYSTEM_DIRS + r")|(?:" + _SYSTEM_DIRS + r")/\*|~|\$\{?HOME\}?)(?:/)?(?P<tail>[\"'])?(?=[\s)`;|&]|$)",
        r"\bmkfs(\.[a-z0-9]+)?\b",
        r"\bdd\b[^\n]*\bof=/dev/(sd|nvme|hd|mmcblk|vd|xvd)[a-z0-9]*",
        r">\s*/dev/(sd|nvme|hd|mmcblk|vd|xvd)[a-z0-9]*",
        r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
        r"\bkill\s+(-[^\s]+\s+)*-1\b",
        _CMDPOS + r"\s*(shutdown|reboot|halt|poweroff)\b",
        _CMDPOS + r"\s*init\s+[06]\b",
        _CMDPOS + r"\s*systemctl\s+(poweroff|reboot|halt|kexec)\b",
    )
    for pat in shapes:
        try:
            if re.search(pat, cmd, re.IGNORECASE | re.MULTILINE):
                return [("hardline", "this shape is on Hermes' hardline list (root or system wipe, raw disk write, "
                                     "shutdown) and is never run. Scope the command to the files you mean.")]
        except re.error:
            continue
    return []


# ── hook ─────────────────────────────────────────────────────────────────
def _hook(*, tool_name: str = "", args=None, **_) -> dict | None:
    if not isinstance(args, dict):
        return None
    if tool_name == "terminal":
        text = args.get("command")
        shell = True
    elif tool_name == "execute_code":
        text = args.get("code") or args.get("command")
        shell = False
    else:
        return None
    if not isinstance(text, str) or not text.strip():
        return None

    try:
        findings: list[tuple[str, str]] = []
        if shell:
            findings = _shell_findings(text)
        else:
            findings = _code_findings(text)
        if findings:
            rule, message = findings[0]
            return {"action": "block", "message": f"jev-gate/block [{rule}]: {message}"}
    except Exception as exc:  # noqa: BLE001 - the hook must never crash a turn
        logger.warning("jev-gate: rule evaluation failed: %s", exc)
        low = text.lower()
        if (re.search(r"\brm\b", low) or "rmtree" in low or "push" in low
                or any(s in low for s in (".env", "/run/secrets", ".ssh/", "/etc/shadow", "sops/age"))):
            return {
                "action": "block",
                "message": "jev-gate/block [error]: the rule check itself failed on text that mentions a delete, "
                           "a push or a secret; retry with a simpler command.",
            }
    logger.info("jev-gate: allow")
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _hook)
    logger.info("jev-gate: active (fixed rules: delete, secret, force push)")


__all__ = ["_hook"]
