{ config, lib, pkgs, gws-cli, enigma, ... }:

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
  # Same source of truth as hermes.nix: harness content comes from enigma, never from a
  # copy in this repo. The flake passes `enigma` in specialArgs.
  harness = "${enigma}/hermes";
  binDir = "${watchersDir}/bin";
  feedDir = "${watchersDir}/feeds.d";
  secretFile = "${watchersDir}/webhook-secret";
  subsFile = "/var/lib/hermes/.hermes/webhook_subscriptions.json";

  # The two live checkouts the PROOF.md table gate reads working trees from.
  enigmaCheckout = "${role.homeDir}/Fun/Projects/enigma";
  nixConfigDir = "${role.homeDir}/nix-config";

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
        ${builtins.readFile "${harness}/skills-nix/proactive-copy/SKILL.md"}
        (Who he is arrives at the top of the batch at runtime from
        $HERMES_HOME/context/me-digest.md. It is not inlined here: the repo is
        public and personal data must not be committed.)
      '';
      skills = [ "proactive-wire" ];
      deliver = "discord";
      deliverChatId = "1534949397044138045";
    };
    proactive-brief = {
      description = "Morning brief: schedule, free blocks, what is due, burn, and the context behind tomorrow's work.";
      events = [ "proactive" ];
      prompt = ''
        [PROACTIVE_MORNING_BRIEF] channel=#notifications

        Below are the facts a deterministic collector pulled from his calendar,
        the Notion ODS and the timesheet rollup, in one pass, five minutes ago.
        Every figure in them is already verified. Do not recompute any of it.

        {message}

        Write the brief he reads with his first coffee. Structure it as:

        1. ONE opening line naming what today actually is. If the schedule is
           light, say so plainly. If it is heavy, say what is doing the damage.
        2. SCHEDULE as short bullets: each event with time and what it is. Then
           one line naming the real working blocks (use the "free:" lines; if a
           block is big enough to hold a task, say which task fits it).
        3. DUE as short bullets. Lead with anything OVERDUE or DUE TODAY. Name the
           project it belongs to.
        4. THE PART THAT IS NOT IN THE FACTS. This is the reason the brief exists.
           Use your tools to add what the collector could not know:
           - `hindsight_recall` for anything he said about the project, the person
             or the deadline that changes how he should walk into it.
           - `mcp__notion__API_retrieve_a_page` ONLY if a specific task needs its
             full detail; never list a database.
           Tell him the thing he would not have thought to ask: a person he needs
           to chase before that meeting, a decision blocking the task that is due
           today, a risk in the CONTEXT descriptions, an estimate that cannot
           hold. Cite the task, person or date you are basing it on.
        5. One closing line: the single thing to do first, and why.

        Rules: facts frozen, no invented figures. If a section is empty say so in
        one short clause, never pad it. No em dashes, no semicolons joining
        independent clauses. Markdown is required: bold the one figure that
        matters per line, italics for a status. Write like his assistant, warm
        and brief, not like a dashboard. Cap the whole thing at about 15 lines.

        The message MUST begin with <@384880233288957952> INLINE at the start of
        the opening sentence, never alone on its own line. Follow the
        proactive-copy skill for voice. Put burn findings under their own short
        heading, not under "Not in the facts".
      '';
      skills = [ "proactive-wire" "proactive-copy" ];
      # The brief is the only route that must call hindsight_recall, and the
      # provider's tools are only exposed when "memory" is in the resolved
      # toolset list. hermes-webhook keeps the safe core (web/vision/clarify).
      toolsets = [ "hermes-webhook" "memory" ];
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
        ${builtins.readFile "${harness}/skills-nix/proactive-copy/SKILL.md"}
        (Who he is arrives at the top of the batch at runtime from
        $HERMES_HOME/context/me-digest.md. It is not inlined here: the repo is
        public and personal data must not be committed.)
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
        # Per-route toolset override; omitted when the route does not set one so
        # the route keeps the constrained hermes-webhook default.
        if cfg.get("toolsets"):
            subs[name]["toolsets"] = cfg["toolsets"]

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
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/watcher_core.py "$dest/watcher_core.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/check_deadlines.py "$dest/check_deadlines.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/check_gcal.py "$dest/check_gcal.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/check_radar.py "$dest/check_radar.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/check_briefing.py "$dest/check_briefing.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/check_horizon.py "$dest/check_horizon.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/proactive_batch.py "$dest/proactive_batch.py"
    install -o ${role.user} -g users -m 0660 -D ${harness}/scripts/nix-installed/brief_run.py "$dest/brief_run.py"

    # Personal context (his model, curated deadlines) lives here. The flake creates
    # the directory and nothing else: the repo is public, so no personal data is
    # ever shipped from it.
    ctxdir="/var/lib/hermes/.hermes/context"
    install -d -o ${role.user} -g users -m 0750 "$ctxdir"

    # Default interest feeds. Shipped with the flake so a fresh host reports
    # something on day one; jobs.d stays the runtime place for per-request watches.
    fdest="${feedDir}"
    mkdir -p "$fdest"
    # Prune feeds removed from the flake: activation only ever installs, so a
    # renamed or deleted feed would otherwise keep reporting from a stale file.
    for f in "$fdest"/*.json; do
      [ -e "$f" ] || continue
      [ -e "${harness}/feeds/$(basename "$f")" ] || rm -f "$f"
    done
    for f in ${harness}/feeds/*.json; do
      install -o ${role.user} -g users -m 0660 -D "$f" "$fdest/$(basename "$f")"
    done

    # The skill is what turns a batch into judgement. Installed here because a
    # profile reset would otherwise leave the route pointing at a skill that no
    # longer exists — the batch would then run with no instructions at all.
    sk="/var/lib/hermes/.hermes/skills/productivity/proactive-wire"
    mkdir -p "$sk"
    install -o ${role.user} -g users -m 0660 -D ${harness}/skills-nix/proactive-wire/SKILL.md "$sk/SKILL.md"

    # The voice half. Separate skill so a copy tweak never risks the triage
    # rules (and vice versa) — the route loads both on every batch.
    ck="/var/lib/hermes/.hermes/skills/productivity/proactive-copy"
    mkdir -p "$ck"
    install -o ${role.user} -g users -m 0660 -D ${harness}/skills-nix/proactive-copy/SKILL.md "$ck/SKILL.md"

    # 3-line reflex in the gateway's working directory — the only path AGENTS.md
    # is discovered from here (hermes-work is not a git repo, so the merged
    # directory chain is just the cwd). Never clobber a hand-written AGENTS.md:
    # only write when the file is absent or already ours.
    AGENTS="${config.services.hermes-agent.workingDirectory}/AGENTS.md"
    if [ ! -e "$AGENTS" ] || ${pkgs.gnugrep}/bin/grep -q 'generated by hosts/smolpanda/watchers.nix' "$AGENTS"; then
      install -o ${role.user} -g users -m 0660 -D ${harness}/instructions/AGENTS-proactive.md "$AGENTS"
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

  # The morning brief is its own unit: it must always speak, and it is the one
  # lane allowed a real agent turn. Sharing the watcher service would drag both
  # properties into the silence-first batch runner.
  systemd.services.hermes-morning-brief = {
    description = "Morning brief: schedule, due work, burn, and context";
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = binDir;
      Environment = [
        "WATCHERS_DIR=${watchersDir}"
        "WATCHERS_PYTHON=${pkgs.python3}/bin/python3"
        "HERMES_WEBHOOK_PORT=8644"
        "HERMES_HOME=/var/lib/hermes/.hermes"
        "PATH=/run/current-system/sw/bin"
      ];
    };
    script = ''
      exec ${pkgs.python3}/bin/python3 ${binDir}/brief_run.py
    '';
  };

  systemd.timers.hermes-morning-brief = {
    description = "Morning brief at 06:30 WIB";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 06:30:00";
      AccuracySec = "1min";
      # If the box was off at 06:30 he still wants the brief when it comes up.
      Persistent = true;
      Unit = "hermes-morning-brief.service";
    };
  };

  systemd.timers.hermes-proactive-watchers = {
    description = "Proactive watcher tick (every :00 and :30 WIB)";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = [ "*:00,30" ];
      AccuracySec = "30s";
      Persistent = false;
      Unit = "hermes-proactive-watchers.service";
    };
  };

  # ── The watcher suite, run by something other than memory ───────────────
  # selftest.py gated every review of the deadline-lane change by hand, and the
  # 43-pages-in-44-days defect shipped past it anyway because nobody ran it on a
  # schedule. Green meant someone remembered. Same shape as hermes-db-integrity:
  # oneshot + timer, silent when green, and a non-zero exit surfaces in
  # `systemctl --failed` instead of scrolling past in a journal.
  #
  # Tests the harness content the flake will install, using the suite's own
  # resolution order (WATCHERS_BIN, then $ENIGMA/hermes/scripts/nix-installed,
  # then alongside, then deployed). Do NOT pin WATCHERS_BIN at binDir here: the
  # suite says in its own header that source-first is on purpose, because a gate
  # that tests the deployed copies tests yesterday's code. Pointing it at binDir
  # would go red for the whole window between a commit and the switch, which is
  # a true-but-useless signal and exactly the "trains him to scroll past"
  # failure this card exists to kill.
  systemd.services.hermes-watchers-selftest = {
    description = "Run the proactive-watcher test suite against the harness enigma ships";
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = watchersDir;
      TimeoutStartSec = "5min";
      Environment = [
        "ENIGMA=${enigma}"
        "HERMES_HOME=/var/lib/hermes/.hermes"
        "PATH=/run/current-system/sw/bin"
      ];
      # The suite lives in this repo (it is a developer gate, not harness
      # content); only the code under test comes from enigma.
      ExecStart = "${pkgs.python3}/bin/python3 ${./watchers/selftest.py}";
      Restart = "no";
    };
  };

  systemd.timers.hermes-watchers-selftest = {
    description = "Nightly watcher test suite";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 04:37:00";
      Persistent = true;
      RandomizedDelaySec = "5m";
      Unit = "hermes-watchers-selftest.service";
    };
  };

  # ── PROOF.md's sha table, checked by something other than memory ────────
  # proof_table.py derives the table from the `install -D` rules in this host's
  # hermes.nix/watchers.nix and exits 1 when hermes/PROOF.md disagrees. Written
  # to kill the hand-copied table, but nothing ran it, so a stale row was still
  # only a red build if a human remembered — the failure the generator exists to
  # kill. Same shape as hermes-watchers-selftest: oneshot + timer, prints one
  # line when green, and a non-zero exit surfaces in `systemctl --failed`.
  #
  # BOTH repos are the LIVE working trees, deliberately, and the script is run
  # out of the enigma checkout rather than a store copy:
  #   - it reads nix-config's install rules, so it has to see the file he just
  #     edited, before the switch and before the lock bump;
  #   - --check compares against the enigma bytes those rules point at, so a
  #     table committed stale goes red in the commit-to-switch window. That is
  #     the correct signal, which is exactly why this must not depend on a switch.
  # A store-path copy would test the last locked revision against itself and stay
  # green through the drift it is here to catch.
  #
  # Paths are passed explicitly instead of defaulting to ~: `--nix-config` is the
  # only argument the script takes, and the WorkingDirectory is the enigma
  # checkout the flake input tracks (it resolves hermes/PROOF.md from its own
  # location, but naming the checkout keeps the intent readable and cwd-correct
  # if that ever stops being true).
  #
  # If the checkout predates the script, python exits 2 and the unit goes red
  # saying so. Left loud on purpose: a ConditionPathExists here would turn "the
  # gate cannot run" into a silent skip, which is the habit this card kills.
  systemd.services.hermes-proof-table = {
    description = "Check that PROOF.md's generated sha table matches the nix install rules";
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = enigmaCheckout;
      TimeoutStartSec = "2min";
      Environment = [ "PATH=/run/current-system/sw/bin" ];
      ExecStart = "${pkgs.python3}/bin/python3 ${enigmaCheckout}/hermes/scripts/proof_table.py --check --nix-config ${nixConfigDir}";
      Restart = "no";
    };
  };

  systemd.timers.hermes-proof-table = {
    description = "Nightly PROOF.md table consistency check";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 04:47:00";
      Persistent = true;
      RandomizedDelaySec = "5m";
      Unit = "hermes-proof-table.service";
    };
  };
}
