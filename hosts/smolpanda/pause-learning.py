#!/usr/bin/env python3
"""Turn off unattended skill learning in worker profile configs.

Worker config.yaml files are CLI-owned, so this is a targeted text edit like
pin-plugins.py, not a yaml round-trip. Idempotent. Exits 1 if any profile could not be
set, because a silent miss leaves that worker rewriting its own skills.
"""
import re
import sys
from pathlib import Path

WANT = {"creation_nudge_interval": "0", "write_approval": "true"}


def pause(text: str) -> str | None:
    block = re.search(r"^skills:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", text, re.M)
    if block is None:
        return None
    indent = re.match(r"[ \t]*", block[1])[0] or "  "
    owned = re.compile(rf"^{indent}(?:{'|'.join(WANT)}):.*\n", re.M)
    lines = "".join(f"{indent}{key}: {value}\n" for key, value in WANT.items())
    return text[: block.start(1)] + lines + owned.sub("", block[1]) + text[block.end(1) :]


def main(paths: list[str]) -> int:
    failed = False
    for path in map(Path, paths):
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        paused = pause(text)
        if paused is None:
            print(f"pause-learning: no top-level `skills:` block in {path}", file=sys.stderr)
            failed = True
        elif paused == text:
            print(f"pause-learning: {path} already paused")
        else:
            path.write_text(paused, encoding="utf-8")
            print(f"pause-learning: {path} paused")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
