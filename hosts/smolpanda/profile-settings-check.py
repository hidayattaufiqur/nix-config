#!/usr/bin/env python3
"""Check one profile's real files against the settings JSON, and ask Hermes itself.

Two questions, one script because both need PyYAML and the agent's package:

  1. does the real `config.yaml` carry what the settings JSON declares? (parsed YAML,
     so a wrapped prompt or a numeric channel id compares equal to the declared one)
     plus the extra skills dir the switch also wrote into that same file.
  2. what does Hermes' own `load_gateway_config()` resolve for this profile? The
     thread policy must be `none` and the group policy `daily` at hour 3.

Run by the post-switch check through the agent's own python
(`hermes-agent-.../bin/python3`), because the system python3 has no PyYAML and no
gateway package. Prints one line per failure and exits 1; prints a single OK line
and exits 0 when both hold. Never prints a channel id or a prompt.

Usage:
  profile-settings-check.py <profile-dir> <settings.json> <gateway.json> <skills-dir>
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml


def fail(msg: str) -> int:
    print(f"FAIL {msg}")
    return 1


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print("usage: profile-settings-check.py <profile-dir> <settings.json> "
              "<gateway.json> <skills-dir>", file=sys.stderr)
        return 2
    prof = Path(argv[1])
    settings = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
    gateway = json.loads(Path(argv[3]).read_text(encoding="utf-8"))
    skills_dir = argv[4]

    cfg = prof / "config.yaml"
    if not cfg.exists():
        return fail("profile-settings: config.yaml missing")
    doc = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}

    problems: list[str] = []
    disc = doc.get("discord") or {}
    ids = {str(v) for v in settings.get("discord", {}).get("free_response_channels", [])}
    have_ids = {str(v) for v in (disc.get("free_response_channels") or [])}
    if not ids <= have_ids:
        problems.append("discord.free_response_channels missing an entry")

    prompts = {str(k): str(v).strip() for k, v in
               (settings.get("discord", {}).get("channel_prompts", {}) or {}).items()}
    have_prompts = {str(k): str(v).strip() for k, v in (disc.get("channel_prompts") or {}).items()}
    if any(have_prompts.get(k) != v for k, v in prompts.items()):
        problems.append("discord.channel_prompts missing an entry")

    reset = settings.get("session_reset")
    if reset is not None:
        got = doc.get("session_reset")
        if not isinstance(got, dict) or any(got.get(k) != v for k, v in reset.items()):
            problems.append("session_reset differs from the settings JSON")

    # The extra skills dir rides the same file: presence is the assertion, and the
    # parsed list is what decides, not a grep.
    ext = {str(v) for v in ((doc.get("skills") or {}).get("external_dirs") or [])}
    if skills_dir not in ext:
        problems.append("skills.external_dirs missing the extra entry")

    gwp = prof / "gateway.json"
    if not gwp.exists():
        problems.append("gateway.json missing")
    elif json.loads(gwp.read_text(encoding="utf-8")) != gateway:
        problems.append("gateway.json differs from the gateway JSON")

    # Ask Hermes what it resolves. HERMES_HOME must point at THIS profile.
    os.environ["HERMES_HOME"] = str(prof)
    os.environ.setdefault("HOME", "/home/smolpanda")
    try:
        from gateway.config import load_gateway_config
        gc = load_gateway_config()
        thread = gc.get_reset_policy(session_type="thread")
        group = gc.get_reset_policy(session_type="group")
        if thread.mode != "none":
            problems.append("gateway config: thread reset is not none")
        if group.mode != "daily" or group.at_hour != 3:
            problems.append("gateway config: group reset is not daily at 3")
    except Exception as e:  # noqa: BLE001
        problems.append(f"gateway config could not be loaded ({type(e).__name__})")

    if problems:
        for p in problems:
            print(f"FAIL {p}")
        return 1
    print("OK   profile-settings: parsed config matches the JSON; thread none, group daily at 3")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
