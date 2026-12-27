# Hindsight agent memory (self-hosted) — smolpanda only.
#
# Lightweight team memory layer. Hermes auto-recalls before every LLM call
# and auto-retains after, plus explicit retain/recall/reflect tools.
# Runs as a single Docker container with embedded pg0 (no external Postgres
# or Redis needed). Hermes connects at http://127.0.0.1:8888 via the native
# Hindsight memory provider (hermes memory setup hindsight).
#
# LLM inference for retain/reflect is routed through 9router
# (http://127.0.0.1:20128/v1) so it benefits from the existing
# hermes-agent Combo and cheap model routing.
{ config, lib, pkgs, ... }:

{
  # Secrets live in secrets-extra.yaml (agent-editable, no root needed).
  # Reuse the 9router API key for Hindsight's LLM calls so one Combo
  # controls cost. A separate access key protects the Hindsight API itself.
  sops.secrets."hindsight-access-key" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
  };
  sops.secrets."9router-api-key" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
  };
  # Same credential as COMMANDCODE_API_KEY inside hermes-extra, lifted to its
  # own scalar because the Hindsight container cannot read an env blob and
  # reading one key out of a blob is not a sops operation. One value, two
  # entries: rotate both or neither.
  sops.secrets."commandcode-api-key" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
  };

  # Env file for the Hindsight Docker container.
  # HINDSIGHT_API_LLM_* drives fact extraction and reflection.
  sops.templates."hindsight.env" = {
    # Restart the container on the same switch that re-renders this file, so a
    # rotation lands in the server and the gateways together instead of
    # leaving them disagreeing about the key.
    restartUnits = [ "hindsight.service" ];
    # NOTE: `content` is a sops TEMPLATE, not Nix -- a `#` line inside the string
    # lands in the rendered .env file. Comments go here, outside it.
    #
    # Reranker chain (recall: candidates sorted before the final cut):
    #   member 0  typesafe  Jev on CommandCode System One -- 300 candidates in
    #                       ~1.5s, against ~28s for the local cross-encoder on CPU.
    #   member 1  rrf       passthrough, keeps the fusion order. A Jev outage
    #                       degrades the ranking instead of failing the recall.
    # Only these two members are built; the local model is never loaded.
    #
    # Failover timing: member 1 is tried only after member 0 has raised. One
    # attempt, no retries (MAX_RETRIES=0), and the attempt is bounded by the
    # per-phase 8s timeout -- measured 8.7s for the whole chain when Jev
    # accepts the connection and never answers. A retry would add a second
    # attempt's timeout to that, so the bound would be budget + timeout and
    # could reach 16s; MAX_RETRIES=0 is what keeps it under 10s. A transient
    # Jev error therefore degrades this one recall to fusion order instead of
    # retrying.
    content = ''
      HINDSIGHT_API_LLM_PROVIDER=openai
      HINDSIGHT_API_LLM_API_KEY=${config.sops.placeholder."9router-api-key"}
      HINDSIGHT_API_LLM_MODEL=hermes-agent
      HINDSIGHT_API_LLM_BASE_URL=http://127.0.0.1:20128/v1
      HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension
      HINDSIGHT_API_TENANT_API_KEY=${config.sops.placeholder."hindsight-access-key"}
      HINDSIGHT_CP_ACCESS_KEY=${config.sops.placeholder."hindsight-access-key"}
      HINDSIGHT_CP_DATAPLANE_API_URL=http://127.0.0.1:8888
      HINDSIGHT_API_RERANKER_PROVIDER=typesafe
      HINDSIGHT_API_RERANKER_TYPESAFE_API_KEY=${config.sops.placeholder."commandcode-api-key"}
      HINDSIGHT_API_RERANKER_TYPESAFE_MODEL=typesafe/jev
      HINDSIGHT_API_RERANKER_TYPESAFE_BASE_URL=https://api.commandcode.ai/provider
      HINDSIGHT_API_RERANKER_1_PROVIDER=rrf
      HINDSIGHT_API_RERANKER_TYPESAFE_TIMEOUT=8
      HINDSIGHT_API_RERANKER_MAX_RETRIES=0
    '';
  };

  # Env file for Hermes gateways so the native Hindsight provider knows
  # where the self-hosted server lives. Env vars override
  # ~/.hermes/hindsight/config.json and take priority — which is exactly why
  # that file was deleted on 2026-12-04 (task t_35d3f8e5): it held a plaintext
  # copy of the same key, so sops rotation silently did nothing. Do not
  # recreate it; `hermes memory setup hindsight` writes it, and it is the
  # second source of truth this comment exists to prevent. Set values here or
  # in .env instead.
  sops.templates."hermes-hindsight.env" = {
    # The gateways restart when this renders differently — that is what makes a
    # sops rotation actually rotate the agent. Without it the file changes on
    # disk and every gateway keeps its old key in memory until something else
    # restarts it (found 2026-12-04, task t_35d3f8e5).
    restartUnits = [
      "hermes-agent.service"
      "hermes-gateway-atlas.service"
      "hermes-gateway-dossier.service"
    ];
    # NO HINDSIGHT_AUTO_RECALL / HINDSIGHT_AUTO_RETAIN in this render, deliberately.
    # The module seeds stateDir/.hermes/.env from it, and every profile's dotenv /
    # get_secret() fall-through reaches it -- which is how the workers get the KEY
    # without their own .env carrying one. Putting the auto-flags in the same file
    # therefore armed auto-recall and auto-retain on every worker (found 2026-12-06);
    # only mastermind should have them. They live in
    # services.hermes-agent.environment instead.
    #
    # NOTE: `content` is a sops TEMPLATE, not Nix -- a `#` line inside the string
    # lands in the rendered .env file. Comments go here, outside it.
    content = ''
      HINDSIGHT_MODE=cloud
      HINDSIGHT_API_URL=http://127.0.0.1:8888
      HINDSIGHT_API_KEY=${config.sops.placeholder."hindsight-access-key"}
      HINDSIGHT_BANK_ID=hermes-agent
      HINDSIGHT_RECALL_BUDGET=mid
    '';
  };

  # ── one source of truth: kill the plaintext config.json ──────────────────
  # `hermes memory setup hindsight` writes $HERMES_HOME/hindsight/config.json,
  # and _load_config() returns that file INSTEAD of the environment whenever it
  # exists — so a plaintext key there silently outranks sops and a rotation does
  # nothing. Removed declaratively (not by hand) so it cannot come back: any
  # future `hermes memory setup` recreation is deleted again on the next switch.
  # Activation runs before units restart, so the gates come back up on the env
  # file below, never on a key that is already gone.
  system.activationScripts.hermes-hindsight-plaintext = lib.stringAfter [ "users" ] ''
    for d in /var/lib/hermes/.hermes /var/lib/hermes/.hermes/profiles/*; do
      f="$d/hindsight/config.json"
      if [ -f "$f" ]; then
        rm -f "$f"
        echo "hermes-hindsight: removed plaintext $f (sops is the only source)"
      fi
    done
  '';

  # Search and save for coding agents on other machines, over SSH, so the key stays here.
  environment.systemPackages = [
    (pkgs.writeShellScriptBin "memory-bridge" ''
      exec ${pkgs.python3}/bin/python3 ${./memory-bridge.py} "$@"
    '')
  ];

  systemd.services.hindsight = {
    description = "Hindsight Agent Memory (self-hosted, embedded pg0)";
    after = [ "network.target" "docker.service" "9router.service" ];
    requires = [ "docker.service" ];
    wants = [ "9router.service" ];
    wantedBy = [ "multi-user.target" ];

    serviceConfig = {
      Type = "simple";
      EnvironmentFile = config.sops.templates."hindsight.env".path;
      ExecStartPre = "-${pkgs.docker}/bin/docker rm -f hindsight";
      ExecStart = "${pkgs.docker}/bin/docker run --rm --name hindsight --network host --env-file ${config.sops.templates."hindsight.env".path} -v hindsight-data:/home/hindsight/.pg0 ghcr.io/vectorize-io/hindsight:latest";
      ExecStop = "-${pkgs.docker}/bin/docker stop hindsight";
      Restart = "always";
      RestartSec = 10;
    };
  };
}
