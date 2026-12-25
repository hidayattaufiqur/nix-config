#!/usr/bin/env python3
"""Set a profile's `auxiliary.vision` pin to the values Nix holds for it.

The default profile gets `auxiliary.vision` from Nix (`services.hermes-agent.settings`
-> `auxiliary.vision = auxVision`), but a worker's `config.yaml` is CLI-owned: the
merge never touches it, so every worker kept whichever pin its own file was last
written with — and the crew drifted apart. One profile was still on a retired
CommandCode model and every `vision_analyze` call returned 403; the others were on
older pins that no longer match the shared value.

The activation snippet runs this once per worker profile, naming the profile in
every message so a failure says which file was left on an old pin.

Targeted TEXT edit, not a yaml round-trip — same reason as retire-copilot.py,
pin-plugins.py and add-external-skill-dir.py: a round-trip reorders every key and
produces a diff nobody can review. The block is two scalar keys under
`auxiliary: vision:`, which a line scan reads exactly.

Provider and model are passed in from `auxVision` in Nix, so there is ONE place to
change the pin and the patcher never carries a model id of its own.

Idempotent: when the file already carries the wanted provider and model, it is not
rewritten. Exit 0 when set or already correct; 1 when it could not set the pair (no
`auxiliary:` block, no `vision:` block, or a shape this does not understand), so a
silent no-op cannot pass as success.
"""
from __future__ import annotations

import sys
from pathlib import Path

TOP = "auxiliary"
SUB = "vision"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def find_block(lines: list[str], name: str, parent_indent: int) -> tuple[int, int] | None:
    """(start, end) of `<parent_indent spaces><name>:` and its children, end exclusive."""
    want = f"{' ' * parent_indent}{name}:"
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == want:
            start = i
            break
    if start is None:
        return None
    i = start + 1
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if indent_of(raw) <= parent_indent:
            break
        i += 1
    return start, i


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print(f"usage: {argv[0]} <config.yaml> <profile> <provider> <model>", file=sys.stderr)
        return 2
    path, profile, provider, model = Path(argv[1]), argv[2], argv[3], argv[4]
    if not path.exists():
        print(f"worker-vision: {profile}: {path} missing — cannot set {TOP}.{SUB}", file=sys.stderr)
        return 1

    lines = path.read_text(encoding="utf-8").splitlines()
    top = find_block(lines, TOP, 0)
    if top is None:
        print(f"worker-vision: {profile}: no top-level `{TOP}:` block in {path} — refusing "
              f"to append one blind", file=sys.stderr)
        return 1
    t_start, t_end = top
    sub = find_block(lines[t_start:t_end], SUB, indent_of(lines[t_start]) + 2)
    if sub is None:
        print(f"worker-vision: {profile}: no `{TOP}.{SUB}` block in {path} — refusing to "
              f"add one blind", file=sys.stderr)
        return 1
    # Sub-block indices are relative to the slice.
    s_start = t_start + sub[0]
    s_end = t_start + sub[1]

    block = lines[s_start:s_end]
    got_p = got_m = None
    idx_p = idx_m = None
    for j, line in enumerate(block):
        stripped = line.strip()
        if stripped.startswith("provider:"):
            got_p, idx_p = stripped.split(":", 1)[1].strip().strip("'\""), j
        elif stripped.startswith("model:"):
            got_m, idx_m = stripped.split(":", 1)[1].strip().strip("'\""), j

    if (got_p, got_m) == (provider, model):
        print(f"worker-vision: {profile} already set ({TOP}.{SUB} -> {provider}/{model}) — unchanged")
        return 0

    if not provider or not model:
        print(f"worker-vision: {profile}: provider and model must both be given",
              file=sys.stderr)
        return 2
    if idx_p is None:
        print(f"worker-vision: {profile}: `{TOP}.{SUB}` block has no `provider:` line — "
              f"refusing to guess where it belongs", file=sys.stderr)
        return 1
    if idx_m is None:
        print(f"worker-vision: {profile}: `{TOP}.{SUB}` block has no `model:` line — "
              f"refusing to guess where it belongs", file=sys.stderr)
        return 1

    pad_p = " " * indent_of(block[idx_p])
    pad_m = " " * indent_of(block[idx_m])
    block[idx_p] = f"{pad_p}provider: {provider}"
    block[idx_m] = f"{pad_m}model: {model}"

    updated = lines[:s_start] + block + lines[s_end:]
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    # Read the file back and prove the pair landed rather than trusting the write.
    check = path.read_text(encoding="utf-8").splitlines()
    top2 = find_block(check, TOP, 0)
    sub2 = find_block(check[top2[0]:top2[1]], SUB, indent_of(check[top2[0]]) + 2) if top2 else None
    if top2 is None or sub2 is None:
        print(f"worker-vision: {profile}: wrote {path} but the {TOP}.{SUB} block is gone — "
              f"FAILED", file=sys.stderr)
        return 1
    block2 = check[top2[0] + sub2[0]:top2[0] + sub2[1]]
    found = {l.strip().split(":", 1)[0]: l.strip().split(":", 1)[1].strip() for l in block2
             if l.strip().startswith(("provider:", "model:"))}
    if found.get("provider") != provider or found.get("model") != model:
        print(f"worker-vision: {profile}: wrote {path} but read-back shows "
              f"provider={found.get('provider')} model={found.get('model')} — FAILED", file=sys.stderr)
        return 1

    print(f"worker-vision: {profile}: {TOP}.{SUB} set to {provider}/{model} "
          f"(was {got_p}/{got_m})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
