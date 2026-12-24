#!/usr/bin/env python3
"""Apply one profile's declared settings and gateway defaults to its own files.

A worker profile's `config.yaml` is CLI-owned, so Nix cannot declare it: the merge
never writes it. The values to add live as JSON next to the harness source (one file
per profile, in the enigma input), and this script puts them into that profile's
copy. Same shape as `dossier-vision.py` / `add-external-skill-dir.py`: a TEXT edit,
not a yaml round-trip, because a round-trip reorders every key and produces a diff
nobody can review.

Idempotence is decided on the PARSED yaml, not on the text: the CLI writes channel
ids as numbers and wraps long prompts over several lines, so the bytes legitimately
differ from what this script would write while the meaning is already right.

Two files, two treatments:
  * `config.yaml`  - text insert for each missing piece, then a re-parse that must
                     show the wanted structure before the file is written.
  * `gateway.json` - the one key config.yaml has no place for (Hermes 0.20.1 reads
                     `reset_by_type` from gateway.json only). Copied verbatim. If a
                     file of that name is already there and differs, this REFUSES and
                     names only the keys that differ.

Exit 0 = present or already correct; 1 = could not apply (the reason names the
profile and the setting, never an id, a prompt or a skill name), 2 = usage.

Runs as root from the activation script, so the file it creates for the gateway is
handed to the profile's owner with mode 0600.
"""
from __future__ import annotations

import json
import os
import pwd
import sys
from pathlib import Path

import yaml

OWNER = "smolpanda"
GROUP = "users"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def find_block(lines: list[str], name: str, indent: int) -> tuple[int, int] | None:
    """(start, end) of `<indent><name>:` and its children, end exclusive."""
    want = f"{' ' * indent}{name}:"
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
        if indent_of(raw) <= indent:
            break
        i += 1
    return start, i


def last_content_line(lines: list[str], start: int, end: int) -> int:
    """Index of the last non-blank line inside lines[start:end]."""
    i = end - 1
    while i > start and not lines[i].strip():
        i -= 1
    return i


def yaml_scalar(value: str) -> str:
    """Single-quoted scalar: doubles embedded quotes, keeps everything else literal."""
    return "'" + value.replace("'", "''") + "'"


def as_id(value) -> str:
    return str(value).strip()


def id_is_numeric(text: str) -> bool:
    return text.isdigit()


# ── the three settings ─────────────────────────────────────────────────────────


def frc_wanted(settings: dict) -> list[str]:
    return [as_id(v) for v in settings.get("discord", {}).get("free_response_channels", [])]


def prompts_wanted(settings: dict) -> dict[str, str]:
    return {as_id(k): str(v) for k, v in settings.get("discord", {}).get("channel_prompts", {}).items()}


def reset_wanted(settings: dict) -> dict | None:
    sr = settings.get("session_reset")
    return sr if isinstance(sr, dict) else None


def frc_present(doc: dict, ids: list[str]) -> bool:
    have = {as_id(v) for v in (doc.get("discord") or {}).get("free_response_channels", []) or []}
    return all(i in have for i in ids)


def prompts_present(doc: dict, want: dict[str, str]) -> bool:
    """A prompt is present when the PARSED text matches after trimming.

    The CLI wraps a long prompt over several lines and can leave a trailing newline;
    YAML folds the wrap back into spaces, so the only difference is trailing
    whitespace. Rewriting the file over that would be a diff with no meaning.
    """
    have = {as_id(k): v for k, v in ((doc.get("discord") or {}).get("channel_prompts", {}) or {}).items()}
    return all(str(have.get(k, "")).strip() == v.strip() for k, v in want.items())


def reset_present(doc: dict, want: dict | None) -> bool:
    if want is None:
        return True
    sr = doc.get("session_reset")
    if not isinstance(sr, dict):
        return False
    return all(sr.get(k) == v for k, v in want.items())


# ── text edits ──────────────────────────────────────────────────────────────────


