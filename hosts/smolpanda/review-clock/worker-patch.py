"""Adds review-clock to plugins.enabled of the worker profiles; their config.yaml is owned by the CLI."""
import re
import sys

PROFILES = ("eris", "janus", "nix", "pandr")
ROOT = sys.argv[1] if len(sys.argv) > 1 else "/var/lib/hermes/.hermes/profiles"


def patch(text: str) -> str:
    block = re.search(r"^plugins:\n(?:[ \t-].*\n?|\n)*", text, re.M)
    if not block:
        return text.rstrip("\n") + "\n\nplugins:\n  enabled:\n  - review-clock\n"
    old = block.group(0)
    if re.search(r"^\s*- review-clock\s*$", old, re.M):
        return text
    new, n = re.subn(r"^  enabled:[ \t]*(?:\[\])?[ \t]*$", "  enabled:\n  - review-clock", old, count=1, flags=re.M)
    if not n:
        if re.search(r"^  enabled:", old, re.M):
            raise ValueError("plugins.enabled has a form this patch does not know")
        new = old.replace("plugins:\n", "plugins:\n  enabled:\n  - review-clock\n", 1)
    return text.replace(old, new, 1)


if __name__ == "__main__":
    for prof in PROFILES:
        path = f"{ROOT}/{prof}/config.yaml"
        with open(path) as f:
            text = f.read()
        new = patch(text)
        if new != text:
            with open(path, "w") as f:
                f.write(new)
        print(f"{prof}: {'review-clock enabled' if new != text else 'already enabled'}")
