{ pkgs, upkgs, cfgRev, enigma, ... }:

let
  adminKeys = [
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOomYBKxrymgfIO1KFLc5POYxUcfO/P58ywRWJ2EwuVV nixos@nixos"
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFl+CaHy7I2ix+tLbvSkBHnvRuCI2Tyma+tmpBUcpTjt hidayattaufiqur@gmail.com"
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMN+6euukSpWncbYN+wczXPi+frMcp2osbEg0zi2VUf2 work-laptop"
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINPL16Sma3ichRfxFlGtFAu7Y4uKQcRzQIo4G8N4YHKQ box@Box"
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEBNBlgk6xkzE6ftX1+D0Fuquw6jO0CDyVipKMVe5TNQ pixel8-termux"
  ];
in
{
  imports = [
    ../../services/ssh.nix
  ];

  services.tailscale.enable = true;

  # The 26.05 default, dbus-broker, cannot be switched to on a running system. Change it together
  # with a planned reboot.
  services.dbus.implementation = "dbus";

  # Version hygiene (card t_6c0a1a00): pinned nixpkgs ships 1.90.9, which is
  # below the TS-2026-014..017 fix line (1.104.4). Same mechanism as the
  # CVE-2026-98432 kernel pin: take the one attribute from upkgs, no flake bump.
  services.tailscale.package = upkgs.tailscale;

  # Advertise smolpanda as a tailnet exit node. Idempotent — just re-applies
  # the pref on every boot so it survives prefs resets. Enabling other nodes
  # to actually USE it requires the tailnet admin to approve the exit node
  # (or an ACL that allows exit node use).
  systemd.services.tailscale-exit-node = {
    description = "Advertise smolpanda as Tailscale exit node";
    wantedBy = [ "multi-user.target" ];
    after = [ "tailscaled.service" ];
    serviceConfig = {
      Type = "oneshot";
      Restart = "on-failure";
      RestartSec = "10s";
      ExecStart = "${upkgs.tailscale}/bin/tailscale set --advertise-exit-node";
    };
  };

  # zram swap (added 2026-08-11): in-RAM compressed swap so opencode-web's
  # 2.16 GiB memory peaks spill into zram instead of thrashing the MemoryHigh
  # soft cap. No disk swap exists on this box. Size pinned to exactly 2 GiB:
  # zram-generator computes min(50% of ram, memoryMax) — memoryMax wins here.
  # zstd = default algorithm, good ratio + speed. Declarative, survives reboot.
  # NOTE: option is TOP-LEVEL `zramSwap` in nixos-25.11 (renamed from
  # services.zramSwap; the services.* path no longer exists in this nixpkgs).
  zramSwap = {
    enable = true;
    memoryMax = 2147483648; # 2 GiB in bytes — explicit, not % of RAM
    algorithm = "zstd";
  };

  # opencode v1 web UI service removed 2026-08-12 (t_5556f158): opencode 2.0
  # (opencode2-web below) serves every client surface (phone web, desktop web,
  # desktop app) against the shared v2 server on :4444. Dropping the v1 web
  # unit frees its ~1.8 GiB cgroup (Bun runtime + in-heap session state).
  # v1 CLI binary stays installed (hermes.nix extraPackages -> upkgs.opencode)
  # for the mastermind's one-shot runs; session history persists in
  # ~/.local/share/opencode/opencode-stable.db (untouched by this removal).
  # Re-enable by restoring the unit + :4443 mount if v1 history is ever needed.

  # opencode2 (v2 beta) server API — DISABLED 2026-08-26 (OOM declutter, user
  # decision). Nobody connects to :4097 (ss: no sockets), the TUI runs as its
  # own `opencode` process (not via this server), and the unit OOM-killed
  # (9/KILL) on 2026-08-24. Sessions persist in ~/.local/share/opencode —
  # untouched. Re-enable by restoring this block if the hosted Console or
  # desktop app needs the local API again.

  # Memory cap for opencode sessions launched ad-hoc (tmux/hermes-work, e.g.
  # `opencode -s ses_...`). Sessions are bun processes that balloon to 1GB+ RSS
  # and 18GB VmSize, OOMing the 8GB box (seen 2026-08-26 15:43 — two
  # .opencode-wrapp killed, took systemd+dbus with them). Launch sessions via
  # `systemd-run --scope --unit=opencode-session@<n> ...` to inherit the cap.
  systemd.slices.opencode = {
    wantedBy = [ "multi-user.target" ];
  };
  systemd.services."opencode-session@" = {
    description = "opencode session (memory-capped)";
    serviceConfig = {
      Slice = "opencode.slice";
      # Soft reclaim above 1G, hard kill at 1.5G — matches the opencode2-web
      # pattern. Sessions are transient work; killing one beats killing systemd.
      MemoryHigh = "1G";
      MemoryMax = "1536M";
      TasksMax = 512;
      OOMPolicy = "kill";
    };
  };

  # opencode2 tailnet serve — DISABLED with opencode2-web 2026-08-26 (OOM
  # declutter). No :4444 mount while the API is down. Re-enable with the unit.
  # systemd.services.tailscale-serve = {
  #   description = "Serve opencode2 over the tailnet via tailscale serve";
  #   wantedBy = [ "multi-user.target" ];
  #   after = [ "tailscaled.service" "opencode2-web.service" ];
  #   serviceConfig = {
  #     Type = "oneshot";
  #     Restart = "on-failure";
  #     RestartSec = "10s";
  #     ExecStart = [
  #       "${pkgs.tailscale}/bin/tailscale serve reset"
  #       "${pkgs.tailscale}/bin/tailscale serve --bg --https=4444 http://127.0.0.1:4097"
  #     ];
  #   };
  # };

  networking = {
    hostName = "smolpanda";
    useDHCP = false;
    interfaces.ens3 = {
      useDHCP = false;
      ipv4.addresses = [
        {
          address = "103.74.5.153";
          prefixLength = 24;
        }
      ];
    };
    defaultGateway = {
      address = "103.74.5.1";
      interface = "ens3";
    };
    nameservers = [ "1.1.1.1" "1.0.0.1" ];
  };

  networking.firewall.allowedTCPPorts = [ 22 ];

  services.openssh.settings = {
    KbdInteractiveAuthentication = false;
    PermitRootLogin = "prohibit-password";
  };

  users.users.root.openssh.authorizedKeys.keys = adminKeys;

  users.users.smolpanda = {
    isNormalUser = true;
    description = "smolpanda administrator";
    extraGroups = [ "wheel" "systemd-journal" ];
    shell = pkgs.zsh;
    openssh.authorizedKeys.keys = adminKeys;
  };

  security.sudo.wheelNeedsPassword = false;
  programs.zsh.enable = true;

  # Monospace face for the rendered report cards (headless Chromium has only
  # DejaVu Sans otherwise, so `monospace` resolved to nothing and the terminal
  # look was impossible). JetBrains Mono is the terminal font these cards mimic.
  fonts.packages = with pkgs; [ jetbrains-mono ];

  # 2026-08-28: system neovim pinned to 0.12.5 (upkgs) for treesitter `main`
  # --- enigma read-only fetch, as ROOT -------------------------------------------
  # Root has no ~/.ssh and no github host key, so a bare `git+ssh` fetch from a
  # systemd unit either fails with "Host key verification failed" or -- worse, with a
  # TTY -- blocks on an interactive prompt. Both are unacceptable in a deploy path.
  #
  # Host key pinned declaratively, so root inherits a real trust anchor instead of
  # relying on accept-new or a per-repo known_hosts file.
  programs.ssh.knownHosts."github.com" = {
    hostNames = [ "github.com" "ssh.github.com" ];
    publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl";
  };

  # THE ROOT SWITCH HAS TO OPEN THE USER-OWNED INPUT CLONES.
  #
  # hermes-rebuild evaluates /root/.hermes-rebuild-flake as root, and that flake
  # has two `git+file://` inputs pointing into /home/smolpanda (flake.nix:
  # d365fo-mcp, jev-mcp). Those repos belong to smolpanda, and libgit2 refuses
  # them -- `repository path '...' is not owned by current user`.
  #
  # The unit's own git calls pass `-c safe.directory='*'`, which is why the clone
  # step works, but nix opens the INPUT with plain git_repository_open() and that
  # path ignores GIT_CONFIG_*: libgit2 then loads only the system config file
  # (verified in libgit2 1.9.2 repository.c -- use_env is false, so config_path_system
  # takes the git_config__find_system branch, i.e. exactly this /etc/gitconfig).
  # This file is the only lever.
  #
  # It has to be TWO EXPLICIT PATHS, never `*`: the wildcard would disable git's
  # ownership check for every repository, for every user, on the whole box.
  # d365fo-mcp and jev-mcp are the whole requirement.
  #
  # Failure it fixes (2026-12-15 00:03): nix-gc deleted the store copy of jev-mcp
  # at 00:00:22, so the switch had to open the live clone and root could not; the
  # same switch only succeeded at 00:19 because the inputs had been manually
  # re-rooted in the store. Nothing else reads /etc/gitconfig on this host
  # (no system-level programs.git, no other environment.etc entry).
  environment.etc."gitconfig".text = ''
    [safe]
        directory = /home/smolpanda/Fun/Projects/d365fo-mcp
        directory = /home/smolpanda/Fun/Projects/jev-mcp
  '';

  # A dedicated alias for the read-only key. The alias exists so the key path comes
  # from sops rather than from a home directory root does not have, and so
  # IdentityFile is unambiguous: libgit2 does not reliably honour GIT_SSH_COMMAND,
  # but it does read ssh_config through the system ssh.
  programs.ssh.extraConfig = ''
    Host enigma-read
      HostName github.com
      User git
      IdentityFile /run/secrets/enigma-read-key
      IdentitiesOnly yes
      StrictHostKeyChecking yes
      BatchMode yes
  '';

  # The read-only deploy key, root-owned and unreadable by anyone else. Fetching the
  # harness source must never need the agent's write-capable deploy key.
  sops.secrets."enigma-read-key" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
    key = "enigma_read_key";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Force the enigma input into the system closure. Without this the input is a lock
  # entry nobody reads: nix would never resolve it during a rebuild, the sandboxed
  # builder could not reach the network to fetch it even if it did, and a fetch
  # failure would be invisible until something finally consumed it.
  #
  # Referencing it in environment.etc guarantees the source is realised as part of
  # the system derivation, so a rebuild FAILS if the read-only key, the ssh alias or
  # the pinned host key is wrong. The path is recorded rather than its contents so
  # the whole harness does not land in /etc.
  environment.etc."enigma-source".text = toString enigma;

  environment.systemPackages = (with pkgs; [
     curl
     git
     htop
     jq
     python313 # the virtualenvs outside Nix (keep2notion, browser-use) were made with 3.13
     tmux
     wget
   ]) ++ [ upkgs.neovim ];

  time.timeZone = "Asia/Jakarta";
  i18n.defaultLocale = "en_US.UTF-8";

  nix.settings.experimental-features = [ "nix-command" "flakes" ];
  system.stateVersion = "25.11";

  # Traceability: stamp the generation with the commit it was built from.
  # Without this `nixos-rebuild --list-generations` shows only a timestamp and a
  # date, so "which commit is live?" was unanswerable from the running system --
  # the gate era proved how much that costs: the hook in /nix/store could be
  # matched to a commit only by sha256-comparing the file against every blob in
  # history. Read it back with:
  #   nixos-version --configuration-revision
  # or nix eval .#nixosConfigurations.smolpanda.config.system.configurationRevision
  # `cfgRev` comes from flake.nix: the flake's own rev, `-dirty` when the tree has
  # uncommitted changes, `unknown` when it is not a git checkout.
  system.configurationRevision = cfgRev;
}
