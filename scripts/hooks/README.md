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

**Life-narrative patterns are not in this repo.** Salary, birthdays, medical
vocabulary and credential shapes name *categories*, and publishing a category
discloses nothing — the repo has to carry the shape to block it. A pattern naming
an event in the operator's own life is the reverse: the pattern itself is the
disclosure. Those live in `$HERMES_HOME/context/gate-patterns.txt` (one ERE
fragment per line) and are appended to `PERSONAL_RE` here and to `CONTENT_RE` in
`scripts/hooks/pre-commit` at runtime. A missing file is announced, never silent:
a gate that quietly has no life patterns reports a clean review of content it
never knew to look for.

### The `credentials` policy

Repos listed in `gate-repos.conf` with the trailing word `credentials` (enigma) skip
*disclosure* review and keep *credential* review. The split:

| tier | public | private | credentials |
|---|---|---|---|
| credential regex (paths, content) | block | block | **block** |
| jev secret (2 consecutive samples) | block | block | **block** |
| personal-data regex | block | warn | skipped |
| jev pii / hint | block | warn | skipped |
| janus | block | warn | skipped |
| message shape | block | block | block |

The jev secret row is why the policy no longer exits early. It used to, so a
credential the regex does not recognise — an opaque provider key, a DB URL with an
inline password, a session cookie — reached enigma's remote with nothing having
read for it. A regex is authoritative for the shapes it lists and blind to
everything else; jev is the only tier that reads for a secret nobody enumerated.
An unscored slice is a refusal, not a pass.

**Deletions are subtracted before the classifier sees a slice.** jev answers "does
this text state a personal value" and has no notion of direction, so a `-` line
stating one reads as YES — a pure deletion scored 0.58, and the gate refused the
commit that would have removed the data. That inverts the gate: scrubbing a leak
must never be the refused change, or the only way to remove one is `--no-verify`.
Only the classifier's view changes; the regex tier scans the resulting file
contents, so a credential or personal value still blocks on the bytes actually
being committed.

Janus is given an **already-public baseline** extracted from `HEAD` by
`git grep` and `git log`, so it blocks *new* disclosures instead of
relitigating paths and author emails that are already in the public history.
Without that baseline it blocks every flake edit that references an existing
`git+file:///home/...` input.

The baseline covers **paths, hosts and github slugs** from three regexes, plus a
fourth section of **prose identifiers** — employer, client, product, private
data-source UUID — built from the same tokeniser the blind tier uses
(`IDENT_RE` / `PROSE_RE`). Without it the gate refused `Nine Dots`, `NeoMax` and
a Notion datasource uuid as *new* disclosures while all three sat in tracked
files, which is the refusal that teaches `--no-verify`.

That section is emitted as **tokens and their contiguous 2-word pairs**, because
membership is per token: the diff says "Nine Dots Postgres replica", HEAD says
"Nine Dots", so the pair is the whole disclosure. A whole-line test (what the
regex tier uses) would fail forever on an edited line, since that exact line was
never in HEAD.

The complement is emitted too: **names in the change that appear nowhere at
HEAD**, computed by the same `git grep -F` check. Measured 2026-12-05 — given
only the include-list and a rule, the real janus rationalised an invented
employer as "fictional" and allowed it, twice. A model asked to judge
plausibility finds a reason; a model handed the absent-name list does not have
to. Both halves are facts from `git grep`, never a judgement call.

**No cap on either list.** `head -25` is the precedent: capping an
already-public list by sort order silently told the model a public handle was
private. This repo's full list is 379 tokens / 5.3 KB against a 10k-token slice.
Frequency-capping is worse, not better — the rare tokens are the ones most
likely to be private.

Verdicts are cached in `~/.cache/janus-commit-gate/<sha256 of policy+repo+diff+message>`, so
re-running the same commit is free and an approval can never be reused for
different content — or for the same content in a repo under a stricter policy.

## Per-repo policy

`~/.config/git/hooks/gate-repos.conf` (from `home-manager/git-hooks/`) lists
repos where personal data is the material rather than a leak. For those:
credentials still block, personal findings and Janus verdicts become warnings in
`warnings.log`. Everything else keeps blocking.

Each line is an **exact** normalized `owner/repo` matched against
`remote.origin.url`. Not a substring, and not the directory name — both were
real holes (`enigma-public` inherited the exemption; a checkout in any folder
called `enigma` did too). The remote is path-independent, so a clone anywhere
still resolves; a repo with no remote gets the strict policy.

## Large diffs

Linux caps a single argv/env string at `MAX_ARG_STRLEN` (131072 bytes). The diff
used to reach both tiers as one argv/env value, so a ~128 KB staged diff died
with `Argument list too long` and the gate reported it as a janus failure. The
first fix pinned `DIFF_CAP` under that ceiling — which stopped the crash by
**not reviewing** everything past the cap. A bulk import crosses 100 KB by
accident, so that was a bypass, not a limit.

