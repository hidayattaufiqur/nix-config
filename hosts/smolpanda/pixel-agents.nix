# pixel-agents: pixel-art office dashboard for the agent fleet (2026-11-18)
#
# The office is a local Fastify server that renders every agent session as an
# animated sprite. It speaks Claude Code's hook vocabulary on
# POST /api/hooks/claude; Hermes speaks its own. This module ships three things:
#
#   1. the server as a systemd unit (store path, no npx, offline-safe),
#   2. a shell-hook bridge that translates Hermes hook events into office
#      events, plus the `hooks:` registration that makes Hermes call it,
#   3. a tailscale-serve front so the office is reachable from the work laptop.
#
# WHY a shell hook rather than a provider plugin: the office's provider registry
# (server/src/providers/) is compile-time, so a first-class "hermes" provider
# means vendoring or forking upstream. The HTTP endpoint is part of its
# published AsyncAPI contract, so the shim is the whole integration.
#
# WHY --no-terminal: the embedded terminal runs shell commands as smolpanda from
# a browser tab. Nothing that reaches a tailnet URL should be able to do that,
# so it stays off. Without it, the token in the URL would be a shell.
{
  config,
  lib,
  pkgs,
  ...
}:

let
  pixelAgents = pkgs.callPackage ./pixel-agents/package.nix { };

  port = 3199;
  # Distinct from the 8443 (fno-navigator) / 8444 (opencode2) proxies already
  # served on this host.
  httpsPort = 8445;

  # The real logic lives in the repo as a readable, git-tracked script. This
  # wrapper only supplies the PATH it needs — a systemd-spawned hook inherits a
  # minimal environment where `node` and `curl` are not guaranteed, and the
  # office depends on node anyway.
  hookBridge = pkgs.writeShellScriptBin "hermes-pixel-agents-bridge" ''
    export PATH="${
      lib.makeBinPath [
        pkgs.nodejs
        pkgs.curl
        pkgs.coreutils
      ]
    }''${PATH:+:$PATH}"
    exec ${pkgs.bash}/bin/bash ${./pixel-agents/hermes-hook-bridge.sh}
  '';

  # Every event the office can animate from. pre/post_llm_call stand in for
  # Claude's UserPromptSubmit/Stop, which have no separate Hermes counterpart.
  hookEvents = [
    "on_session_start"
    "on_session_end"
    "on_session_finalize"
    "pre_llm_call"
    "post_llm_call"
    "pre_tool_call"
    "post_tool_call"
    "subagent_start"
    "subagent_stop"
  ];
in
{
  environment.systemPackages = [ pixelAgents ];

  # ── Hook registration ────────────────────────────────────────────────────
  # Deep-merged into the generated config.yaml. timeout 2s: a hook that can't
  # reach the office must fail instantly, never stall a turn. The bridge itself
  # exits 0 and prints nothing on every failure path, so it can't block.
  services.hermes-agent.settings = {
    hooks = lib.genAttrs hookEvents (_: [
      {
        command = "${hookBridge}/bin/hermes-pixel-agents-bridge";
        timeout = 2;
      }
    ]);
    # The gateway is not a TTY, so the first-use consent prompt can never be
    # answered and a new hook would silently stay unregistered. Approvals already
    # run with mode = "off" behind jev-gate, so this does not widen the trust
    # boundary — it only lets a no-output observer hook run.
    hooks_auto_accept = true;
  };

  # ── The office server ────────────────────────────────────────────────────
  systemd.services.pixel-agents = {
    description = "Pixel Agents office dashboard (:${toString port})";
    wantedBy = [ "multi-user.target" ];
    after = [ "network.target" ];
    # HOME is where the server keeps its token (~/.pixel-agents/standalone-token)
    # and its layout + settings. Set explicitly: the unit's User= does not imply
    # it, and a missing HOME would mint a token in the wrong place.
    environment = {
      HOME = "/home/smolpanda";
      NODE_ENV = "production";
    };
    serviceConfig = {
      Type = "simple";
      User = "smolpanda";
      Group = "users";
      WorkingDirectory = "/home/smolpanda";
      ExecStart = "${pixelAgents}/bin/pixel-agents --port ${toString port} --no-terminal";
      Restart = "always";
      RestartSec = 5;
      # Idles around 60-90MB. Capped so a runaway render loop can't threaten the
      # 7.7G box that also hosts the gateways.
      MemoryHigh = "300M";
      MemoryMax = "500M";
    };
  };

  # ── Worker profile wiring ────────────────────────────────────────────────
  # The default profile gets `hooks:` from services.hermes-agent.settings above.
  # Worker profiles (atlas, dossier) have CLI-owned config.yaml files, so the
  # block is spliced in by a sentinel-bounded text edit — same approach the
  # jev-gate activation uses, and for the same reason (a yaml round-trip would
  # reorder every key).
  system.activationScripts.hermes-pixel-agents-worker-hooks =
    lib.stringAfter [ "users" ] ''
      ${pkgs.python3}/bin/python3 ${./pixel-agents/worker-hooks-patch.py} \
        "${hookBridge}/bin/hermes-pixel-agents-bridge"
    '';

  # ── Tailnet front ────────────────────────────────────────────────────────
  # `tailscale serve` is tailnet-only (not funnel): no public exposure, and the
  # cert is automatic. Serve config persists in tailscaled's own state, so this
  # is really an idempotent re-assert for a fresh box rather than a per-boot need.
  systemd.services.pixel-agents-serve = {
    description = "Serve pixel-agents over the tailnet (https :${toString httpsPort})";
    wantedBy = [ "multi-user.target" ];
    after = [
      "tailscaled.service"
      "pixel-agents.service"
    ];
    wants = [ "pixel-agents.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.tailscale}/bin/tailscale serve --bg --https=${toString httpsPort} http://127.0.0.1:${toString port}";
      # A tailscaled that is not up yet fails the oneshot; retry rather than
      # leaving the office unreachable until the next switch.
      Restart = "on-failure";
      RestartSec = 30;
    };
  };
}