def add_frc(lines: list[str], ids: list[str]) -> list[str]:
    """Append ids to discord.free_response_channels in the form its entries have."""
    span = find_block(lines, "discord", 0)
    if span is None:
        raise LookupError("free_response_channels")
    d_start, end = span
    key_i = None
    for i in range(d_start + 1, end):
        stripped = lines[i].strip()
        if indent_of(lines[i]) > 0 and stripped.startswith("free_response_channels:"):
            key_i = i
            break
    pad = " " * (indent_of(lines[d_start]) + 2)
    if key_i is None:
        return lines[: d_start + 1] + [f"{pad}free_response_channels:"] + \
            [f"{pad}  - {i}" for i in ids] + lines[d_start + 1:]

    line = lines[key_i]
    inline = line.strip().split(":", 1)[1].strip()
    if inline.startswith("["):
        items = [x.strip() for x in inline.strip("[]").split(",") if x.strip()]
        new = items + [i for i in ids if i not in {as_id(x.strip("'\"")) for x in items}]
        lines[key_i] = f"{pad}free_response_channels: [{', '.join(new)}]"
        return lines

    # Only the plain block-list shape is edited here. A trailing comment or an
    # inline empty value is not that shape, so the file is left alone and the
    # re-read after the edit refuses the result instead of miswriting it.
    if line.strip() != "free_response_channels:":
        return lines

    kids: list[int] = []
    k = key_i + 1
    while k < end:
        raw = lines[k]
        if raw.strip().startswith("- ") and indent_of(raw) >= indent_of(lines[key_i]):
            # Indentless sequence entries (`- id` at the key's own indent) are the
            # other valid shape, so both are collected; a scalar under the same
            # key (an inline value) would already have been refused above.
            kids.append(k)
            k += 1
            continue
        if not raw.strip():
            k += 1
            continue
        if indent_of(raw) <= indent_of(lines[key_i]):
            break
        k += 1
    if kids:
        item_indent = indent_of(lines[kids[-1]])
        have = {as_id(lines[j].strip()[2:].strip("'\"")) for j in kids}
        add = [f"{' ' * item_indent}- {i}" for i in ids if i not in have]
        at = last_content_line(lines, key_i, k) + 1
        return lines[:at] + add + lines[at:]
    item_indent = indent_of(lines[key_i]) + 2
    add = [f"{' ' * item_indent}- {i}" for i in ids]
    return lines[: key_i + 1] + add + lines[key_i + 1:]


def last_block_end(lines: list[str], key_i: int) -> int:
    """First line after the block under lines[key_i] (blank lines skipped inside it)."""
    k = key_i + 1
    while k < len(lines):
        raw = lines[k]
        if not raw.strip():
            k += 1
            continue
        if indent_of(raw) <= indent_of(lines[key_i]):
            break
        k += 1
    return k


def mapping_entry_span(lines: list[str], key_i: int, key: str) -> tuple[int, int] | None:
    """(start, end) of `key:` inside the mapping at lines[key_i], or None.

    A mapping entry may be a single line or continue on more-indented lines, so the
    span is what gets replaced, never one line.
    """
    base = indent_of(lines[key_i]) + 2
    for i in range(key_i + 1, len(lines)):
        raw = lines[i]
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        if indent_of(raw) < base:
            break
        if indent_of(raw) != base or ":" not in raw:
            continue
        head = raw.strip().split(":", 1)[0].strip().strip("'\"")
        if as_id(head) != key:
            continue
        j = i + 1
        while j < len(lines):
            nxt = lines[j]
            if nxt.strip() and indent_of(nxt) <= base:
                break
            if not nxt.strip() and j + 1 < len(lines) and indent_of(lines[j + 1]) > base:
                j += 1
                continue
            if not nxt.strip():
                break
            j += 1
        return i, j
    return None


