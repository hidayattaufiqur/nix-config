#!/usr/bin/env python3
"""Retire GitHub Copilot from a worker profile's config.yaml.

The org disabled the Copilot seat on 2026-12-01 (probe: copilot_internal/user
-> plan=individual, access_type_sku=no_access). A profile still pinned to
copilot is the worst possible state: it looks configured, and every turn walks
the fallback chain instead of failing loudly.

Worker profile config.yaml files are CLI-owned, so this is a TARGETED TEXT edit,
not a yaml round-trip (a round-trip reorders every key in the file and generates
a diff nobody can review). Idempotent: a profile with no copilot left reports
"already retired" and the file is not rewritten.

Rewrites:
  model.provider      copilot  -> 9router
  model.default       gpt-6-luna | gpt-5.6-luna -> hermes-agent
  auxiliary.vision    copilot/gpt-5.6-luna -> 9router/ocg/muse-spark-1.3-contributor

Why hermes-agent for the primary: it is the 9router Combo alias the whole host
already routes through, so atlas inherits the same ten-leg failover the default
profile has. Why muse-spark-1.3-contributor for vision: it is the pin the
default profile moved to on 2026-11-15 when CommandCode credits hit zero.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

VISION_MODEL = "ocg/muse-spark-1.3-contributor"

# A copilot PIN, not the word "copilot". The profile also names an MCP server
# `fno_dev_copilot`, which is unrelated and must not trip the guard.
PIN = re.compile(r"^\s*(provider:\s*copilot|model:\s*gpt-[0-9.]*-?(luna|sol|terra))\s*$",
                 re.MULTILINE)

# (old, new) applied in order. Indentation is load-bearing: "  default:" only
# matches the top-level model block, never a provider's "    default_model:".
# Both key orderings are carried — the CLI does not guarantee default-before-
# provider, and the 2026-12-01 atlas file had default first.
REWRITES = (
    # model: block
    ("  default: gpt-6-luna\n  provider: copilot\n",
     "  default: hermes-agent\n  provider: 9router\n"),
    ("  default: gpt-5.6-luna\n  provider: copilot\n",
     "  default: hermes-agent\n  provider: 9router\n"),
    ("  provider: copilot\n  default: gpt-6-luna\n",
     "  provider: 9router\n  default: hermes-agent\n"),
    ("  provider: copilot\n  default: gpt-5.6-luna\n",
     "  provider: 9router\n  default: hermes-agent\n"),
    # auxiliary.vision block
    ("    provider: copilot\n    model: gpt-5.6-luna\n",
     f"    provider: 9router\n    model: {VISION_MODEL}\n"),
    ("    provider: copilot\n    model: gpt-6-luna\n",
     f"    provider: 9router\n    model: {VISION_MODEL}\n"),
    ("    model: gpt-5.6-luna\n    provider: copilot\n",
     f"    model: {VISION_MODEL}\n    provider: 9router\n"),
)


def retire(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"{path}: unreadable ({exc})"
    if not PIN.search(text):
        return f"{path}: already retired"

    new = text
    for old, rep in REWRITES:
        new = new.replace(old, rep)

    still = PIN.findall(new)
    if still:
        # Never leave a half-migrated file: an unmapped copilot pin is exactly
        # the silent-fallback state this script exists to remove.
        return f"{path}: STILL PINS copilot after rewrite ({still}) -- inspect by hand"
    path.write_text(new, encoding="utf-8")
    return f"{path}: copilot retired"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    bad = 0
    for arg in argv:
        msg = retire(Path(arg))
        print(msg)
        bad += "STILL PINS" in msg
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
