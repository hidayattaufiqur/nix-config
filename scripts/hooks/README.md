# Commit gate

Two hooks, cheapest first. `core.hooksPath` points here, so both run on every
commit in this repo.

| file | tier | cost |
|---|---|---|
| `pre-commit` | staged paths + content regex | none, no model |
| `commit-msg` | message shape + **janus** semantic review | one model call, cached by diff hash |

## Why two hooks

Git passes **no arguments** to `pre-commit` and the message file to
`commit-msg`. The earlier single `pre-commit` read `$1` for the message, so every
message check it contained was dead code — which is how the 2026-12-03 incident's
message checks silently never ran. Verified: `argc=0 argv1=[<none>]`.

## What `commit-msg` blocks

1. **Regex tier** — personal/runtime paths, salary, birthdays, medical or
   psychological vocabulary, addresses, and credential shapes (`ghp_`, `sk-`,
   `AGE-SECRET-KEY-`, PEM private keys). Narrow on purpose.
2. **Message shape** — subject ≤72 chars, ≤19 non-blank lines, no first-person
   diary narration. The essay-shaped message is where leaks get written.
3. **Janus tier** — the `janus` profile reads the staged diff and the message
   and judges whether they disclose a real person. This is the tier that catches
   what regex structurally cannot: a full name in a Nix attribute, a home
   location in a comment, a family circumstance in prose.

Janus is given an **already-public baseline** extracted from `HEAD` by
`git grep` and `git log`, so it blocks *new* disclosures instead of
relitigating paths and author emails that are already in the public history.
Without that baseline it blocks every flake edit that references an existing
`git+file:///home/...` input.

Verdicts are cached in `~/.cache/janus-commit-gate/<sha256 of diff+message>`, so
re-running the same commit is free and an approval can never be reused for
different content.

## Bypass

```bash
git commit --no-verify            # both tiers, deliberately visible
JANUS_GATE=off git commit ...     # same, and prints that it skipped
```

Unparseable model output fails **closed** — a gate that passes when confused is
not a gate.

## Test before trusting

Every branch was exercised against the real leak shapes and a clean control:

```bash
T=$(mktemp -d); cd "$T"; git init -q
git config user.email t@t.t; git config user.name T
git config core.hooksPath ~/nix-config/home-manager/git-hooks

# regex tier — must exit 1
printf 'x = "hidayattaufiqur@gmail.com";\n' > a.nix && git add a.nix
git commit -m "chore: add" ; echo "expect 1, got $?"

# janus tier — no regex keyword, still personal. must exit 1
printf '{ # flat in <district>, owner initials <A.B.>\n  x = "<relative> lives nearby"; }\n' > b.nix
git add b.nix && git commit -m "feat: add vhost"; echo "expect 1, got $?"

# clean control — must exit 0
printf '{ services.openssh.enable = true; }\n' > c.nix && git add c.nix
git commit -m "feat(ssh): enable openssh"; echo "expect 0, got $?"
```

## Global coverage

`~/.config/git/hooks/` (installed by home-manager from
`home-manager/git-hooks/commit-msg`) carries the same gate for **every** repo.
`home-manager/programs/git.nix` sets `core.hooksPath` globally.

A repo that sets its own `core.hooksPath` overrides the global one — this repo
and `fno-navigator` do. That is why `scripts/hooks/commit-msg` here is a shim
that delegates to the global file: without it, the repo that caused the
incident would be the one repo Janus does not review.
