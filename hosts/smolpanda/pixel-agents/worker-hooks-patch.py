import re
import sys

# Wire the pixel-agents hook bridge into a worker profile's config.yaml.
#
# Same constraint as jev-gate's worker-patch.py: these files are CLI-owned, so
# a yaml round-trip (safe_dump) would reorder every key and destroy the layout.
# Targeted text edit, and only written when something actually changed — an
# unconditional write bumps the mtime, and config.yaml is a restartTrigger, so
# every rebuild would restart the worker gateways for nothing.
#
# The block is delimited by sentinel comments so a bridge path change (new
# store hash on every flake edit) replaces the old block instead of stacking a
# second one.

BRIDGE = sys.argv[1]
EVENTS = [
    "on_session_start",
    "on_session_end",
    "on_session_finalize",
    "pre_llm_call",
    "post_llm_call",
    "pre_tool_call",
    "post_tool_call",
    "subagent_start",
    "subagent_stop",
]

BEGIN = "# >>> pixel-agents hooks (flake-owned, do not edit) >>>"
END = "# <<< pixel-agents hooks <<<"

lines = [BEGIN, "hooks:"]
for ev in EVENTS:
    lines.append(f"  {ev}:")
    lines.append(f"    - command: {BRIDGE}")
    lines.append("      timeout: 2")
lines.append("hooks_auto_accept: true")
lines.append(END)
block = "\n".join(lines)

for prof in ("atlas", "dossier", "nix", "eris", "janus", "pandr"):
    path = f"/var/lib/hermes/.hermes/profiles/{prof}/config.yaml"
    try:
        with open(path) as f:
            text = f.read()
    except OSError as e:
        print(f"{prof}: SKIP ({e})")
        continue

    changed = []

    # Drop any previous managed block (sentinel-bounded), then append the fresh
    # one. Appending at EOF keeps top-level key order stable for everything the
    # CLI wrote.
    new = re.sub(
        re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?",
        "",
        text,
        flags=re.S,
    )
    if new != text:
        text = new
        changed.append("replaced hooks block")

    text = text.rstrip("\n") + "\n" + block + "\n"
    changed.append("hooks block written")

    if changed:
        with open(path, "w") as f:
            f.write(text)
    print(f"{prof}: {changed if changed else 'already wired'}")

sys.exit(0)