def add_prompts(lines: list[str], want: dict[str, str]) -> list[str]:
    d = find_block(lines, "discord", 0)
    if d is None:
        raise LookupError("channel_prompts")
    d_start, d_end = d
    key_i = None
    for i in range(d_start + 1, d_end):
        if indent_of(lines[i]) > 0 and lines[i].strip().startswith("channel_prompts:"):
            key_i = i
            break
    pad = " " * (indent_of(lines[d_start]) + 2)
    if key_i is None:
        add = [f"{pad}channel_prompts:"] + \
            [f"{pad}  {yaml_scalar(k)}: {yaml_scalar(v)}" for k, v in want.items()]
        return lines[: d_start + 1] + add + lines[d_start + 1:]

    # `channel_prompts: {}` is what the CLI writes when the mapping is emptied. An
    # inline empty mapping cannot take children under it, so it becomes the block
    # form first (janus N3).
    inline_head = lines[key_i].strip().split(":", 1)[1].strip()
    if inline_head in ("{}", "{ }"):
        lines[key_i] = f"{pad}channel_prompts:"

    entry_indent = " " * (indent_of(lines[key_i]) + 2)
    for k, v in want.items():
        span = mapping_entry_span(lines, key_i, k)
        if span is None:
            continue
        start, end = span
        have = yaml.safe_load("\n".join(lines[start:end]).replace("", "")) or {}
        if isinstance(have, dict):
            got_key = as_id(next(iter(have), ""))
            got_val = have.get(next(iter(have)))
            if got_key == k and str(got_val).strip() == v.strip():
                continue
        lines[start:end] = [f"{entry_indent}{yaml_scalar(k)}: {yaml_scalar(v)}"]

    have_doc = yaml.safe_load("\n".join(lines)) or {}
    have = {as_id(kk): vv for kk, vv in
            (((have_doc.get("discord") or {}).get("channel_prompts")) or {}).items()}
    missing = [k for k, v in want.items() if str(have.get(k, "")).strip() != v.strip()]
    if not missing:
        return lines
    add = [f"{entry_indent}{yaml_scalar(k)}: {yaml_scalar(want[k])}" for k in missing]
    at = last_content_line(lines, key_i, last_block_end(lines, key_i)) + 1
    return lines[:at] + add + lines[at:]


def set_session_reset(lines: list[str], want: dict) -> list[str]:
    blk = find_block(lines, "session_reset", 0)
    if blk is None:
        out = list(lines)
        if out and out[-1].strip():
            out.append("")
        out.append("session_reset:")
        for k, v in want.items():
            out.append(f"  {k}: {json.dumps(v) if isinstance(v, bool) else v}")
        return out
    start, end = blk
    for k, v in want.items():
        span = mapping_entry_span(lines, start, k)
        pad = " " * (indent_of(lines[start]) + 2)
        if span is not None:
            lines[span[0]:span[1]] = [f"{pad}{k}: {v}"]
        else:
            end = last_block_end(lines, start)
            lines.insert(last_content_line(lines, start, end) + 1, f"{pad}{k}: {v}")
    return lines


# ── gateway.json ────────────────────────────────────────────────────────────────


