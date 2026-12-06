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

  # Env file for the Hindsight Docker container.
  # HINDSIGHT_API_LLM_* drives fact extraction and reflection.
  sops.templates."hindsight.env" = {
    # Restart the container on the same switch that re-renders this file, so a
    # rotation lands in the server and the gateways together instead of
    # leaving them disagreeing about the key.
    restartUnits = [ "hindsight.service" ];
    content = ''
      HINDSIGHT_API_LLM_PROVIDER=openai
      HINDSIGHT_API_LLM_API_KEY=${config.sops.placeholder."9router-api-key"}
      HINDSIGHT_API_LLM_MODEL=hermes-agent
      HINDSIGHT_API_LLM_BASE_URL=http://127.0.0.1:20128/v1
      HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension
      HINDSIGHT_API_TENANT_API_KEY=${config.sops.placeholder."hindsight-access-key"}
      HINDSIGHT_CP_ACCESS_KEY=${config.sops.placeholder."hindsight-access-key"}
      HINDSIGHT_CP_DATAPLANE_API_URL=http://127.0.0.1:8888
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
