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
  auxiliary.vision    copilot/gpt-5.6-luna -> <provider>/<model> from argv

Why hermes-agent for the primary: it is the 9router Combo alias the whole host
already routes through, so atlas inherits the same ten-leg failover the default
profile has.

Why the vision pair is an ARGUMENT, not a constant: it comes from `auxVision` in
Nix, the same block that sets the default profile's `auxiliary.vision`. It used
to be a literal here, which is how this script kept writing a model that had
already been retired — the pin moved, the literal did not.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# A copilot PIN, not the word "copilot". The profile also names an MCP server
# `fno_dev_copilot`, which is unrelated and must not trip the guard.
PIN = re.compile(r"^\s*(provider:\s*copilot|model:\s*gpt-[0-9.]*-?(luna|sol|terra))\s*$",
                 re.MULTILINE)


def rewrites(vision_provider: str, vision_model: str) -> tuple[tuple[str, str], ...]:
    """(old, new) pairs applied in order.

    Indentation is load-bearing: "  default:" only matches the top-level model
    block, never a provider's "    default_model:". Both key orderings are carried
    — the CLI does not guarantee default-before-provider, and the 2026-12-01 atlas
    file had default first. The vision pair is built from the arguments, so the
    one place the pin is set stays `auxVision` in Nix.
    """
    return (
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
         f"    provider: {vision_provider}\n    model: {vision_model}\n"),
        ("    provider: copilot\n    model: gpt-6-luna\n",
         f"    provider: {vision_provider}\n    model: {vision_model}\n"),
        ("    model: gpt-5.6-luna\n    provider: copilot\n",
         f"    model: {vision_model}\n    provider: {vision_provider}\n"),
    )


def retire(path: Path, vision_provider: str, vision_model: str) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"{path}: unreadable ({exc})"
    if not PIN.search(text):
        return f"{path}: already retired"

    new = text
    for old, rep in rewrites(vision_provider, vision_model):
        new = new.replace(old, rep)

    still = PIN.findall(new)
    if still:
        # Never leave a half-migrated file: an unmapped copilot pin is exactly
        # the silent-fallback state this script exists to remove.
        return f"{path}: STILL PINS copilot after rewrite ({still}) -- inspect by hand"
    path.write_text(new, encoding="utf-8")
    return f"{path}: copilot retired"


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(f"usage: {argv[0]} <config.yaml> <vision-provider> <vision-model>",
              file=sys.stderr)
        return 2
    bad = 0
    for arg in argv[:1]:
        msg = retire(Path(arg), argv[1], argv[2])
        print(msg)
        bad += "STILL PINS" in msg
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