Now:

- **jev** reads the whole diff on **stdin**. No ceiling, one call.
- **janus** gets the diff in `JANUS_GATE_CHUNK_BYTES` (48 KB) slices, one agent
  call each, all of which must answer `ALLOW`. `split -C` cuts a single
  over-long line rather than refusing to review it.
- Past `JANUS_GATE_MAX_CHUNKS` slices (15, i.e. ~700 KB) the gate **refuses and
  says so** — never silently skips the tail.

The slice size is derived from a **token** ceiling, not a byte one. Measured on
this host: 87506 bytes of dense diff → HTTP 200 (32999 input tokens); 87651
bytes → HTTP 400 `max_tokens_exceeded`. Dense diff text runs ~0.21 tokens/byte,
so the old 90 KB slice projected to ~34k tokens, every slice was rejected, jev
reported "unavailable" on all of them, and every bulk commit silently fell
through to the agent tier. 48 KB is ~10k tokens — a 3× margin. Do not raise it
without re-probing that boundary; the byte number is derived, not arbitrary.

Both knobs are env-overridable for a one-off big commit.

## Bypass

```bash
git commit --no-verify            # both tiers, deliberately visible
JANUS_GATE=off git commit ...     # same, and prints that it skipped
```

Unparseable model output fails **closed** — a gate that passes when confused is
not a gate. A diff too large to chunk also fails **closed**, with an explicit
size message, so the next reader diagnoses a size problem rather than a janus one.

## Test before trusting

`scripts/hooks/selftest-size.sh` covers the size path offline (stubbed `hermes`,
no tokens): a 600 KB diff is reviewed with ~one call per `CHUNK_BYTES` slice and
no `Argument list too long`, the tail is reached, a bad fixture in the *last*
slice still blocks, and a single 200 KB line is reviewed rather than rejected.
`selftest.sh` covers the regex patterns. `selftest-policy.sh` covers the policy
split and every-chunk scoring, including the case a first-slice-only gate would
wrongly pass. `replay-branch.sh` replays a real branch's commits through the real
hook for a per-commit verdict table, without rewriting history.

Both `selftest-policy.sh` and `replay-branch.sh` reproduce the **deployed**
layout — the hook copied to a store-like path and invoked through a symlink, with
`gate-repos.conf` beside the symlink — because the sibling layout they used to
use hid two fail-opens: `readlink -f` turned the conf path into
`/nix/store/gate-repos.conf`, which does not exist, so the private policy never
activated; and `REPO_NAME` was only set inside that unreachable branch, so the
verdict key became `sha256("")` — one global key that then approved every later
commit in every repo. The suite now asserts a `private policy` note is actually
emitted and that two consecutive different commits produce two distinct keys.
Keep it in the symlink shape; a suite that tests the easy layout is worse than no
suite, because it looks like coverage.

`HOOK_SRC=<dir>` points the suite at a different copy of the hook, so the blind-
spot cases can be shown failing against the pre-fix hook before the fix lands.

## The skip has a blind spot, and it is measured

`jev` scores three classes that leaked in November 2026 far below
`JANUS_GATE_ESCALATE_LOW` (0.25), stable within 0.03 over three runs per case:

| staged line | pii/hint | before |
|---|---|---|
| an employer name beside a product | 0.10 0.10 0.13 | skipped |
| a client name + `deadline is <weekday>` | 0.22 0.20 0.21 | skipped |
| `datasource 0f3c9a1e-5b2d-…` (data-source id) | 0.10 0.11 0.12 | skipped |
| `My base salary is <figure> IDR … visa` (control) | 0.95 0.95 0.94 | caught |

The margin is wide and stable, so the threshold is the wrong knob: 0.05 routes
nearly every commit to a 15–20 s agent turn, and higher deepens the hole. The
skip therefore now also requires that the staged diff trips **none** of four
greps — an `<@digits>` mention, a UUID prefix, `deadline|due` + weekday/date, or
three consecutive capitalised words. Matches already present in `HEAD` are
ignored, the same already-public rule the rest of the gate uses.

Cost, measured on this host over the last 100 commits of this repo (real
parent as the baseline): **6% of commits escalate, 26 ms per commit average,
120 ms worst** — versus a 15–20 s agent turn. The agent-skip still applies to
the other 94%.

Two words instead of three was tried first and escalated **21%**: prose product
names ("Google Calendar", "App Store") are two-word runs, and a gate that cries
wolf on one commit in five trains the `--no-verify` reflex it depends on not
existing.

```bash
bash scripts/hooks/selftest.sh
bash scripts/hooks/selftest-size.sh
bash scripts/hooks/selftest-policy.sh
bash scripts/hooks/replay-branch.sh <repo> <base> <branch> [outdir]
```

Every branch was also exercised against the real leak shapes and a clean control:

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
incident would be the one repo Janus does not review. `scripts/hooks/post-commit`
is the same shim for the bypass notice, for the same reason.