def apply_gateway_json(dest: Path, gateway: dict, profile: str) -> tuple[bool, str]:
    if dest.exists():
        try:
            have = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:
            return False, "gateway.json: exists and is not readable JSON"
        if have == gateway:
            return True, "gateway.json: already correct"
        keys = sorted(set(have) | set(gateway))
        diff = [k for k in keys if have.get(k) != gateway.get(k)]
        return False, "gateway.json: exists with different keys: " + ", ".join(diff or ["(values)"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(gateway, indent=2) + "\n", encoding="utf-8")
    try:
        ent = pwd.getpwnam(OWNER)
        os.chown(dest, ent.pw_uid, ent.pw_gid)
    except (KeyError, PermissionError):
        pass
    dest.chmod(0o600)
    return True, "gateway.json: written"


# ── main ────────────────────────────────────────────────────────────────────────


def main(argv: list[str]) -> int:
    if len(argv) < 6:
        print(f"usage: {argv[0]} <profile> <config.yaml> <settings.json> <gateway.json> <dest gateway.json>",
              file=sys.stderr)
        return 2
    profile = argv[1]
    cfg = Path(argv[2])
    settings_p = Path(argv[3])
    gateway_p = Path(argv[4])
    dest_gw = Path(argv[5])

    try:
        settings = json.loads(settings_p.read_text(encoding="utf-8"))
        gateway = json.loads(gateway_p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"profile-settings: {profile}: cannot read the settings json: {type(e).__name__}",
              file=sys.stderr)
        return 1

    if not cfg.exists():
        print(f"profile-settings: {profile}: config.yaml missing", file=sys.stderr)
        return 1

    text = cfg.read_text(encoding="utf-8")
    try:
        doc = yaml.safe_load(text) or {}
    except Exception as e:
        print(f"profile-settings: {profile}: config.yaml is not valid yaml: {type(e).__name__}",
              file=sys.stderr)
        return 1
    if not isinstance(doc, dict) or not isinstance(doc.get("discord"), dict):
        print(f"profile-settings: {profile}: setting=discord: no discord block in config.yaml",
              file=sys.stderr)
        return 1

    ids = frc_wanted(settings)
    prompts = prompts_wanted(settings)
    reset = reset_wanted(settings)

    # ORDER MATTERS: check the config edit BEFORE touching gateway.json. A profile
    # whose config cannot take the settings must be left exactly as it was, not with
    # half of the pair written (found by test4: the gateway file was written, then
    # the config edit refused, so a failed activation left a file behind).
    if not (frc_present(doc, ids) and prompts_present(doc, prompts) and reset_present(doc, reset)):
        lines = text.splitlines()
        # Any parse error inside the edit is reported as ONE line naming the profile
        # and the setting, exit 1, file unchanged. A traceback can quote a channel id
        # from the YAML error context, so it never escapes this block (janus N4).
        try:
            if not frc_present(doc, ids):
                lines = add_frc(lines, ids)
            if not prompts_present(doc, prompts):
                lines = add_prompts(lines, prompts)
            if not reset_present(doc, reset):
                lines = set_session_reset(lines, reset or {})
        except LookupError as e:
            print(f"profile-settings: {profile}: setting=discord.{e}: block not found",
                  file=sys.stderr)
            return 1
        except Exception as e:
            print(f"profile-settings: {profile}: setting=discord/session_reset: edit "
                  f"parse failed ({type(e).__name__}) — file left unchanged", file=sys.stderr)
            return 1
        new_text = "\n".join(lines) + "\n"
        try:
            new_doc = yaml.safe_load(new_text) or {}
        except Exception as e:
            print(f"profile-settings: {profile}: setting=discord/session_reset: edited text is "
                  f"not valid yaml ({type(e).__name__}) — file left unchanged", file=sys.stderr)
            return 1
        if not (frc_present(new_doc, ids) and prompts_present(new_doc, prompts)
                and reset_present(new_doc, reset)):
            print(f"profile-settings: {profile}: setting=discord/session_reset: edited text "
                  f"does not read back as wanted — file left unchanged", file=sys.stderr)
            return 1
    else:
        new_text = None

    # The gateway defaults are the LAST write, so a refusal above cannot leave one.
    ok, msg = apply_gateway_json(dest_gw, gateway, profile)
    if not ok:
        print(f"profile-settings: {profile}: setting=gateway.json: {msg}", file=sys.stderr)
        return 1
    print(f"profile-settings: {profile}: {msg}")

    if new_text is None:
        print(f"profile-settings: {profile}: already set (discord.free_response_channels, "
              f"discord.channel_prompts, session_reset) — unchanged")
        return 0
    cfg.write_text(new_text, encoding="utf-8")
    print(f"profile-settings: {profile}: set discord.free_response_channels, "
          f"discord.channel_prompts, session_reset")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
