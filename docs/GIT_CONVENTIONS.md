# Git Conventions

Guidelines for commits, branching, and GitHub operations in this repo.
These rules apply to humans and agents alike.

---

## Commit Message Format

```
type(scope): short imperative description
```

- **type** and **scope** are lowercase
- **description** is lowercase, imperative mood ("add" not "added", "fix" not "fixes")
- Keep the subject line under 72 characters
- No trailing period

### Types

| Type | When to use |
|------|-------------|
| `feat` | Adding a new service, module, or configuration block |
| `fix` | Correcting a broken config, service failure, or misbehaviour |
| `chore` | Maintenance: GC settings, log rotation, cleanup, dependency bumps |
| `refactor` | Restructuring existing config without changing behaviour |
| `docs` | Changes to `.md` files only |
| `revert` | Reverting a previous commit |

### Scopes

Use the host or component being changed:

| Scope | Covers |
|-------|--------|
| `server` | retired — `hosts/server/` was removed 2026-12-06 (the VPS IP now belongs to another party) |
| `smolpanda` | `hosts/smolpanda/` — the primary host |
| `nginx` | `services/apps/nginx/` |
| `flake` | `flake.nix`, `flake.lock` |
| `secrets` | `.sops.yaml`, `secrets/` |
| `services` | `services/` — shared service modules |
| `desktop` | `hosts/desktop/` |
| `laptop` | `hosts/laptop/` |
| `nvim` | Neovim configuration |
| `zsh` | ZSH / shell configuration |
| `packages` | System package lists |
| `docs` | `docs/`, `README.md` and other documentation files |

`.sops.yaml` stays at the repo root on purpose — sops resolves it by walking up
from the current working directory, so it cannot live inside `secrets/`.

Omit scope only when the change is truly repo-wide (rare).

### Examples

```
feat(server): add uptime-kuma service with sops env injection
fix(nginx): add forceSSL and enableACME to all vhosts
chore(server): cap journal to 300M, set prometheus retention to 7d
refactor(services): split prometheus scrape config into separate file
docs(docs): document the rebuild-trigger flow
chore(flake): bump nixpkgs-unstable input
secrets: re-encrypt secrets.yaml for server host key
```

---

## Branching

- All work goes directly to **`main`** unless it is experimental or risky.
- For risky changes (kernel params, disk layout, new secrets backend), use a
  short-lived branch named `type/short-description`, e.g. `feat/ollama-service`.
- Delete branches after merge; this repo has no long-lived feature branches.

---

## Push Rules

- **Push comes last, after the switch is confirmed** — the order is
  commit → switch → `ok` → push. The remote reflects what is actually running.
- **Only mastermind switches.** Workers hand over the commit and a green build;
  they never write `switch-needs-ok` and never touch the trigger.
- **Never force-push `main`** without explicit owner approval.
- **Never amend a commit that has already been pushed** to the remote.
- Agents must not push if the rebuild failed, was not attempted, or was rolled
  back. A silent timer expiry is a rollback, not a success.

---

## Rebuild Before Push

**The switch deploys committed HEAD, not the working tree.** That single fact sets
the order: commit *before* switching, and the tree must be clean when the trigger
fires.

The sequence for any config change is:

```
1. Edit files (see Where things live, below)
2. Build as a normal user, no root:
   systemd-run --user --scope --collect -p MemoryMax=6G -- \
     nixos-rebuild build --flake .#smolpanda
3. git add + git commit          # tree must be clean from here on
4. mastermind only: write ~/.hermes/switch-needs-ok, then
   touch ~/.hermes/rebuild-trigger
5. The post-check arms a 15-minute rollback timer and asks the operator for `ok`
6. Operator replies `ok` → timer cancelled, `healthy` stamped with the generation
7. git push
```

Nothing is pushed until the switch is confirmed. If nobody says `ok` within 15
minutes the generation rolls back on its own, and that is not a success to push.

Never commit a config that has not been built with `nixos-rebuild build`.

The out-of-cgroup `systemd-run` wrapper is mandatory inside agent worker
cgroups — those are capped at 1200M and a bare eval gets OOM-killed.

### Where things live

**Harness content is edited in `enigma`, not here** — personas, skills, scripts
and feeds. `nix-config` reads them from the `${inputs.enigma}` flake input and
holds no copy:

```
1. Edit in ~/Fun/Projects/enigma
2. Commit and push enigma main
3. nix flake update enigma        # in nix-config; pinning is deliberate
4. Then the rebuild sequence above
```

Nix plumbing — the Hermes module, gateway units, sops wiring, gates, the
vendored module — stays in `nix-config`. Editing harness content in
`nix-config` now changes nothing, because the install sites read from enigma.

### The agent must never run `nixos-rebuild switch` itself

The switch restarts the gateway that hosts the agent's own dispatcher, which
kills the running turn mid-flight. Always go through the rebuild trigger.

---

## Agent-Specific Rules

- Do not commit files containing secrets in plaintext (`.env`, credential JSONs,
  unencrypted keys). All secrets must go through SOPS under `secrets/`.
- Do not commit `result/` symlinks (already in `.gitignore`).
- When summarising work across sessions, record the latest commit SHA so the
  next session knows exactly where the repo stands.
