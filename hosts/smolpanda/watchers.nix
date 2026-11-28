{ config, lib, pkgs, gws-cli, ... }:

# ── Proactive watchers ───────────────────────────────────────────────────────
# Deterministic polling, LLM triage. The checkers are plain Python that print
# nothing when nothing crossed a threshold; only then does a batch POST to the
# Hermes gateway, which wakes a session with the `proactive-wire` skill. No LLM
# is ever woken just to discover there is nothing to say.
#
# Why this lives in the flake and not in ~/.hermes/scripts: cron scripts edited
# in place get silently reverted by the next activation (that cost a full day
# on the quota card, 2026-11-15). The deployed copy is generated from here.
#
# Why the per-route HMAC secret is NOT a sops secret: it only ever authenticates
# a POST from this host to 127.0.0.1:8644. Generating it once into the runtime
# dir keeps it out of the nix store and out of the sops recipient set, and
# rotation is "delete the file, restart hermes-watchers-setup".
#
# Runtime state is NOT managed: /var/lib/hermes/watchers/{state,jobs.d} belong
# to the agent, and jobs.d is how a chat-stated deadline becomes a durable job.
let
  role = config.services.server-role;
  watchersDir = "/var/lib/hermes/watchers";
  binDir = "${watchersDir}/bin";
  secretFile = "${watchersDir}/webhook-secret";
  subsFile = "/var/lib/hermes/.hermes/webhook_subscriptions.json";

  # Route definitions consumed by the webhook adapter's dynamic-route loader
  # (webhook_subscriptions.json is hot-reloaded on every POST, so a route
  # change needs no gateway restart — only platforms.webhook.enable does).
  routeDefs = {
    proactive-notify = {
      description = "Proactive watcher findings that must ping d9s (deadlines, burn, CVE, calendar).";
      events = [ "proactive" ];
      prompt = ''
        [PROACTIVE_WATCHER_BATCH] route=proactive-notify channel=#notifications

        Findings from the deterministic watchers (already deduplicated and
        threshold-filtered — do not re-derive them):

        {message}

        Follow the proactive-wire skill, Mode 2, then rewrite every line under
        the copy contract below. The message MUST begin with
        <@384880233288957952> on its FIRST line only, never repeated on later
        lines. If nothing survives the checks, reply exactly NO_REPLY.

        --- COPY CONTRACT (authoritative, from the proactive-copy skill) ---
        ${builtins.readFile ./watchers/proactive-copy/SKILL.md}
      '';
      skills = [ "proactive-wire" ];
      deliver = "discord";
      deliverChatId = "1534949397044138045";
    };
    proactive-digest = {
      description = "Proactive digest items (tech news, releases, local events). Never pings.";
      events = [ "proactive" ];
      prompt = ''
        [PROACTIVE_WATCHER_BATCH] route=proactive-digest channel=#digest

        Digest findings (already deduplicated):

        {message}

        Follow the proactive-wire skill, Mode 2, then rewrite every line under
        the copy contract below. Do NOT include <@384880233288957952> anywhere in
        the reply. One line per item, no preamble. If nothing is worth reading,
        reply exactly NO_REPLY.

        --- COPY CONTRACT (authoritative, from the proactive-copy skill) ---
        ${builtins.readFile ./watchers/proactive-copy/SKILL.md}
      '';
      skills = [ "proactive-wire" ];
      deliver = "discord";
      deliverChatId = "1535299554084397231";
    };
  };

  # Google Workspace CLI. Fetched from upstream's flake (not nixpkgs) and pinned
  # to the revision whose binary is already on the upstream cache, so this is a
  # download, not a Rust build. The skill's google_api.py finds it via
  # `shutil.which("gws")` and authenticates with $HERMES_HOME/google_token.json
  # (passed through GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE), so no separate
  # `gws auth login` is needed.
  gwsPkg = gws-cli.packages.${pkgs.stdenv.hostPlatform.system}.default;

  # Rendered as Python because the secret is only known at runtime and must
  # never be interpolated into a store path.
  subscriptionsWriter = pkgs.writeText "watchers-subscriptions.py" ''
    import json, os, sys, tempfile

    secret_path, out_path, routes_json = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(secret_path) as fh:
        secret = fh.read().strip()
    if not secret:
        sys.exit("empty webhook secret")

    subs = {}
    for name, cfg in json.loads(routes_json).items():
        subs[name] = {
            "description": cfg["description"],
            "events": cfg["events"],
            "secret": secret,
            "prompt": cfg["prompt"],
            "skills": cfg["skills"],
            "deliver": cfg["deliver"],
            "deliver_extra": {"chat_id": cfg["deliverChatId"]},
            "enabled": True,
        }

    # The file holds per-route HMAC secrets — 0600, atomic replace, never a
    # loose umask window.
    out_dir = os.path.dirname(out_path)
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=".subs.")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(subs, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, out_path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
  '';
in
{
  # ── Webhook platform (loopback only) ────────────────────────────────────
  # The batch runner is the only client. Binding 127.0.0.1 keeps an
  # HMAC-guarded agent-dispatch surface off the tailnet and off the internet.
  services.hermes-agent.settings.platforms.webhook = {
    enabled = true;
    extra = {
      host = "127.0.0.1";
      port = 8644;
      rate_limit = 60;
    };
  };

  # Directories the agent writes into.
  systemd.tmpfiles.rules = [
    "d ${watchersDir}        2770 ${role.user} users - -"
    "d ${binDir}             2770 ${role.user} users - -"
    "d ${watchersDir}/jobs.d 2770 ${role.user} users - -"
    "d ${watchersDir}/state  2770 ${role.user} users - -"
  ];

  # gws: the Google Workspace execution backend for the google-workspace skill
  # and the calendar lane in check_gcal.py.
  environment.systemPackages = [ gwsPkg ];

  # ── Secret + route declarations ─────────────────────────────────────────
  # A oneshot rather than an activation script: it must run after the hermes
  # state dir exists, and it is idempotent so a rotated secret propagates on
  # the next start without touching the gateway (dynamic routes hot-reload).
  systemd.services.hermes-watchers-setup = {
    description = "Install proactive-watcher webhook secret + route subscriptions";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      RemainAfterExit = true;
      UMask = "0077";
    };
    script = ''
      set -eu
      SECRET_FILE="${secretFile}"
      if [ ! -s "$SECRET_FILE" ]; then
        # 48 bytes of urlsafe entropy — this only guards a loopback POST.
        ${pkgs.python3}/bin/python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$SECRET_FILE"
        chmod 0600 "$SECRET_FILE"
      fi
      ${pkgs.python3}/bin/python3 ${subscriptionsWriter} \
        "$SECRET_FILE" "${subsFile}" \
        ${lib.escapeShellArg (builtins.toJSON routeDefs)}
    '';
  };

  # ── Checkers, batch runner, skill, reflex ───────────────────────────────
  system.activationScripts.hermes-watchers = lib.stringAfter [ "users" ] ''
    dest="${binDir}"
    mkdir -p "$dest"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/watcher_core.py} "$dest/watcher_core.py"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/check_deadlines.py} "$dest/check_deadlines.py"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/check_gcal.py} "$dest/check_gcal.py"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/check_radar.py} "$dest/check_radar.py"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/proactive_batch.py} "$dest/proactive_batch.py"

    # The skill is what turns a batch into judgement. Installed here because a
    # profile reset would otherwise leave the route pointing at a skill that no
    # longer exists — the batch would then run with no instructions at all.
    sk="/var/lib/hermes/.hermes/skills/productivity/proactive-wire"
    mkdir -p "$sk"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/proactive-wire/SKILL.md} "$sk/SKILL.md"

    # The voice half. Separate skill so a copy tweak never risks the triage
    # rules (and vice versa) — the route loads both on every batch.
    ck="/var/lib/hermes/.hermes/skills/productivity/proactive-copy"
    mkdir -p "$ck"
    install -o ${role.user} -g users -m 0660 -D ${./watchers/proactive-copy/SKILL.md} "$ck/SKILL.md"

    # 3-line reflex in the gateway's working directory — the only path AGENTS.md
    # is discovered from here (hermes-work is not a git repo, so the merged
    # directory chain is just the cwd). Never clobber a hand-written AGENTS.md:
    # only write when the file is absent or already ours.
    AGENTS="${config.services.hermes-agent.workingDirectory}/AGENTS.md"
    if [ ! -e "$AGENTS" ] || ${pkgs.gnugrep}/bin/grep -q 'generated by hosts/smolpanda/watchers.nix' "$AGENTS"; then
      install -o ${role.user} -g users -m 0660 -D ${./watchers/AGENTS-proactive.md} "$AGENTS"
    else
      echo "watchers: $AGENTS exists and is not flake-owned — leaving it alone" >&2
    fi
  '';

  # ── The tick ────────────────────────────────────────────────────────────
  # Every half hour plus two extra shots (06:15 morning check, 20:05 end of
  # the workday). Silence is the normal outcome: the batch exits 0 having made
  # zero HTTP calls and woken nothing.
  systemd.services.hermes-proactive-watchers = {
    description = "Poll proactive watchers and wake Hermes only on a finding";
    wants = [ "network-online.target" ];
    after = [ "network-online.target" "docker.service" "hermes-watchers-setup.service" ];
    requires = [ "hermes-watchers-setup.service" ];
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = binDir;
      TimeoutStartSec = "15min";
      Nice = 10;
      # Checkers shell out to docker (the ODS container publishes no host port)
      # and need the NixOS python, not whatever /usr/bin/python3 resolves to.
      Environment = [
        "WATCHERS_DIR=${watchersDir}"
        "WATCHERS_PYTHON=${pkgs.python3}/bin/python3"
        "HERMES_WEBHOOK_PORT=8644"
        # google_api.py (calendar lane) resolves its OAuth token from here.
        "HERMES_HOME=/var/lib/hermes/.hermes"
        "PATH=/run/current-system/sw/bin"
      ];
    };
    script = ''
      exec ${pkgs.python3}/bin/python3 ${binDir}/proactive_batch.py
    '';
  };

  systemd.timers.hermes-proactive-watchers = {
    description = "Proactive watcher tick (:00/:30 plus 06:15 and 20:05 WIB)";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = [ "*:00,30" "06:15" "20:05" ];
      AccuracySec = "30s";
      Persistent = false;
      Unit = "hermes-proactive-watchers.service";
    };
  };
}
