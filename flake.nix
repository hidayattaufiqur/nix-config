{
description = "drunkwhales' personal flake configuration";

inputs = {
  nixpkgs-6e99f2a2.url = "github:nixos/nixpkgs/6e99f2a27d600612004fbd2c3282d614bfee6421";
  nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
  nixpkgs-unstable.url = "github:NixOS/nixpkgs/nixos-unstable";
  # Vaultwarden has to keep up with the Bitwarden apps; `nixpkgs` stands still at 2026-06-30.
  nixpkgs-vaultwarden.url = "github:NixOS/nixpkgs/nixos-26.11";
  home-manager = {
    url = "github:nix-community/home-manager/release-25.11";
    inputs.nixpkgs.follows = "nixpkgs";
  };
  disko.url = "github:nix-community/disko";
  disko.inputs.nixpkgs.follows = "nixpkgs";
  flake-utils.url = "github:numtide/flake-utils";
  # hermes-agent: pinned upstream at rev 1b1975781 (0.20.1) but OVERRIDDEN to a
  # local vendored checkout so we can carry one-line upstream fixes. Patches:
  #  - vendor/hermes-pr-guard.patch: kanban check_respawn_guard rule 4 `active_pr`
  #    had no escape for an operator re-queue, so a kanban_unblock of a card whose
  #    comments mention a PR url was silently ignored for the full 24h window,
  #    stranding fno-navigator boards (2026-08-20; card t_bdc26d91).
  #  - vendor/hermes-tool-search-sanitizer.patch: sanitize_api_messages now drops
  #    deferred tool_search tool_calls + their results. CommandCode's Responses
  #    conversion rejects the undeclared tool_search with "`input[N]` missing
  #    required field `arguments`", poisoning long threads on meta/muse-spark
  #    (2026-08-26; card t_f794c2ae).
  #  - vendor/hermes-state-writer-lock.patch: four read-only methods executed
  #    SELECTs on the SHARED writer connection without self._lock
  #    (get_compression_lock_holder, get_handoff_state, list_pending_handoffs,
  #    clear_session_activity_labels' no-op fast path). Racing a turn-boundary
  #    append_messages_batch raises a bare SystemError ("<Connection> returned
  #    NULL without setting an exception") that is not a sqlite3.Error, escapes
  #    _execute_write's retry net, and ends the turn as
  #    session_persistence_failed (2026-11-16, ~6 hits since 2026-11-08).
  #    Upstream #90734 fixed it by moving those callers onto _read_ctx(); that
  #    read pool does not exist in 0.20.1, so the patch takes the lock instead.
  #    Drop it when the pin reaches v0.22.0+.
  #  - vendor/hermes-discord-section-split.patch: DiscordAdapter.truncate_message
  #    now splits oversized replies on `##`/`###` headings and `---` rules
  #    before falling back to the base char splitter, so each section lands as
  #    its own Discord message and is natively right-click quotable. Discord has
  #    no text-selection quoting; a 1900-char wall was one indivisible unit.
  #    Falls back untouched for a single oversized section, a fence-crossing
  #    split, or >6 sections (2026-11-29).
  #  - vendor/hermes-kanban-stop-guard.patch: agent/kanban_stop.py counted only
  #    kanban_complete/kanban_block as terminal, so the turn-end guard nudged a
  #    worker that had just called kanban_request_review / kanban_request_changes
  #    to "call kanban_complete" on its own already-ended run. That fired on
  #    every review handoff (nix + janus on t_f6fdd4f2, three times in one night),
  #    and the follow-up complete correctly refused with "unknown id or already
  #    terminal", which reads like a kernel bug and invites the wrong correction
  #    (kanban_block, pulling a live card out from under the reviewer). The guard
  #    now (a) treats both handoff tools as terminal and (b) gates on this
  #    worker's own task_runs row (`ended_at`/`outcome`) rather than on the task,
  #    and kanban_complete names the caller's terminal outcome instead of
  #    bucketing it (2026-12-11; card t_67094f74).
  # The vendored tree == upstream @ 1b1975781 plus these patches.
  hermes-agent.url = "path:/home/smolpanda/nix-config/vendor/hermes-agent";
  # git+file:// (not path:) — path: inputs copy the whole dir and ignore
  # .gitignore, so .tmp-persist/ (2.2G scratch) + .git/ land in the input NAR
  # and every catalog run / commit flips narHash, breaking rebuild eval.
  # ariadne: the D365FO evidence index and MCP server. The repo was renamed from
  # d365fo-mcp; the CLONE FOLDER keeps the old name so the safe.directory entry in
  # base.nix and every job/script that names the path keeps working.
  #
  # A SECOND input, not a rename: the old d365fo-mcp input stays for the running
  # MCP server until the switch retires it, so a Phase 3 commit builds both.
  ariadne.url = "git+file:///home/smolpanda/Fun/Projects/d365fo-mcp";
  # Same nixpkgs the old input followed: the module needs Go 1.26 or newer.
  ariadne.inputs.nixpkgs.follows = "nixpkgs-unstable";
  ariadne.inputs.flake-utils.follows = "flake-utils";
  # git+file:// (not path:) — path: inputs copy the whole dir and ignore
  # .gitignore, so .tmp-persist/ (2.2G scratch) + .git/ land in the input NAR
  # and every catalog run / commit flips narHash, breaking rebuild eval.
  d365fo-mcp.url = "git+file:///home/smolpanda/Fun/Projects/d365fo-mcp";
  d365fo-mcp.inputs.nixpkgs.follows = "nixpkgs-unstable";
  d365fo-mcp.inputs.flake-utils.follows = "flake-utils";
  # jev-mcp lives in its own repo too (2026-10-10): this flake configures the
  # system, programs/packages live in ~/Fun/Projects/<program>. Same
  # git+file:// accessor as d365fo-mcp so .gitignore is honoured.
  jev-mcp.url = "git+file:///home/smolpanda/Fun/Projects/jev-mcp";
  jev-mcp.inputs.nixpkgs.follows = "nixpkgs-unstable";
  jev-mcp.inputs.flake-utils.follows = "flake-utils";
  # Google Workspace CLI (`gws`) — the execution backend the google-workspace
  # skill prefers for Calendar/Gmail/Drive/Sheets/Docs. Not in nixpkgs, so it
  # comes from upstream's own flake. No nixpkgs follows: its own pin is what the
  # upstream cache was built against, and following ours would turn a cache hit
  # into a 20-minute Rust build.
  gws-cli.url = "github:googleworkspace/cli";
  # enigma: the Hermes harness source of truth. Pinned to main, nothing consumes it
  # yet -- the point of the input is that root must FETCH it during a rebuild, which
  # is the only honest test of the read-only key and the ssh alias that uses it.
  # git+ssh, not git+file: a local path would let an unpushed commit be deployed and
  # would prove nothing about the key. The alias (not github.com directly) is what
  # supplies the sops key path, because nix's libgit2 does not reliably honour
  # GIT_SSH_COMMAND.
  enigma = {
    url = "git+ssh://git@enigma-read/hidayattaufiqur/enigma?ref=main";
    flake = false;
  };
  sops-nix.url = "github:Mic92/sops-nix";
  # do NOT set inputs.nixpkgs.follows — let sops-nix use its own nixpkgs
  # (needs buildGo125Module, not available in 24.11)
};

outputs = { self, home-manager, nixpkgs, nixpkgs-unstable, nixpkgs-6e99f2a2, disko, hermes-agent, sops-nix, d365fo-mcp, ariadne, jev-mcp, gws-cli, ... }@inputs:
  let
    system = "x86_64-linux";

    pkgs = import nixpkgs {
      inherit system;
      config = {
        allowUnfree = true;
      };
      # Alias docker -> docker_29 for everything that uses this `pkgs`.
      #
      # This overlay MUST live here, not in a module. `pkgs` built here is
      # passed to every module through specialArgs (line below), so module-side
      # `nixpkgs.overlays` is silently ignored - that is the source of the
      # long-standing "specialArgs.pkgs and nixpkgs.overlays will be ignored"
      # warning. Putting the overlay on `import nixpkgs` is the only place it
      # actually applies.
      #
      # Why: plain `docker` resolves to docker_28 (28.5.2), which nixpkgs
      # stable began marking insecure in the 2026-06-30 bump ("docker_28 has
      # been unmaintained since November 2025, use docker_29 or newer"). The
      # 2026-11-02 flake bump therefore failed evaluation at
      # systemd.services."9router".serviceConfig, which interpolates
      # ${pkgs.docker} directly. Aliasing the attribute fixes every referrer
      # (9router, 9router-offpeak, hindsight) at once and keeps the CLI and
      # daemon on one version.
      overlays = [
        (final: prev: {
          docker = final.docker_29;
        })
      ];
    };

    upkgs = import nixpkgs-unstable {
      inherit system;
      config = {
        allowUnfree = true;
      };
    };

    pinnedPkgs = import nixpkgs-6e99f2a2 {
      inherit system;
      config = {
        allowUnfree = true;
      };
    };

    # Traceability (card: "a deployed generation must come from a commit").
    # `self.rev` is set only when the flake is a clean git checkout; `self.dirtyRev`
    # appears instead when the tree has uncommitted changes. Before this, no
    # generation could be tied to a commit: hermes-rebuild switches the WORKING TREE,
    # so a switch made from a dirty tree produced a system whose source existed
    # nowhere except that tree. That is also why the gate switch needed hindsight.nix
    # reverted by hand -- there was no way to say "switch to rev X".
    #   rev    = <sha>            clean tree
    #   rev    = <sha>-dirty      dirty tree (still identifies the base)
    #   rev    = unknown          not a git checkout at all
    cfgRev =
      if self ? rev then self.rev
      else if self ? dirtyRev then self.dirtyRev
      else "unknown";
    specialArgs = { inherit pkgs upkgs pinnedPkgs cfgRev; enigma = inputs.enigma; } // { inherit d365fo-mcp ariadne jev-mcp gws-cli; };

    # Build sops-install-secrets using nixpkgs-unstable (has buildGo125Module).
    # The system nixpkgs (24.11) only ships up to buildGo124Module, so we
    # cannot let the sops-nix module build it against the system pkgs.
    sops-install-secrets = (import "${sops-nix}" { pkgs = upkgs; }).sops-install-secrets;
  in
  {
    nixosConfigurations = {
      nixos = nixpkgs.lib.nixosSystem {
        specialArgs = specialArgs;
        system = system;
        modules = [
          ./hosts/laptop
          # nur.nixosModules.nur
          # sops-nix.nixosModules.sops
          home-manager.nixosModules.home-manager
          {
            home-manager = {
              useUserPackages = true;
              useGlobalPkgs = true; 
              extraSpecialArgs = specialArgs;
              users.nixos = import ./hosts/laptop/home.nix;
            };
          }
        ];
      };

      nixos-box = nixpkgs.lib.nixosSystem {
        specialArgs = specialArgs;
        system = system;
        modules = [
          ./hosts/desktop
          # nur.nixosModules.nur
          # sops-nix.nixosModules.sops
          home-manager.nixosModules.home-manager
          {
            home-manager = {
              backupFileExtension = "backup"; # this will move existing files by appending the given file extension rather than exiting with an error.
              useUserPackages = true;
              useGlobalPkgs = true; 
              extraSpecialArgs = specialArgs;
              users.nixos-box = import ./hosts/desktop/home.nix;
            };
          }
          ];
       };

       smolpanda = nixpkgs.lib.nixosSystem {
         specialArgs = specialArgs // { inherit sops-install-secrets; currentVaultwarden = inputs.nixpkgs-vaultwarden.legacyPackages.${system}.vaultwarden; };
         system = system;
         modules = [
           disko.nixosModules.disko
           sops-nix.nixosModules.sops
           hermes-agent.nixosModules.default
           ./hosts/smolpanda
           home-manager.nixosModules.home-manager
           {
             home-manager = {
               backupFileExtension = "backup";
               useUserPackages = true;
               useGlobalPkgs = true; 
               extraSpecialArgs = specialArgs;
               users.smolpanda = import ./hosts/smolpanda/home.nix;
             };
           }
         ];
       };
     };
  };
}
