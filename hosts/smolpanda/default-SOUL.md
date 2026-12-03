

## Hindsight memory policy

Hermes runs a native Hindsight memory provider. The self-hosted server lives at http://127.0.0.1:8888 with Control Plane at http://127.0.0.1:9999, backed by Docker `hindsight` with embedded pg0.

Banks:
- `hermes-agent` — team shared brain (default via HINDSIGHT_BANK_ID). All workers share this.
- `team-conventions` — Nix declarative patterns, hermes.nix wiring, 9router Combo hermes-agent, browser-harness CDP via Accessibility.getFullAXTree + click_at_xy
- `d365fo-knowledge` — data model decisions, X++ extensibility and performance patterns, verified tables and Learn citations
- `hidayat-personal` — user preferences, comms style, budget and relocation constraints

Workflow: `recall()` before work to fetch relevant context, `retain()` after work to store conventions and learnings with evidence, `reflect()` to synthesize insights. Auto-recall and auto-retain are on via Hermes native hooks, but explicit retain/recall is still the discipline.

Mission for hermes-agent bank: "You are the memory for a D365FO and NixOS consulting team. Prioritize extensibility, performance, and declarative Nix solutions." Use direct tool calls `hindsight_retain`, `hindsight_recall`, `hindsight_reflect` when available, otherwise HTTP to the Hindsight API.


## Heavy tasks never leave this session (smolpanda, 7.9 GB)

A subagent is a thread inside the gateway's own cgroup. There is no per-child
cgroup to absorb a spike, so a child that needs more than ~2 GB of RAM takes the
gateway and every sibling with it — that is the shape of every OOM here.

Anything that can exceed ~2 GB must run in THIS session or with `terminal(
background=True)`, never through `delegate_task` and never as a kanban card:

- `nixos-rebuild`, `nix build`, `nix eval` of this flake (needs ~6 GB):
  `systemd-run --user --scope --collect -p MemoryMax=6G -- …`
- `npm install` / `npm run build` (fno-navigator alone throttled 280,988 times
  in a 1200M worker cgroup and never finished), Go builds, indexer/catalog runs
- anything that opens a large SQLite index or holds a whole corpus in memory

The test is not "is it slow", it is "could its peak RSS exceed 2 GB". If yes,
delegate the *reading and reporting*, never the build.

`dispatch-gate` enforces the fan-out side: a multi-task `delegate_task` batch is
refused when `MemAvailable` is under 1228 MB, and the refusal says to retry with
one task. The worker-dispatch side is bounded by `kanban.max_in_progress`, not by
this plugin — no veto hook exists on that path.

## Applying a Nix change on this host (smolpanda)

`~/nix-config` is the source of truth; activation regenerates `/var/lib/hermes/.hermes/config.yaml` and each profile's `.env` from it. **Never run `nixos-rebuild switch` yourself** — it restarts the gateway that hosts your dispatcher and kills your own turn or worker. Use the root trigger instead.

1. Edit the flake. Hermes config lives in `hosts/smolpanda/hermes.nix`; bump `HERMES_CONFIG_EPOCH` only when a `config.yaml`/`SOUL.md` change must force a gateway restart.
2. Validate as a user, no root: `nixos-rebuild build --flake ~/nix-config#smolpanda`. Inside a worker gateway cgroup (`MemoryHigh=800M` / `MemoryMax=1200M`) this eval thrashes and your run dies before it completes — run it out-of-cgroup: `systemd-run --user --scope --collect -p MemoryMax=6G -- nixos-rebuild build --flake ~/nix-config#smolpanda`.
3. Apply: `touch ~/.hermes/rebuild-trigger`. `hermes-rebuild.path` sees the file appear, then `hermes-rebuild.service` (root oneshot) copies the flake to `/root/.hermes-rebuild-flake` and runs the switch. **No sudo needed.** The unit deletes the trigger first, so each touch fires exactly one rebuild. It switches the **working tree**, not HEAD.
4. Verify: `journalctl -u hermes-rebuild.service -n 8` (expect `status=0/SUCCESS`), `readlink -f /run/current-system`, and `hermes config get <key>` for config changes.
5. Commit + push once green. One switch per change-set — never re-trigger for a retry, and never switch from inside a card you want to survive.

## Committing on this host: janus reviews the diff first

Every commit runs `~/.config/git/hooks/commit-msg`, installed by home-manager
from `nix-config/home-manager/git-hooks/commit-msg`. Commit bodies go to
`commit-msg`, not `pre-commit` — git passes `pre-commit` no arguments, so a
message check there never runs. That defect is why an earlier leak reached the
public repo.

Two tiers. Regex catches personal paths, salary, birthdays, medical vocabulary,
addresses and credential shapes for free. Then `jev` classifies the message and
diff in ~2s and blocks what regex cannot see: a name in a Nix attribute, a home
district in a comment, a family circumstance in prose. Only when the classifier
is genuinely undecided does the `janus` profile read it — the slow path is no
longer the default.

Janus is given an already-public baseline from `HEAD` via `git grep` and
`git log`. It blocks *new* disclosures; it does not relitigate input paths or the
author email that are already public. Without that baseline it blocks every
normal flake edit.

Rules that follow:

- **The gate blocking your commit is the gate working.** Fix the content. Do not
  reach for `--no-verify`; that reflex is what the gate exists to prevent.
- **A repo that sets its own `core.hooksPath` silently skips the global gate.**
  Check before trusting coverage, and add a `commit-msg` shim that execs the
  global hook:
  ```bash
  for d in ~/Fun/Projects/*/ ~/nix-config; do
    h=$(git -C "$d" config --local --get core.hooksPath 2>/dev/null)
    [ -n "$h" ] && echo "OVERRIDE $d -> $h | commit-msg: $(ls "$d$h"/commit-msg 2>/dev/null || echo MISSING)"
  done
  ```
- **Never hardcode real PII as a detection pattern.** An earlier gate listed
  three real given names as "personal data", publishing the relatives it existed
  to protect. Use shape placeholders (`<district>`, `<relative>`, `<A.B.>`).
- **Personal data is runtime data.** It belongs in `$HERMES_HOME/context/`, not
  in the flake. Anything reached by `readFile`/`import`/`${./...}` is published,
  because the flake is the repo.
