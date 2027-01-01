{ config, lib, pkgs, upkgs, d365fo-mcp, ariadne, enigma, ... }:

let
  # The flake checkout the rebuild unit copies and switches. Named, not repeated.
  hermesDir = "/home/smolpanda/nix-config";

  # THE HARNESS SOURCE OF TRUTH. Every file this host installs as harness content --
  # personas, instructions, nix-owned skills, watcher scripts, feeds -- is read from the
  # enigma flake input, not from a copy in this repo. One binding so there is one place
  # to change if the layout moves, and so a stray `./file` reference is easy to spot.
  #
  # This is why the rebuild must FETCH: the input is git+ssh with a read-only key, so a
  # switch deploys a committed, fetched revision rather than a local working copy.
  harness = "${enigma}/hermes";

  # ── Shared skills: ONE read-only copy, built from the enigma input ────────
  # The list is the whole decision: a skill is shared when it is listed here and
  # then exposed to every profile through skills.external_dirs. Phase 3 of the
  # ariadne migration starts with `ariadne` alone; the other shared d365fo skills
  # follow in Phase 5 once the old local copies are archived.
  #
  # Why not copy into each profile's skills/ instead: a local copy of the same
  # name WINS over an external one and is silently used, so a copied skill would
  # shadow every future update of this tree. Nothing here is writable at runtime
  # either, which is the point — the file in the store cannot drift from enigma.
  sharedSkillNames = [ "ariadne" ];
  sharedSkills = pkgs.runCommand "hermes-skills-shared" { } ''
    mkdir -p $out
    for s in ${lib.concatStringsSep " " sharedSkillNames}; do
      if [ ! -d "${enigma}/skills/$s" ]; then
        echo "shared skill '$s' is not in the enigma input at ${enigma}/skills/$s" >&2
        exit 1
      fi
      cp -a "${enigma}/skills/$s" "$out/$s"
    done
  '';

  # ── Shared D365FO skills: TWO profiles only, and the same read-only shape ──
  # Same way of building as sharedSkills, a second list and a second tree, because
  # these are NOT for every profile: only mastermind and atlas do D365FO work, and
  # the other five would carry eight more skill descriptions in every prompt for
  # nothing. The list is the whole decision here too.
  #
  # Eight names come from ${enigma}/skills/, one (`d365fo-smolpanda`) from
  # ${enigma}/hermes/shared-skills/. A missing folder in either place fails the
  # BUILD, not a runtime lookup: a switch that silently dropped a skill would look
  # like a working gateway until an agent needed it.
  #
  # Nothing is local to a profile: a local copy of the same name WINS over an
  # external one and silently hides every future update of this tree, which is why
  # the activation archives the local copies (see archive-d365fo-skill.py and the
  # sharedD365foSkillNames list below).
  d365foSharedSkillNames = [
    "d365fo-architect"
    "d365fo-developer"
    "d365fo-fdd-delivery"
    "d365fo-forms"
    "d365fo-report-diagnostic"
    "d365fo-ssrs"
    "d365fo-toolchain"
    "d365fo-ude-debug"
  ];
  # The one skill that lives in enigma's `hermes/shared-skills/` (a server-only page
  # about what this host can and cannot do), not in `skills/`.
  d365foSharedServerSkillNames = [ "d365fo-smolpanda" ];
  # Every name the archive step and the post-switch check care about: the eight from
  # `skills/` plus the server page. One list, so a name cannot be shared and
  # unarchive-checked by someone reading two different places.
  sharedD365foSkillNames = d365foSharedSkillNames ++ d365foSharedServerSkillNames;
  sharedD365foSkills = pkgs.runCommand "hermes-skills-shared-d365fo" { } ''
    mkdir -p $out
    for s in ${lib.concatStringsSep " " d365foSharedSkillNames}; do
      if [ ! -d "${enigma}/skills/$s" ]; then
        echo "shared skill '$s' is not in the enigma input at ${enigma}/skills/$s" >&2
        exit 1
      fi
      cp -a "${enigma}/skills/$s" "$out/$s"
    done
    for s in ${lib.concatStringsSep " " d365foSharedServerSkillNames}; do
      if [ ! -d "${enigma}/hermes/shared-skills/$s" ]; then
        echo "shared skill '$s' is not in the enigma input at ${enigma}/hermes/shared-skills/$s" >&2
        exit 1
      fi
      cp -a "${enigma}/hermes/shared-skills/$s" "$out/$s"
    done
  '';

  # A FIXED path, not the store path, is what goes into external_dirs. The store
  # path changes on every rebuild of this tree, and the worker profiles' config
  # files are CLI-owned — a store path written into them would be a literal that
  # drifts every time the skill changes. /etc/hermes/shared-skills is a symlink
  # that Nix repoints on switch, so the value in every config stays correct
  # across rebuilds. The Hermes loader resolves it and checks is_dir, so a symlink
  # is followed like any other path.
  sharedSkillsPath = "/etc/hermes/shared-skills";

  # The fixed path of the D365FO tree, same reasoning. It is a SECOND /etc entry so
  # the two lists can move independently: a shared `ariadne` update points at this
  # one's sibling, and a d365fo skill update points at this one, without the other
  # moving.
  sharedD365foSkillsPath = "/etc/hermes/shared-skills-d365fo";

  # sharedSkillsEpoch: hash of the shared skills tree, so a new version of a skill
  # restarts the gateways the same way a new binary or SOUL does. A gateway reads
  # the skill index at session start; without this, an updated skill would only
  # be seen by sessions that start after somebody happened to restart it.
  sharedSkillsEpoch = builtins.substring 0 8
    (builtins.baseNameOf (builtins.unsafeDiscardStringContext "${sharedSkills}"));

  # sharedD365foSkillsEpoch: its own epoch part, for the same reason, and only the
  # units of the two profiles that get this tree carry it (atlas's gateway and the
  # default gateway). A profile that does not get this tree must NOT have
  # this in its epoch: its unit would restart for a tree it never reads.
  sharedD365foSkillsEpoch = builtins.substring 0 8
    (builtins.baseNameOf (builtins.unsafeDiscardStringContext "${sharedD365foSkills}"));

  # ── Per-profile skills: one read-only tree, built from the enigma input ────
  # Skills a single profile gets and no other: the folder `profile-skills/<name>/`
  # in the copy, walked as a whole. Nothing is listed by name here, so nix-config
  # never names a skill. Only a profile that has such a folder is handed an entry
  # in its `skills.external_dirs` -- see profileSkillsFor below.
  #
  # profileSkillsFor is the whole decision. A profile with a folder gets its tree;
  # a profile without one is not built and gets no entry anywhere, so no other
  # profile can see these skills. The folder is walked, never enumerated by name.
  profileSkillsFor = [ "dossier" ];
  profileSkillsTree = profile:
    pkgs.runCommand "hermes-profile-skills-${profile}" { } ''
      if [ ! -d "${enigma}/hermes/profile-skills/${profile}" ]; then
        echo "no profile-skills/${profile} directory in the enigma input" >&2
        exit 1
      fi
      mkdir -p $out
      cp -a "${enigma}/hermes/profile-skills/${profile}/." "$out/"
    '';

  # Each profile's own settings file (and gateway defaults), likewise from the copy.
  profileSettingsFile = profile:
    "${enigma}/hermes/profile-config/${profile}.json";
  profileGatewayFile = profile:
    "${enigma}/hermes/profile-config/${profile}.gateway.json";

  # profileSkillsEpoch: hash of the profile skills tree(s), so a new version restarts
  # the gateway that serves that skill. Same reason as sharedSkillsEpoch: a gateway
  # reads the skill index at session start. Derived from the built trees, so a new
  # or changed folder moves it with no hand counter.
  profileSkillsEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (lib.concatStringsSep "-" (map (p: builtins.baseNameOf
      (builtins.unsafeDiscardStringContext "${profileSkillsTree p}")) profileSkillsFor)));

  # Igris starts a fresh chat in every channel at 03:00; threads and direct messages
  # are never reset. gateway.json, because config.yaml has no reset rule per chat type.
  resetRules = pkgs.writeText "hermes-reset-rules.json" (builtins.toJSON {
    reset_by_type.group = { mode = "daily"; at_hour = 3; };
  });

  # profileSettingsEpoch: hash of the two settings files plus the patcher, for the
  # same reason as copilotRetireEpoch: a profile's config.yaml and gateway.json are
  # written at activation, AFTER restartTriggers hashes them, so the epoch is what
  # makes the running gateway re-read them. The per-profile entry patcher is folded
  # in as well: its fixed path never changes, so an edited patcher would otherwise
  # ship without a restart.
  profileSettingsEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (lib.concatStringsSep "-" (map (p: builtins.toString (builtins.readFile (profileSettingsFile p))
      + builtins.toString (builtins.readFile (profileGatewayFile p))) profileSkillsFor)
     + builtins.toString (builtins.readFile ./profile-settings.py)
     + builtins.toString (builtins.readFile ./add-external-skill-dir.py)));

  # A FIXED path, not the store path, for the same reason as sharedSkillsPath: the
  # store path changes on every rebuild of this tree, and a profile's config.yaml
  # is CLI-owned -- a literal path written into it would drift on every rebuild.
  profileSkillsPath = profile: "/etc/hermes/profile-skills/${profile}";

  # The python the two profile-settings patchers run on: PyYAML is required, because
  # "is it there already" is decided on the PARSED yaml (the CLI writes channel ids
  # as numbers and wraps long prompts over several lines, so the text legitimately
  # differs from what was declared). The system python3 has no PyYAML.
  pySettings = pkgs.python3.withPackages (ps: [ ps.pyyaml ]);

  # ── Assembled SOUL.md, one per profile ───────────────────────────────────
  # Every profile's SOUL is hermes/personas/_shared.md + a blank line + its own
  # <profile>-SOUL.md. Assembled HERE rather than committed pre-joined so the
  # shared block has exactly one source: if it lived in each file, seven copies
  # would drift and nothing would notice.
  #
  # `install` copies these, so the mode/owner below still apply and the content
  # stays byte-identical to what this derivation produced -- which is what the
  # build proof compares against.
  personas = "${harness}/personas";
  sharedSoul = builtins.readFile "${personas}/_shared.md";
  soulFor = name: builtins.toFile "SOUL-${name}.md"
    (sharedSoul + "\n" + builtins.readFile "${personas}/${name}-SOUL.md");
  soulProfiles = [ "atlas" "dossier" "eris" "janus" "nix" "pandr" ];
  descriptions = builtins.fromJSON (builtins.readFile "${personas}/descriptions.json");
  profileMetaFor = name: builtins.toFile "profile-${name}.yaml"
    (builtins.toJSON { description = descriptions.${name}; description_auto = false; } + "\n");

  # The Hindsight endpoint, defined once. The gateway config and the post-switch
  # verifier both read it from here, so "what the option says" and "what the check
  # expects" cannot drift -- which is the whole point of passing it as an argument
  # instead of having the script re-read the generated config.yaml.
  hindsightApiUrl = "http://127.0.0.1:8888";

  # Same reasoning as the URL: the bank the verifier probes is the bank the config
  # sets, both from here, so a renamed bank moves the check with it.
  hindsightBankId = "hermes-agent";


  # One-line Discord notice helper. It takes a shell EXPRESSION, not a pre-quoted
  # literal: lib.escapeShellArg would single-quote the message and the
  # systemd-provided $SERVICE_RESULT / $EXIT_STATUS would then be posted verbatim
  # instead of expanding. So the caller passes a double-quoted string.
  hermesSend = "--to \"discord:${gateNoticeChannel}\" --quiet";

  # What the rollback timer runs if the post-check never reports success.
  rollbackScript = "${./rollback-to-recorded-generation.sh}";

  # Discord channel for operator-facing notices (gate bypasses, dirty switches).
  # Same channel post-commit uses; one place to look for "something was bypassed".
  gateNoticeChannel = "1534949397044138045";

  # Post-switch verification, run as root by the rebuild oneshot. Kept as a file
  # rather than inline so it can be tested on its own -- the three defects in the
  # first attempt (root instead of the gateway's user, a text-grep pass test, and
  # reading the API URL from /proc environ where it never appears) were all found
  # by running it, not by reading it.
  postSwitch = ./hindsight-post-switch.py;

  # ariadneEpoch: the store hash of the ariadne binary, used to derive
  # HERMES_CONFIG_EPOCH instead of hand-incrementing a counter.
  #
  # An MCP stdio child is spawned ONCE per gateway process, so a new binary does
  # not reach a running gateway until that gateway restarts. The epoch trick
  # forces the restart by changing the unit env. It only works if someone
  # remembers to bump a number — and on 2026-11-16 nobody did: one session
  # committed a bump the working tree already carried, the commit held only
  # flake.lock, the unit was unchanged, systemd correctly did not restart, and
  # the gateway kept serving a four-hour-old binary. Deriving the token from the
  # artifact removes the bookkeeping entirely: new binary, new hash, restart.
  #
  # Renamed from d365foEpoch on 2026-12-24: the d365fo-mcp MCP server is off in
  # both profiles that had it, so nothing spawns a child any more — but the
  # `ariadne` CLI is installed as a normal package, and a session started before
  # the switch still carries the pre-switch PATH. The epoch restart is what makes
  # the new CLI visible without asking anyone to log out.
  ariadneEpoch = builtins.substring 0 8
    (builtins.baseNameOf (builtins.unsafeDiscardStringContext
      "${ariadne.packages.${pkgs.stdenv.hostPlatform.system}.default}"));

  # pixelAgentsEpoch: RETIRED 2026-11-19 along with the pixel-agents office.
  # Kept as a constant rather than deleted so the three epoch strings in this
  # file stay structurally identical and this comment can explain why it must
  # not come back: a counter that tracks an artifact has to be derived from that
  # artifact. When it was a hand-bumped number, the 2026-11-18 rollout replaced
  # the bridge's store path without changing the epoch, no restart fired, and
  # gateways kept exec'ing a bridge that predated the fix. If the office is ever
  # revived, derive this from the bridge file again (see d365foEpoch above) —
  # do not reintroduce a literal.
  pixelAgentsEpoch = "retired";

  # dispatchGateEpoch: hash of the dispatch-gate plugin source, so editing the
  # plugin forces the gateway restart that makes the new code live.
  #
  # Plugins load ONCE per gateway process, and the dispatcher reads
  # kanban.max_in_progress once when the watcher starts — neither is re-read on
  # a config.yaml rewrite, and restartTriggers cannot hash a file regenerated
  # during activation. Same failure class as d365foEpoch above: derive the token
  # from the artifact that must change instead of remembering a number.
  dispatchGateEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./dispatch-gate/__init__.py
     + builtins.readFile ./dispatch-gate/plugin.yaml));

  # jevGateEpoch: hash of the jev-gate plugin source, for the same reason as
  # dispatchGateEpoch. Plugins load ONCE per gateway process, and the plugin dir
  # is installed by the activation script, which runs AFTER restartTriggers has
  # hashed the dir — so a plugin edit would rewrite the installed files and
  # leave every running gateway on the old code forever. Derived, never a hand
  # counter: edit the plugin, the epoch changes, the three units restart.
  jevGateEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./jev-gate/__init__.py
     + builtins.readFile ./jev-gate/plugin.yaml));

  # The board dispatcher runs in the MAIN gateway only (2026-12-25). Hermes
  # stops the dispatcher watcher at once when HERMES_KANBAN_DISPATCH_IN_GATEWAY
  # is false-y, before it looks at the dispatcher lock — so a worker gateway
  # cannot own board jobs whatever the boot order. Whichever worker gateway won
  # the lock also gave its workers an 800 MB cgroup and stopped answering when a
  # worker's build filled it; the main unit has 4 GB.
  #
  # It sits in the unit env, not in a config.yaml: `hermes kanban create` reads
  # the config flag to warn about nobody picking cards up, and a false value in a
  # worker profile would make that a false alarm.
  #
  # kanbanDispatchOwnerEpoch: hash of that policy, carried by the MAIN gateway's
  # epoch only. The dispatcher watcher that lost the lock at boot returned
  # cleanly and is never respawned (gateway.run._spawn_supervised restarts on an
  # exception only), so the main gateway starts dispatching only once it is
  # restarted. The two worker units restart by themselves — their env changed.
  # The main unit's env has to move for it, and this token is that move.
  # Derived, never a hand counter: change workerDispatchEnv, the epoch follows.
  workerDispatchEnv = { HERMES_KANBAN_DISPATCH_IN_GATEWAY = "0"; };
  kanbanDispatchOwnerEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.toJSON workerDispatchEnv));

  # copilotRetireEpoch: hash of the copilot-retirement patcher, for the same
  # reason as the others. atlas/config.yaml is written by the activation script
  # AFTER restartTriggers hashes it, so a switch that retires a provider pin
  # would otherwise leave the running atlas gateway on the old model forever.
  # Derived, never hand-bumped: edit the script, the epoch changes, the
  # gateway restarts.
  copilotRetireEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./retire-copilot.py));

  # workerVisionEpoch: hash of the patcher that sets the worker vision pin, for the
  # same reason as the others. `auxiliary.vision` in the worker profiles' config.yaml
  # files is written by the activation script AFTER restartTriggers hashes those
  # files, and for a profile whose pin does NOT move the settings hash would not
  # change either — so the epoch has to carry the PATCHER, not the settings, or the
  # switch would rewrite config.yaml and leave a running gateway on the old model
  # forever. Derived, never hand-bumped: edit the script, the epoch changes, the
  # gateway restarts.
  workerVisionEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./worker-vision.py));

  # learningPauseEpoch: same reason again. A running gateway keeps learning until it
  # restarts, because skills.* is read once per agent start.
  learningPauseEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./pause-learning.py));

  # NO epoch for the janus plugin pin, deliberately. Every other derived token in this
  # file exists because a long-lived gateway process caches a file that activation
  # rewrites. janus has no gateway unit: the gate hook runs `hermes --profile janus` per
  # call and the dispatcher spawns a worker per card, so every janus process reads
  # config.yaml fresh at startup and picks the pin up on its next run. An epoch here would
  # be a token with no consumer -- it would look like it did something.

  # soulEpoch: hash of the SOUL.md sources, for the same reason as the two epochs
  # above. SOUL.md is listed in restartTriggers, but the activation script WRITES
  # the profile's SOUL.md at install time — after restartTriggers has taken its
  # hashes — so the changed content never triggers anything. Before this existed
  # each profile carried a hand-incremented literal ("5-${...}", "6-${...}") and
  # the counters raced exactly as the d365foEpoch comment warns: a SOUL edit that
  # did not bump a number meant a running gateway kept the old personality in
  # memory forever, silently.
  #
  # To add a new SOUL-steered profile, append its file here. Do not add a literal.
  # default-SOUL.md was missing from this hash until 2026-12-03, so an edit to it
  # never restarted the default gateway — the exact silent-stale-SOUL failure this
  # epoch exists to prevent. It installs to both the default and pandr profiles.
  # Hashes the SOURCES of all eight files (the shared block plus every profile
  # body), so an edit to _shared.md restarts every gateway that reads it -- the
  # failure mode this epoch exists for, now that seven SOULs share one block.
  soulEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (sharedSoul
     + builtins.readFile "${personas}/default-SOUL.md"
     + lib.concatStrings (map (n: builtins.readFile "${personas}/${n}-SOUL.md") soulProfiles)));

  # researchSourcesEpoch: hash of the rsrc SKILL.md, for the same reason as
  # soulEpoch above. Adding a PACKAGE bumps no epoch, so without this a switch
  # that installs `rsrc` would leave every running gateway with the binary on
  # PATH but no skill telling the agent to use it — the tool would sit there
  # invisible until some unrelated restart. A changed skill text or a new skill
  # dir now forces the restart by itself.
  researchSourcesEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.readFile ./research-sources/SKILL.md));

  # ── Auxiliary context compression ──────────────────────────────────────
  # Hoisted into the `let` so the epoch below can hash EXACTLY what settings
  # installs. Two defects this pins down (diagnosed 2026-11-30):
  #
  # 1. MODEL. With auxiliary.compression unset, Hermes falls back to the MAIN
  #    model — `hermes-agent`, which is a 9router COMBO alias, not a model. The
  #    context-length resolver can only read 330,000 off the live catalogue for
  #    that alias (cached in ~/.hermes/context_length_cache.yaml), so the startup
  #    feasibility check auto-lowered the session compression threshold from
  #    500,000 to 330,000 to "keep compression working". Pinning a CONCRETE
  #    model restores a real window (measured 1,000,000) and a cheaper summary.
  #
  # 2. REASONING DEPTH — the actual cause of the recurring timeout. The main
  #    agent runs agent.reasoning_effort = "high", and an auxiliary call with no
  #    explicit effort inherits that depth. A reasoning model emits NOTHING on
  #    the wire while it thinks, and the hygiene/context wait is an INACTIVITY
  #    budget (30 s default), so the silent think phase is indistinguishable
  #    from a hung socket and is killed at exactly 30.0 s. Reproduced live:
  #
  #      ocg/deepseek-v4.1-flash  ctx~200k  effort=high  max_gap  9.62 s  total 15.66 s
  #      ocg/deepseek-v4.1-flash  ctx~330k  effort=high  max_gap 31.11 s  total 35.91 s   <-- killed
  #      ocg/deepseek-v4.1-flash  ctx~330k  effort=none  max_gap  3.31 s  total  7.06 s   <-- fix
  #
  #    All ten combo legs answer in under 18 s at effort=none, so the leg was
  #    never the problem. Summarising is plain extraction; thinking buys nothing
  #    and spends the inactivity window. Do not "fix" this by raising the
  #    timeouts — that hides the silence and makes every pass slower than the
  #    work it does.
  auxCompression = {
    provider = "9router";
    model = "cmc/deepseek/deepseek-v4.1-flash";
    reasoning_effort = "none";
    # Must clear think-free latency at full window: measured TTFT 4.2 s at
    # ~100k and 12.5 s at ~1.2M tokens on this box.
    timeout = 120;
    # Never let the resolver re-derive a bogus window from an alias.
    context_length = 1000000;
  };

  # Idle budgets, raised off the 30 s default for headroom. They stay an
  # INACTIVITY measure, which is why effort=none above is the real fix.
  compressionTimeouts = {
    hygiene_timeout_seconds = 60;
    hygiene_total_ceiling_seconds = 600;
    context_timeout_seconds = 120;
    context_total_ceiling_seconds = 600;
  };

  # auxiliary.vision: hoisted so the epoch below covers it too. Pinned to a
  # CONCRETE cmc leg, not the combo alias or a dead ocg leg (see the comment at
  # the settings site for the history and measurements).
  #
  # 2026-12-24: was cmc/meta/muse-spark-1.3, which 9router now refuses with
  # "not available in your region per Meta's Geographic Use Policy" (503, then a
  # 2-minute model block). Moved to cmc/claude-haiku-5-5; measured the same day
  # to read a small-text screenshot correctly.
  auxVision = {
    provider = "9router";
    model = "cmc/claude-haiku-5-5";
  };

  # compressionEpoch: hash of the two blocks above, for the same reason as
  # dispatchGateEpoch — settings are written into config.yaml at ACTIVATION, after
  # restartTriggers has taken its hashes, so a settings-only change would rewrite
  # the file and leave every running gateway on the old compression model
  # forever. Without this, the fix below would ship silently and the warning
  # would keep appearing. Derived, never a hand counter.
  #
  # auxVision is folded in for the same reason: it was the ocg->cmc repin of
  # 2026-12-17, and a vision model swap that never restarts ships as silently as
  # a compression one.
  compressionEpoch = builtins.substring 0 8 (builtins.hashString "sha256"
    (builtins.toJSON { inherit auxCompression compressionTimeouts auxVision; }));
  # ── Worker gateways (per-profile systemd services) ──────────────────────
  # The 6 worker profiles each run their own gateway so they can connect to
  # Discord as their own bot (mastermind = default profile, managed by
  # services.hermes-agent above). Each service runs the same `hermes` bash
  # wrapper as the mastermind (which exports HERMES_BUNDLED_PLUGINS etc.), but
  # scoped to the worker's HERMES_HOME via `--profile`.
  hermesPkg = config.services.hermes-agent.package;
  # Worker profiles are named after the AGENT (atlas, janus, dossier, nix,
  # pandr, eris), not the role. Exception: Hermes the mastermind runs from
  # the module-managed default profile dir (/var/lib/hermes/.hermes).
  # janus = security/code-review + QA/merge/deploy worker (profile dir renamed
  # back from gate-keeper 2026-08-27, undoing the 2026-08-23 symlink rename;
  # the janus/gate-keeper pair was a single identity with two names).
  # 2026-08-26 (OOM declutter, user decision): nix and pandr gateways
  # disabled — user talks to eris (this bot), atlas (research/plan),
  # and dossier (docs) directly. Their profile dirs stay; re-add by restoring
  # the name here. 2026-08-27: eris gateway under review (1.5GiB RSS — see
  # gateway-usage audit); janus/nix/pandr/gate-keeper are dispatch-only.
  workerProfiles = [
    "atlas"
    "dossier"
  ];
  # ── Ponytail plugin state (intentionally imperative) ────────────────────
  # ponytail (github.com/DietrichGebert/ponytail) is a per-turn ruleset
  # injector, NOT an MCP server — its MCP wrapper cannot enforce every turn,
  # so it lives as a hermes CLI-managed plugin in each profile's state dir,
  # not under settings.mcp_servers or extraPlugins. Intended state per
  # profile (mirror: ~/.config/opencode/agent/<name>.md embeds + global
  # ~/.config/opencode/AGENTS.md):
  #   hermes (mastermind) installed, NOT enabled
  #   dossier             not installed
  #   atlas               installed + enabled
  #   nix                 installed + enabled
  #   janus               installed + enabled
  #   pandr               installed + enabled
  #   eris                installed + enabled
  # Install/enable with:
  #   HERMES_HOME=/var/lib/hermes/.hermes[/profiles/<name>] \
  #     hermes plugins install DietrichGebert/ponytail --enable
  # Ruleset source of truth: ~/Fun/Projects/MCP/ponytail.
  # Authorized Discord users, as an ENV list rather than only the config key.
  #
  # Why both: `discord.allow_from` in config.yaml gates the ADAPTER (intake),
  # but the gateway's own authz layer (gateway/authz_mixin.py) reads ONLY
  # DISCORD_ALLOWED_USERS / DISCORD_ALLOWED_ROLES / GATEWAY_ALLOWED_USERS from
  # the environment, and Discord is not an "own-policy" adapter
  # (enforces_own_access_policy is False), so the gateway does not delegate to
  # the adapter's decision. Result with config-only: the adapter admits the
  # user, the gateway then default-denies (no env allowlist ->
  # GATEWAY_ALLOW_ALL_USERS, false). That is why an extra account added to
  # allow_from only was still refused.
  #
  #   384880233288957952 = d9s (main)
  #   852827695167569931 = d9s alt
  discordAllowedUsers = "384880233288957952,852827695167569931";
  workerGateway = name: {
    description = "Hermes Agent Gateway - ${name} worker";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    wantedBy = [ "multi-user.target" ];
    path = [ hermesPkg pkgs.git pkgs.coreutils ];
    environment = {
      HOME = "/home/smolpanda";
      HERMES_HOME = "/var/lib/hermes/.hermes/profiles/${name}";
      # Browser tool binary for worker gateways (playwright E2E checks).
      AGENT_BROWSER_EXECUTABLE_PATH = "/home/smolpanda/.local/bin/chromium-fhs";
      # Gateway-level allowlist (see discordAllowedUsers above).
      DISCORD_ALLOWED_USERS = discordAllowedUsers;
    } // workerDispatchEnv // lib.optionalAttrs (name == "atlas") {
      # Restart-forcing token, same trick as hermes-agent below: a profile's
      # config.yaml is written at activation, so restartTriggers never hashes
      # the new content and THIS gateway would keep the old model in memory.
      # Bump the epoch whenever atlas/config.yaml or atlas/SOUL.md changes
      # (2026-09-30: v1; 2026-10-10: v2 = evidence-first SOUL.md steer).
      # Changing the value rewrites the unit env, which is what makes
      # switch-to-configuration restart this gateway.
      # 2026-10-22: v2 -> v3 to load the jev-gate plugin (plugins load once
      # per process) together with the approvals.policy changes.
      # 2026-10-31: v3 -> v4 for discord.allow_from (the alt account).
      # 2026-11-14: v4 -> v5 for the d365fo-mcp routing steer in atlas-SOUL.md
      # and the schema-5 binary (MCP stdio children spawn once per process).
      # 2026-11-15: v5 -> v6 for the get_object stale-state fix (6d18bf7). Atlas
      # resolves the binary through /run/current-system/sw/bin/d365fo-mcp, so its
      # MCP child keeps whatever that symlink pointed at when the gateway
      # started; only a restart respawns it.
      # 2026-11-16: v6 -> v7 for the UX-feedback binary (6d18bf7 -> 02a1a8a:
      # outline, list_members, callers, read_objects, prefix fallback, and
      # source bodies are now X++ instead of the XML wrapper around them).
      # Same trap as v5 -> v6: this gateway resolves the binary through
      # /run/current-system/sw/bin/d365fo-mcp at spawn time, so only a restart
      # gives it the new tool set.
      # 2026-11-16 (later): v7 -> v8 for the review-fix binary
      # (02a1a8a -> 2038ff3: read_object named methods lead the page axis,
      # read_objects refuses a budget too small instead of losing bodies,
      # method_names_missing names a typo, and callers walks the whole corpus).
      # 2026-11-16 (last): v8 -> v9 for the callers --exhaustive budget fix
      # (2038ff3 -> 403ae13): d365fo_callers now gets callers' own 120s budget
      # instead of the generic 4s query default, so --exhaustive actually walks
      # the corpus and "nothing calls this" becomes answerable over MCP.
      #
      # STOP hand-incrementing this. On 2026-11-16 a manual bump was committed by
      # one session while the working tree already carried the same value from
      # another; the second commit contained only flake.lock, the unit was
      # unchanged, systemd correctly did NOT restart, and the gateway kept a
      # four-hour-old MCP child serving the pre-fix binary. Hand counters race.
      # The token below is DERIVED from what actually has to change — the
      # d365fo-mcp store path — so a new binary forces the restart by itself and
      # no session has to remember a number. Keep the counter only for changes
      # that are not a new d365fo binary (config.yaml/SOUL.md/plugin edits).
      # 2026-11-18: pixel-agents office (hooks: block + hooks_auto_accept).
      # Shell hooks are registered from config.yaml at gateway boot, so a running
      # gateway has to be restarted before they exist at all. This block is the
      # WORKER gateway epoch (atlas); the default profile's is further down.
      # 2026-11-19: the office was removed at d9s's request, so the epoch no
      # longer carries a bridge hash — pixelAgentsEpoch is now the constant
      # "retired" and the value below simply changed once, which is what makes
      # this switch restart the gateways and drop the dead hooks: block.
      # 2026-11-24: carries dispatchGateEpoch. ATLAS HELD THE KANBAN DISPATCHER
      # LOCK then (verified live: /proc/1930611 held .dispatcher.lock), so this
      # profile's config.yaml — not the default one — supplied
      # kanban.max_in_progress. Since 2026-12-25 neither worker gateway
      # dispatches (workerDispatchEnv), so the caps here are only a fail-safe.
      # The epoch still carries the plugin hash: a plugin loads once per process.
      # 2026-11-29: the hand counter is gone — soulEpoch is derived from the
      # SOUL.md sources, so a SOUL edit forces the restart by itself.
      # 2026-12-25: carries workerVisionEpoch. `auxiliary.vision` in this profile's
      # config.yaml is now set by the worker vision patcher, and the shared value
      # does NOT move when this change ships (it is already what the default
      # profile and dossier carry), so without this token the file would be
      # rewritten and the running gateway would keep its old vision pin forever.
      # 2026-12-25 (later): carries sharedD365foSkillsEpoch. atlas gets the shared
      # D365FO skill tree through a NEW external_dirs entry, written by activation
      # after restartTriggers hashes config.yaml, so the epoch is the only thing that
      # makes the running gateway re-read the skill index and see the nine skills.
      HERMES_CONFIG_EPOCH = "${soulEpoch}-${researchSourcesEpoch}-${compressionEpoch}-${ariadneEpoch}-${sharedSkillsEpoch}-${sharedD365foSkillsEpoch}-${pixelAgentsEpoch}-${dispatchGateEpoch}-${copilotRetireEpoch}-${workerVisionEpoch}-${learningPauseEpoch}-${jevGateEpoch}";

    }
    // lib.optionalAttrs (name == "dossier") {
      # 2026-10-22: set to v3 to load the jev-gate plugin + approvals changes.
      # 2026-10-31: v3 -> v4 for discord.allow_from (the alt account).
      # 2026-11-18: carries pixelAgentsEpoch and d365foEpoch like the other two.
      # It was a bare "4" until today, which is why dossier's gateway kept
      # running from 2026-11-17 through the pixel-agents rollout: config.yaml
      # gained the hooks block, the unit env never changed, systemd correctly
      # did not restart, and the hooks were never registered. The smoke test
      # masked it — that invoked the bridge directly, not through this gateway.
      # 2026-11-24: carries dispatchGateEpoch too, for symmetry — if the lock
      # ever lands here (atlas restarting, dossier winning the race) this profile
      # supplied kanban.max_in_progress, and the caps had to be in place. Since
      # 2026-12-25 this gateway does not dispatch at all (workerDispatchEnv);
      # the caps stay as a fail-safe.
      # 2026-11-29: v5 -> v6 for the personal-finance-system lazy pointer in
      # dossier-SOUL.md. SOUL.md is a restartTrigger, but the activation script
      # writes it at install time, after the hash is taken, so the epoch is what
      # actually forces the restart.
      # 2026-11-29 (later): the literal is gone — soulEpoch is derived from the
      # SOUL.md sources, so a SOUL edit now forces the restart by itself.
      # 2026-12-24: carries the worker vision patcher token. `auxiliary.vision` in
      # this profile's config.yaml is set by an activation patcher, and the pin does
      # not move when the patcher first ships (it is the value the default profile
      # already has), so without this token the file would be rewritten and the
      # running gateway would keep the retired vision model forever. Every worker
      # profile whose config.yaml that patcher writes carries the same token.
      # Per-profile skills tree for this profile ONLY (see profileSkillsTree): the
      # entry is handed to no other profile, and the shared dir stays untouched.
      # (the extra external_dirs entry is applied by the activation patcher below)
      HERMES_CONFIG_EPOCH = "${soulEpoch}-${researchSourcesEpoch}-${compressionEpoch}-${ariadneEpoch}-${sharedSkillsEpoch}-${pixelAgentsEpoch}-${dispatchGateEpoch}-${copilotRetireEpoch}-${workerVisionEpoch}-${learningPauseEpoch}-${jevGateEpoch}-${profileSkillsEpoch}-${profileSettingsEpoch}";
    };
    serviceConfig = {
      Type = "simple";
      User = "smolpanda";
      Group = "users";
      WorkingDirectory = "/var/lib/hermes/.hermes/profiles/${name}";
      ExecStart = "${hermesPkg}/bin/hermes --profile ${name} gateway run";
      Restart = "always";
      RestartSec = "5";
      # Atlas needs the TW read-only Azure DevOps PAT; dossier needs
      # ORVIX_TOKEN for the jev MCP server (2026-10-10). Both therefore read
      # the broad hermes-extra secret now, which also hands dossier the AZDO
      # PATs / KB passwords / VERCEL token it does not need.
      # ponytail: one env blob for both profiles — split ORVIX_TOKEN into its
      # own sops key (EnvironmentFile per profile) if that boundary matters
      # more than one extra key to rotate.
      # The memory file also names the local server. Without that the memory provider uses its
      # public cloud.
      EnvironmentFile = lib.optionals (name == "atlas" || name == "dossier") [
        config.sops.secrets."hermes-extra".path
        config.sops.templates."hermes-hindsight.env".path
      ];
      UMask = "0007";
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = false;
      ReadWritePaths = [
        "/home/smolpanda"
        "/var/lib/hermes"
      ];
      PrivateTmp = true;
      TimeoutStartSec = "300";
      # Cgroup memory caps (2026-08-27 harness audit): eris crept to 1.5GiB
      # before restart revealed 611MiB baseline. Soft ceiling triggers reclaim;
      # hard ceiling kills before RAM starvation cascades to other services.
      MemoryHigh = "800M";
      MemoryMax = "1200M";
    };
    restartTriggers = [
      "/var/lib/hermes/.hermes/profiles/${name}/config.yaml"
      "/var/lib/hermes/.hermes/profiles/${name}/.env"
      "/var/lib/hermes/.hermes/profiles/${name}/SOUL.md"
      # Plugin sources: plugins are loaded ONCE per gateway process, so a
      # changed plugin file would not take effect until a manual restart.
      # Hashing the plugin dir makes the switch restart the gateway instead.
      "/var/lib/hermes/.hermes/profiles/${name}/plugins"
    ];
  };
in
{
  services.hermes-agent = {
    enable = true;
    user = "smolpanda";
    group = "users";
    createUser = false;
    addToSystemPackages = true;
    workingDirectory = "/home/smolpanda/hermes-work";
    extraDependencyGroups = [ "messaging" "anthropic" "hindsight" ];
    extraPackages = [ upkgs.opencode ];
    environmentFiles = [
      config.sops.secrets."hermes-env".path
      config.sops.secrets."hermes-extra".path
      config.sops.templates."hermes-9router.env".path
      config.sops.templates."hermes-hindsight.env".path
    ];
    # Auto-recall and auto-retain belong to MASTERMIND ONLY.
    #
    # They used to live in the shared hindsight template, which is rendered into
    # .hermes/.env and therefore reachable by every profile -- so all seven had
    # them armed and nobody had decided that. Declaring them here puts them in
    # this unit's environment and in the .env this module seeds from
    # cfg.environment, and in no worker's. Enabling the memory provider on a
    # worker is now a separate, explicit decision instead of a silent side effect.
    environment = {
      HINDSIGHT_AUTO_RECALL = "true";
      HINDSIGHT_AUTO_RETAIN = "true";
    };
    settings = {
      # Global model: CommandCode Provider API — fully qualified
      # provider/model so bare 'ox-alpha' never fuzzy-matches onto
      # opencode-go's catalog (which has ox-alpha-free) for NEW sessions.
      # Work + upskilling channels also use the global Combo — the per-channel
      # Copilot pins were removed 2026-12-01 with the disabled seat.
      # Primary traffic routes via 9router (local OpenAI-compat proxy).
      # model changes happen in the 9router Combo without editing hermes.nix.
      model.default = "hermes-agent";
      # provider MUST be set explicitly: slash specs are model strings, never
      # providers (hermes_cli/models.py only parses `provider:model` colon
      # syntax). With no model.provider, resolve_requested_provider falls
      # through to the auto env-key loop (hermes_cli/auth.py) which matched
      # OPENCODE_GO_API_KEY first -> every hermes-agent turn 400'd
      # (x-opencode-session) and burned a fallback. Fixed for the default
      # profile + all worker profiles 2026-10-11 (task t_b919d7ee).
      model.provider = "9router";
      # model.default = "opencode-go/deepseek-v4-flash";
      model.context_length = 1000000;

      # Mastermind reasoning effort: max for the orchestrator/CEO profile;
      # workers default to high (set per-profile in their config.yaml).
      agent.reasoning_effort = "high";
      # Per-model reasoning overrides. Empty since the Copilot seat was
      # disabled (2026-12-01): global agent.reasoning_effort = "high" covers
      # the 9router Combo, and the old gpt-6-luna / gpt-5.6-luna entries only
      # existed because Copilot's catalog advertised
      # ["minimal","low","medium","high"] and clamped "max" down to "medium".
      # Re-add a per-model entry only for a model with a clamped ceiling.
      agent.reasoning_overrides = { };
      # Mastermind skill disable-list (2026-08-27 harness audit): 10 bundled
      # skills with zero use/view since install (2026-08-13) — design &
      # entertainment shelfware that never fires for the orchestrator role.
      # Focus trim only (index cost ~0.1-0.3% of context); re-enable by
      # removing a name here. Counted proof: .usage.json use_count=0,
      # view_count=0 for every entry below.
      # Shared, Nix-built skill tree (enigma input). Local skills win on a name
      # collision, so no profile may hold a local copy of a name in
      # sharedSkillNames — see the Phase 3 migration note at the top of this file.
      skills.external_dirs = [ sharedSkillsPath sharedD365foSkillsPath ];

      skills.disabled = [
        "claude-design"
        "comfyui"
        "himalaya"
        "manim-video"
        "openhue"
        "p5js"
        "popular-web-designs"
        "sketch"
        "songwriting-and-ai-music"
        "touchdesigner-mcp"
      ];
      # Self-learning paused 2026-12-24: 2,871 of 3,061 skill edits came from the
      # background review, and 51 of the 88 skills it wrote were opened in at most two
      # sessions. 0 stops the review; write_approval stages any other skill edit for
      # `/skills pending`. Workers get the same two keys from pause-learning.py.
      skills.creation_nudge_interval = 0;
      skills.write_approval = true;
      # Clarify (Discord interactive input) window: user decision 2026-08-16.
      # 15 min to answer (900s), 5 min warning nudge (300s), then the agent
      # proceeds with the recommended default instead of hanging for an hour.
      clarify_timeout = 900;
      gateway_timeout_warning = 300;

      # Dangerous-command approval policy. User decision 2026-10-22: approval
      # cards were timing out silently on Discord (the prompt arrives as a
      # message with no @mention, so he never gets a ping), and a timeout is
      # fail-closed -> the command is denied and the turn stalls. Fix is
      # three-layered:
      #   1. allowlist the prompt CLASSES that fire constantly on routine infra
      #      work, so no card is raised at all (`hermes approvals suggest`
      #      mines this from real history);
      #   2. a long timeout, so a genuinely novel prompt survives him being away;
      #   3. deny rules as the irreversible floor - they survive --yolo and
      #      `mode: off`, unlike the allowlist.
      # mode stays `smart` (NOT off): low-risk auto-approves, genuinely
      # dangerous auto-denies, only uncertain cases escalate to a card.
      approvals = {
        # OFF per user decision 2026-10-22: no more approval cards (they
        # arrive on Discord without a ping and fail closed at the timeout,
        # stalling the turn). The safety net is the jev-gate PLUGIN
        # (plugins/jev-gate) - fixed rules decide per command (dangerous
        # delete, secret file, force push), with no network and no model.
        mode = "off";
        # Kept for the plugin's own escalation path and for any surface that
        # still uses the human gate.
        timeout = 1800;
        # Preserved from the previous live config (he clicked "Always Approve"
        # on the /clear /new /reset modal at some point). Declared here so a
        # nix-driven config regen does not silently re-enable that modal.
        destructive_slash_confirm = false;
        # Never-run floor. Deny rules fire BEFORE the yolo / mode=off bypass
        # (tools/approval.py::_match_user_deny_rule), so these still hold
        # with mode off. They are matched with fnmatch against the WHOLE
        # command, so they must be narrow:
        #   * "git push --force*" - exact prefix, no false positives.
        #   * "curl*|*sh" style globs are TOO BROAD: fnmatch matches the
        #     whole string, so "*curl*|*sh*" fired on an unrelated command
        #     that merely contained "curl", a pipe, and the letters "sh"
        #     somewhere later. These variants anchor on the pipe-to-shell
        #     shape instead ("... | sh" at the end of the command).
        deny = [
          "git push --force*"
          "git push --force-with-lease*"
          "*| sh"
          "*| bash"
          "*| zsh"
          "*| ksh"
          "*|sh"
          "*|bash"
          "*|zsh"
          "*|ksh"
        ];
      };

      # TOP-LEVEL key, not approvals.command_allowlist. The docs put the
      # permanent allowlist at config root, which is where "always approve"
      # writes it. Nesting it under approvals. is silently ignored - verified
      # with `hermes approvals test`: nested -> still ask-approval.
      #
      # Two matcher rules to know when editing this list
      # (tools/approval.py::_command_matches_permanent_allowlist):
      #   * a pattern with no glob wildcard must match the command EXACTLY;
      #   * a command containing a shell operator (&&, ||, ;, |, <, >, `,
      #     newline, $(...) ) never matches the allowlist at all - it is
      #     considered too compound. So allowlist the SIMPLE command, and
      #     expect a compound one to still prompt.
      #   * fnmatch globs do not cross "/" (fnmatch.translate maps * to .*),
      #     so "rm -rf /tmp/*" does NOT cover "rm -rf /tmp/a/b" - hence the
      #     extra one- and two-level entries below.
      command_allowlist = [
        # Class keys mined from 90d of approval history, i.e. things he has
        # already approved by hand hundreds of times.
        "script execution via -e/-c flag" # 531x
        "shell command via -c/-lc flag" # 2x - wraps systemd-run/heredocs
        "command parser limit or malformed executable payload" # 19x
        "stop/restart system service" # 11x - infra deploys

        # /tmp scratch cleanup. Scoped GLOBS on purpose, NOT the
        # "delete in root path" class key: that key matches any leading-slash
        # path, so allowlisting it would also silently permit
        # `rm -rf /home/...` and `rm -rf /var/...`.
        "rm -f /tmp/*"
        "rm -rf /tmp/*"
        "rm -f /tmp/*/*"
        "rm -rf /tmp/*/*"
        "rm -rf /tmp/*/*/*"

        # The nix eval/build wrapper used on every rebuild. The eval MUST run
        # outside the gateway's memory cgroup or it thrashes and kills the
        # turn, so this wrapper is on the critical path.
        "systemd-run --user --scope *"
      ];

      # jev-gate plugin: fixed-rule gate for terminal and execute_code
      # (approvals.mode: off). Named for the model it used to call; it now
      # decides with fixed rules only. Plugins are opt-in via plugins.enabled;
      # the plugin dir itself lives in the profile state dir (CLI-managed, like
      # ponytail) and is NOT flake-owned.
      #
      # proactive-gate plugin: relevancy/materiality gate for cron deliveries
      # (anvie's Proactive Agent split - Relevancy, Materiality, Economy -
      # applied to the one lane where noise actually costs something). Runs in
      # transform_llm_output on platform=cron only, so interactive replies are
      # never inspected. Ships in dry-run: it logs verdicts to
      # plugins/proactive-gate/decisions.jsonl and changes nothing until
      # PROACTIVE_GATE_MODE=enforce. See hosts/smolpanda/proactive-gate/.
      # dispatch-gate plugin: refuses a MULTI-task delegate_task batch when
      # MemAvailable is below the floor, so fan-out cannot walk the gateway into
      # an OOM (subagents are threads in the gateway's own cgroup — there is no
      # per-child cgroup to absorb the spike). A single child always passes; the
      # block message tells the model to retry with one task or do the work
      # in-session. Ships enforcing, fails OPEN, logs every verdict to
      # plugins/dispatch-gate/decisions.jsonl.
      plugins.enabled = [ "jev-gate" "proactive-gate" "dispatch-gate" "review-clock" ];

      security = {
        allow_data_training_tiers_noninteractive = true;
      };

      # CommandCode Provider API — primary inference for all crew.
      # Endpoints: OpenAI-compat at https://api.commandcode.ai/provider/v1 (chat_completions)
      #            Anthropic-compat at https://api.commandcode.ai/provider/v1/messages
      # Key: COMMANDCODE_API_KEY (in hermes-extra sops secret).
      # Primary model: meta/muse-spark-1.2-contributor (smarter + cheaper than deepseek)
      # Fallback model: deepseek/deepseek-v4-flash.
      # AgentRouter removed — too unreliable in Hermes harness (EmptyStreamError + 401s).
      # Use opencode CLI for AgentRouter if ever needed.
      providers = {
        commandcode = {
          api = "https://api.commandcode.ai/provider/v1";
          name = "CommandCode";
          key_env = "COMMANDCODE_API_KEY";
          transport = "chat_completions";
          models = [ "meta/muse-spark-1.3-contributor" "deepseek/deepseek-v4.1-flash" "xiaomi/mimo-v2.5" ];
        };
        opencode-go = {
          api = "https://opencode.ai/go/v1";
          name = "OpenCode Go";
          key_env = "OPENCODE_GO_API_KEY";
          transport = "chat_completions";
          models = [ "meta/muse-spark-1.2-contributor" "deepseek/deepseek-v4-flash" ];
        };
        "9router" = {
          api = "http://127.0.0.1:20128/v1";   # direct 9router — headroom proxy disabled 2026-09-18 (1.3G RSS for 2.8% saving, not worth it)
          name = "9Router";
          key_env = "NINE_ROUTER_API_KEY";
          transport = "chat_completions";
          default_model = "hermes-agent";
          models = [ "hermes-agent" ];
        };
      };
      # Dashboard via Tailscale (100.64.254.88) - password gate for non-loopback bind.
      # The password is HERMES_DASHBOARD_BASIC_AUTH_PASSWORD in hermes-extra (sops).
      dashboard.basic_auth = {
        username = "hidayattaufiqur";
      };
      # Declarative fallback chain (mirrors runtime config.yaml): the gateway
      # walks this when the primary model fails. 9router/hermes-agent first —
      # it is the reliable path that answers every mastermind turn.
      fallback_providers = [
        { provider = "9router"; model = "hermes-agent"; }
        { provider = "commandcode"; model = "meta/muse-spark-1.3-contributor"; }
        { provider = "commandcode"; model = "deepseek/deepseek-v4.1-flash"; }
      ];
      # Mastermind orchestration: the default profile is the CEO. It needs the
      # kanban toolset so it can decompose goals and route cards to the worker
      # profiles (atlas, dossier, nix, gate-keeper, pandr,
      # devils-advocate). Workers get the kanban tools
      # auto-injected by the dispatcher; only the orchestrator opts in here.
      toolsets = [ "hermes-cli" "kanban" ];
      memory.provider = "hindsight";
      memory.hindsight = {
        mode = "cloud";
        api_url = hindsightApiUrl;
        bank_id = hindsightBankId;
        recall_budget = "mid";
      };
      # Kanban: dispatch inside the gateway (default), orchestrator is the
      # default profile (empty orchestrator_profile falls back to it).
      #
      # Concurrency caps (2026-11-24). Both were UNSET, which is why the board
      # grew 3-4 simultaneous workers on a 7.9G box and the OOM killer took them
      # (and the gateway) mid-run. These are the native, zero-code answer to
      # "serialize instead of spawning them all": dispatch_once treats
      # max_in_progress as a LIVE in-flight cap (running_count + this tick's
      # spawns), not a per-tick budget, so it cannot creep upward on a busy board.
      #   max_in_progress            = 2  -> at most two workers host-wide.
      #   max_in_progress_per_profile = 1 -> and never two of the same profile,
      #     which is how one fan-out previously saturated a single profile's
      #     browser pool / model quota while other profiles sat idle.
      # There is NO veto hook on the worker-dispatch path (kanban_task_claimed
      # fires inside the lock and observers' return values are ignored), so this
      # is config, not plugin. The dispatch-gate plugin below covers the other
      # surface — delegate_task batches — where a static number cannot see the
      # host's live headroom.
      kanban = {
        dispatch_in_gateway = true;
        orchestrator_profile = "";
        auto_decompose = true;
        max_in_progress = 2;
        max_in_progress_per_profile = 1;
      };
      # Give slow remote MCP servers (microsoft_learn ~10s handshake) time to
      # land in the first-turn tool snapshot; the join returns instantly when
      # discovery completes, so fast servers cost ~0.
      mcp_discovery_timeout = 15;
      web.backend = "tavily";
      web.extract_backend = "tavily";
      # Browser automation: drive a system Chromium over CDP instead of the
      # bundled agent-browser binary (dynamically linked, cannot exec on NixOS
      # — stub-ld). Chromium 147 runs headless with --remote-debugging-port=9222
      # via hermes-chromium.service; the browser toolset attaches to that CDP
      # endpoint at session start. Enables driving real web apps (job portals,
      # dashboards) for automation runs.
      browser.cdp_url = "http://127.0.0.1:9222";
      browser.inactivity_timeout = 900;  # keep the remote session alive longer (15 min idle reap instead of 2 min)
      # Discord gateway tool progress verbosity (2026-09-30 user request:
      # set display.tool_progress to "new" for Discord).
      # `new` = tool indicator only when the tool changes (quieter than default `all`).
      display.platforms.discord.tool_progress = "new";
      # Vision analysis backend — routed through 9router so it rides whichever
      # subscription currently has headroom instead of being pinned to one paid
      # provider. Measured 2026-11-15 with a glyph-reading test (two block
      # letters, answer "ZQ"): ocg/muse-spark-1.3-contributor reads images
      # correctly, while ocg/deepseek-v4.1-flash and ocg/glm-5.3-flash accept
      # the payload but return EMPTY content — blind. So the model is pinned
      # explicitly rather than left to combo fallback, which could silently land
      # on a blind leg and produce "(empty)" analysis.
      #
      # Prior pin was commandcode/meta/muse-spark-1.3-contributor; that broke
      # once CommandCode credits hit zero (2026-11-15, $0.75 left, resets 22 Nov)
      # and vision failed with _AuxProbeClientStub — a Hermes internal guard, not
      # an auth error, which is why "check hermes doctor" was a dead end.
      #
      # 2026-12-17: was ocg/muse-spark-1.3-contributor. The user updated 9router
      # and the ocg/* (OpenCode Go) legs are gone — the combo is cmc/* only now,
      # and the opencode-go connection is deactivated. Every vision call failed with
      # "No active credentials for provider: opencode-go". Repinned to the cmc
      # equivalent, verified to read a text-heavy screenshot correctly on
      # 2026-12-17 while the old pin was failing.
      auxiliary.vision = auxVision;
      # ── Auxiliary context compression (2026-11-30) ──────────────────────
      # Fixes the recurring "⚠ Context compression timed out after 30.0s with no
      # output from the summary model". The blocks live in the `let` above
      # (auxCompression / compressionTimeouts) so compressionEpoch can hash them
      # and force the gateway restart this needs — settings are written into
      # config.yaml at activation, after restartTriggers hashes, so without the
      # epoch the fix would ship silently and the warning would keep appearing.
      # Read the comments on those two bindings for the measurements.
      auxiliary.compression = auxCompression;
      # Keep the two progress-aware waits generous relative to the above, so a
      # slow-but-streaming summary is never cut off, while a silent one still
      # dies quickly. Defaults are 30 s idle / 600 s ceiling.
      compression = compressionTimeouts;
      # MCP servers ported from the user's opencode setup (~/.config/opencode/opencode.json).
      # - microsoft_learn: official Microsoft Learn MCP (remote, no auth) — used by the
      #   d365fo-developer / d365fo-troubleshooter skills.
      #   NOTE: the endpoint is SLOW from this box (~10s cold handshake), so the gateway
      #   defaults (discovery 1.5s, keepalive 180s) don't fit it. Tuned below:
      #   connect_timeout 30 / timeout 90 / keepalive_interval 30 + global
      #   mcp_discovery_timeout 15. A wedged default-timeout connection made
      #   gateway restarts hang on MCP shutdown (2026-08-07) — these knobs fix that.
      # - notion: Notion MCP for the Nine Dots task DBs (bc-timesheet-prep,
      #   nine-dots-task-breakdown). The token is interpolated from the Hermes
      #   .env secrets file (${VAR} placeholder) so it never lands in the nix store.
      mcp_servers = {
        microsoft_learn = {
          url = "https://learn.microsoft.com/api/mcp";
          connect_timeout = 30;
          timeout = 90;
          keepalive_interval = 30;
        };
        notion = {
          command = "npx";
          args = [ "-y" "@notionhq/notion-mcp-server" ];
          env = {
            NOTION_TOKEN = "\${NOTION_TOKEN}";
          };
        };
      };
      discord = {
        require_mention = true;
        # Authorized Discord users. Setting this list ENABLES strict mode -
        # anyone NOT on it is ignored (adapter.py:_is_allowed_user), so BOTH
        # accounts must be here:
        #   384880233288957952 = d9s (main)
        #   852827695167569931 = d9s alt (added 2026-10-31 by user request)
        # The bot's own id (1534949774028177529) is not needed - bots are
        # handled separately from the user gate.
        allow_from = [
          "384880233288957952"
          "852827695167569931"
        ];
        # Channels where the bot responds without @mention.
        # Home (general) + work + infra + projects channels.
        free_response_channels = [
          1534949307168460862   # Home (general)
          1535217253543575603   # work
          1535217296174485545   # infra (nix, servers, tooling)
          1535217343179923456   # projects
          1537124050546204824   # upskilling (D365FO program)
        ];
        # One thread per conversation, so sessions stay cleanly separated
        # per channel+thread (session keys on chat_id + thread_id).
        auto_thread = true;
        # Per-channel system prompts: each channel gets its own context.
        channel_prompts = {
          "1535217253543575603" = "This is the WORK channel (Nine Dots / D365FO). For D365FO & X++ tasks use the d365fo-architect and d365fo-developer skills; for timesheets/tasks use bc-timesheet-prep and nine-dots-task-breakdown. Communicate in English.";
          "1535217296174485545" = "This is the INFRA channel (NixOS, servers, Hermes/opencode tooling). Use nixos-* skills and declarative NixOS-native solutions; keep answers concise and operational.";
          "1535217343179923456" = "This is the PROJECTS channel (side projects and personal software).";
          "1537124050546204824" = "This is the UPSKILLING channel (D365FO technical upskilling program). Hands-on: modules M0-M9 of the curriculum (D365FO_Upskilling_Curriculum.md), real perf challenges with before/after measurements. Use the d365fo-architect skill and the ~/d365fo-src source mirror; keep answers practical and session-oriented.";
        };
        # 2026-12-01: the org disabled the GitHub Copilot seat (probe:
        # copilot_internal/user -> plan=individual, sku=no_access), so every
        # Copilot pin is gone and these channels fall through to the global
        # 9router/hermes-agent Combo. Shell-copied from the blocked shape:
        #
        #   channel_overrides = {
        #     "1535217253543575603" = { provider = "copilot"; model = "gpt-6-luna"; };
        #     ...
        #   };
        #
        # Do NOT restore it without a live Copilot entitlement — a pin to a
        # dead provider makes every turn in that channel walk the fallback
        # chain, which is the silent-quota-drain failure documented in the
        # smolpanda-llm-routing skill.
      };
    };
  };

  # ── Atlas profile-level evidence-first steer ────────────────────────────
  # SOUL.md is Hermes's only per-profile instruction slot that is always in
  # the system prompt (slot #1); worker-profile config.yaml is CLI-owned and
  # has no instruction key, and nothing else in this flake generates worker
  # profile state. So this flake OWNS atlas/SOUL.md: edit
  # hosts/smolpanda/atlas-SOUL.md, not the profile dir (activation overwrites
  # it on every switch, and the epoch bump above restarts the gateway).
  # Content = the shared Hindsight policy + the D365FO evidence-first steer.
  # ── Every profile's SOUL.md, assembled from _shared + its own body ────────
  # One script for all seven. Previously atlas and dossier had their own and
  # default+pandr shared default-SOUL.md; that split predates the shared block
  # and would now be seven near-copies of the assembly rule.
  #
  # eris/janus/nix/pandr were runtime files until 2026-12-06. They are flake-owned
  # from here: a SOUL that activation overwrites cannot also be the mutable copy,
  # and a worker whose personality is hand-edited in its profile dir is a worker
  # the next switch silently reverts.
  system.activationScripts.hermes-souls = lib.stringAfter [ "users" ] (
    ''
      install -o smolpanda -g users -m 0660 -D ${soulFor "default"} /var/lib/hermes/.hermes/SOUL.md
    '' + lib.concatStrings (map (n: ''
      install -o smolpanda -g users -m 0660 -D ${soulFor n} /var/lib/hermes/.hermes/profiles/${n}/SOUL.md
      install -o smolpanda -g users -m 0600 -D ${profileMetaFor n} /var/lib/hermes/.hermes/profiles/${n}/profile.yaml
    '') soulProfiles)
  );

  system.activationScripts.hermes-reset-rules = lib.stringAfter [ "users" ] ''
    install -o smolpanda -g users -m 0660 -D ${resetRules} /var/lib/hermes/.hermes/gateway.json
  '';

  # ── state.db recovery swap (one-shot, 2026-12-17) ─────────────────────────
  # state.db's messages_fts_trigram_data b-tree was corrupt (integrity_check:
  # "invalid page number", "2nd reference to page"): the gateway could not write
  # a turn ("session storage could not be written"), INSERT failed with
  # "database disk image is malformed". sqlite .recover rebuilt the file;
  # verified on a copy: quick_check ok, 127138 messages (87 stragglers re-inserted
  # from the live DB), FTS trigram rebuilt, write probe passes.
  #
  # WHY HERE: the swap needs the gateway to not be writing, and the root switch
  # is the only place that reliably applies to /var/lib/hermes before the unit
  # restarts. Runs as root during activation, before switch-to-configuration
  # restarts hermes-agent.
  #
  # Idempotent: hash-pinned to the exact recovered file. Once the live file is
  # healthy, this is a no-op forever, and the recovered copy can be deleted.
  # Backup of the corrupt original is kept beside it.
  #
  # NOT gated on builtins.pathExists: the recovered file lives outside the flake
  # tree, and a path literal outside the repo is an evaluation error in pure
  # eval mode. The bash side checks existence at activation time instead.
  system.activationScripts.hermes-state-db-swap = ''
    set -u
    H=/var/lib/hermes/.hermes
    NEW=/home/smolpanda/hermes-work/state-recovered-20261217.db
    BK="/var/lib/hermes/.hermes/backups/state.db-corrupt-20261217"
    want=51804f283d0be4edf28382ee05dfec87e7954df12bb0056d3140b63f004e35ed
    if [ -f "$NEW" ] && [ "$(sha256sum "$NEW" | cut -d' ' -f1)" = "$want" ]; then
      if ! python3 -c "
import sqlite3,sys
c=sqlite3.connect('file:$H/state.db?mode=ro',uri=True)
sys.exit(0 if c.execute('PRAGMA quick_check').fetchone()[0]=='ok' else 1)
" 2>/dev/null; then
        mkdir -p "$H/backups"
        cp -a "$H/state.db" "$BK" 2>/dev/null || true
        rm -f "$H/state.db-wal" "$H/state.db-shm"
        cp "$NEW" "$H/state.db"
        chmod 0660 "$H/state.db"; chown smolpanda:users "$H/state.db"
        echo "hermes-state-db-swap: swapped in recovered state.db"
      fi
    fi
  '';

  # ── jev-gate plugin install ──────────────────────────────────────────────
  # The fixed-rule gate that replaced the human card (approvals.mode: off).
  # Plugins live in the profile's state dir, which the CLI owns, so the flake
  # copies the source in on every switch. Without this, settings.plugins.enabled
  # = [ "jev-gate" ] would point at a missing dir after a profile reset.
  # Installed for every profile that runs a gateway (default + workers).
  system.activationScripts.hermes-jev-gate = lib.stringAfter [ "users" ] ''
    for prof in "" profiles/atlas profiles/dossier; do
      dest="/var/lib/hermes/.hermes/$prof/plugins/jev-gate"
      mkdir -p "$dest"
      install -o smolpanda -g users -m 0660 -D ${./jev-gate/plugin.yaml} "$dest/plugin.yaml"
      install -o smolpanda -g users -m 0660 -D ${./jev-gate/__init__.py} "$dest/__init__.py"
    done
  '';

  # ── jev-gate wiring in worker profiles ───────────────────────────────────
  # Worker profile config.yaml files are CLI-owned (the flake only generates
  # the default profile's via services.hermes-agent.settings), so the gate is
  # wired in by a targeted TEXT edit (NOT a yaml round-trip - that would
  # reorder every key in a CLI-owned file):
  #   1. approvals.mode: 'off' + timeout: 1800 (quoted 'off' - YAML 1.1 parses
  #      a bare off as boolean False)
  #   2. plugins.enabled += jev-gate
  # Idempotent: re-running on an already-wired profile reports "already wired".
  system.activationScripts.hermes-jev-gate-worker-config =
    lib.stringAfter [ "users" "hermes-jev-gate" ] ''
      ${pkgs.python3}/bin/python3 ${./jev-gate/worker-patch.py}
    '';

  # ── review-clock plugin: a card's clock in front of the model ────────────
  # Workers are fresh processes, so the next card loads the installed files; no epoch needed.
  system.activationScripts.hermes-review-clock =
    lib.stringAfter [ "users" "hermes-jev-gate-worker-config" "hermes-profile-settings" ] ''
      for prof in "" profiles/eris profiles/janus profiles/nix profiles/pandr; do
        dest="/var/lib/hermes/.hermes/$prof/plugins/review-clock"
        install -o smolpanda -g users -m 0660 -D ${./review-clock/plugin.yaml} "$dest/plugin.yaml"
        install -o smolpanda -g users -m 0660 -D ${./review-clock/__init__.py} "$dest/__init__.py"
      done
      ${pkgs.python3}/bin/python3 ${./review-clock/worker-patch.py}
    '';

  # ── kanban concurrency caps in the worker-gateway profiles ───────────────
  # kanban.max_in_progress is read by whichever gateway process dispatches,
  # from ITS OWN config.yaml. Verified 2026-11-24 that this was atlas, whose
  # config.yaml had no kanban block at all — so the caps in the default
  # profile's settings (services.hermes-agent.settings.kanban) did not reach
  # the process that dispatched. Since 2026-12-25 that is always the default
  # profile (workerDispatchEnv stops the dispatcher in the worker gateways), so
  # these caps are a fail-safe in case one of them ever dispatches again.
  #
  # Sequencing matters: they touch different keys, but both write config.yaml,
  # so chain them instead of letting two python processes race for one file.
  # stringAfter the jev patch makes the order deterministic.
  system.activationScripts.hermes-kanban-caps =
    lib.stringAfter [ "users" "hermes-jev-gate-worker-config" ] ''
      ${pkgs.python3}/bin/python3 ${./dispatch-gate/worker-kanban-caps.py}
    '';

  # ── retire GitHub Copilot from worker profile configs ────────────────────
  # 2026-12-01: the org disabled d9s's Copilot seat (github probe returned
  # copilot_plan=individual, access_type_sku=no_access). Every Hermes route
  # that pointed at copilot moved to 9router/hermes-agent: the three Discord
  # channel_overrides are gone from `settings` above, and atlas's CLI-owned
  # config.yaml is patched here (it is the one worker profile that carried a
  # copilot DEFAULT plus a copilot vision pin).
  #
  # Why a script and not a yaml round-trip: profile config.yaml is CLI-owned,
  # so a load/dump reorders every key and produces a diff nobody can review.
  # The patcher is text-only and idempotent. Same lifecycle as jev-gate and
  # the kanban caps — chained after them so three writers never race one file.
  #
  # Chained last on purpose: the caps and jev patches also touch this file, and
  # a partial copilot rewrite must not be the version those two read.
  system.activationScripts.hermes-copilot-retire =
    lib.stringAfter [ "users" "hermes-kanban-caps" ] ''
      ${pkgs.python3}/bin/python3 ${./retire-copilot.py} \
        /var/lib/hermes/.hermes/profiles/atlas/config.yaml \
        ${auxVision.provider} ${auxVision.model} || true
    '';

  # ── janus's plugins.enabled, pinned without ponytail ─────────────────────
  # janus is the reviewer inside the commit gate. Ponytail is a per-turn ruleset
  # injector: it writes "PONYTAIL MODE ACTIVE" into the system prompt of every turn,
  # including the gate call, on top of a prompt that already asks for a one-line
  # verdict. Verified 2026-12-06 by removing it and re-running the same gate call: the
  # text disappeared, and 9router's own completion carries no PONYTAIL, so the profile
  # plugin was the only source.
  #
  # Hand-disabling it in config.yaml is not durable -- worker config.yaml files are
  # CLI-owned, so the next rewrite puts it back. This pins it declaratively instead.
  #
  # NOT `|| true`: a failure here leaves the injector enabled, which is the exact defect
  # being fixed. The patcher is idempotent and prints "already pinned" when there is
  # nothing to do, so a noisy success costs nothing and a silent failure is impossible.
  system.activationScripts.hermes-janus-plugin-pin =
    lib.stringAfter [ "users" "hermes-copilot-retire" ] ''
      ${pkgs.python3}/bin/python3 ${./pin-plugins.py} \
        /var/lib/hermes/.hermes/profiles/janus/config.yaml janus --disable ponytail
    '';

  # ── ariadne migration: older MCP entry off, shared skills dir on ─────────
  # Two profile configs are CLI-owned, so Nix cannot declare these settings
  # there; the merge only guarantees keys it writes. Both patches are surgical
  # single-key edits and both are idempotent (a second run is a no-op), so a
  # switch re-runs them harmlessly.
  #
  # 1. atlas still carries mcp_servers.d365fo from the days when the CLI wrote
  #    it. The entry is `enabled = false` in Nix for the default profile but
  #    atlas' config is CLI-owned, so the runtime file still says `enabled:
  #    true`. Nothing spawns a child from it any more, but an enabled entry
  #    still tries to connect at every gateway start. `enabled = false` rather
  #    than a delete, same reason as the default profile in d365fo-mcp.nix: the
  #    merge will not carry a deletion. (The binary itself stays on PATH until
  #    the retirement is signed off.)
  # 2. atlas and the other worker profiles need the shared `ariadne` SKILL, and
  #    it is installed as an external dir, never into their own skills/ — a
  #    local copy of the same name wins over the external one and would hide
  #    every future update to the Nix-built tree.
  system.activationScripts.hermes-ariadne-profile-patches =
    lib.stringAfter [ "users" "hermes-copilot-retire" ] ''
      # NOTE (janus, 2026-12-24): every activationScripts snippet is concatenated
      # into ONE bash script, so a bare `exit` here ends the whole activation and
      # anything after it -- including the final `ln -sfn /run/current-system` --
      # never runs. `set -u` leaks the same way into later snippets. Hence the
      # subshell: failures are still logged, but control returns to the caller.
      (
      set -u
      # Take the pre-switch snapshot HERE, at activation time, before anything is
      # patched: it is the exact state the switch is about to change, it is later
      # than any snapshot taken before the trigger, and it means the undo does not
      # depend on a human (or an agent turn) remembering to call it. Run as
      # smolpanda so the snapshot is owned by the user the restore runs as --
      # root-owned 0600 files would be unreadable to the rollback's runuser.
      # A failure keeps whatever snapshot already exists; it does not clobber it.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./ariadne-undo.py} snapshot 2>&1); then
        echo "ariadne-undo: FAILED pre-switch snapshot: $out" >&2
      fi
      for p in atlas janus eris nix pandr dossier; do
        cfg=/var/lib/hermes/.hermes/profiles/$p/config.yaml
        [ -f "$cfg" ] || continue
        # A non-zero exit must NOT kill the switch (the switch has already landed
        # by the time activation runs), but it MUST be visible: the failing
        # profile and the patcher's own message go to the journal, and the
        # post-switch check reads the real config.yaml and fails if the setting
        # is not there. Recording the failure here is what makes the `|| true`
        # honest -- without the echo, a silent skip would look like success.
        if ! out=$(${pkgs.python3}/bin/python3 ${./disable-mcp-in-profile.py} "$cfg" d365fo 2>&1); then
          echo "ariadne-profile-patches: FAILED disable-mcp $p: $out" >&2
          patch_fail=1
        fi
        if ! out=$(${pkgs.python3}/bin/python3 ${./add-external-skill-dir.py} "$cfg" ${sharedSkillsPath} 2>&1); then
          echo "ariadne-profile-patches: FAILED external-dirs $p: $out" >&2
          patch_fail=1
        fi
      done
      # The old d365fo-mcp skill stops being indexed and the live related_skills
      # stop naming a server that is off. Runtime files, so this is activation's
      # job; ariadne-undo.py restores them on rollback.
      ${pkgs.python3}/bin/python3 ${./archive-d365fo-skill.py} >&2 || echo "ariadne-skill-archive: FAILED" >&2
      # Post-switch baseline: WITHOUT this, `verify`/`restore` have nothing but the
      # snapshot to compare against, every patched file reads as "changed by another
      # cause" and `restore` skips them all -- the undo would silently do nothing.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./ariadne-undo.py} mark 2>&1); then
        echo "ariadne-undo: FAILED post-switch baseline: $out" >&2
      fi
      )
    '';

  # ── shared D365FO skills: the second external dir, and the archive ───────
  # One snippet for the whole change, chained after the last writer of atlas'
  # config.yaml (hermes-writer-vision). Four steps, in this order, because each
  # one's pre-state is the previous one's output and the undo snapshot must see
  # the BEFORE state of everything this switch moves:
  #
  #   1. snapshot: atlas' config.yaml plus every live skill dir the archive step
  #      is about to move. Idempotent (no-op once after.sha256 exists, so a boot
  #      or a second switch cannot overwrite the original with the patched state).
  #   2. atlas' config.yaml gains the second external_dirs entry, through the same
  #      patcher the ariadne switch uses. The default profile needs no patch: its
  #      config.yaml is Nix-generated from `skills.external_dirs` above.
  #   3. archive: every local copy of a shared name (and the stale third-party
  #      stub) moves to `<skills>/.archive/<name>-20261225`. Nothing deleted; an
  #      existing archive is not overwritten; a failure is named and stops nothing
  #      because activation runs after the switch has already landed.
  #   4. mark: record the post-switch baseline + the archives it created, so the
  #      rollback can tell "this switch moved it" from "something else did".
  #
  # NOT a silent `|| true` in the sense of hiding a failure: each step's own
  # message goes to the journal and the post-switch check re-reads the real config
  # and the real folder, so a skipped patch or a kept local copy fails the switch.
  # Chained after hermes-profile-settings, which is itself after every other writer
  # of atlas' config.yaml (jev, kanban caps, copilot retire, the ariadne pair, the
  # vision pin, the learning pause). One snippet segment, so two writers never race
  # one config.yaml and the snapshot sees the fully-written pre-state.
  system.activationScripts.hermes-shared-d365fo-skills =
    lib.stringAfter [ "users" "hermes-profile-settings" ] ''
      (
      set -u
      # 1. the pre-switch snapshot
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./shared-d365fo-undo.py} snapshot --pre-generation /run/hermes-rebuild/rollback-target 2>&1); then
        echo "shared-d365fo-undo: FAILED pre-switch snapshot: $out" >&2
      fi
      echo "shared-d365fo-undo: $out" >&2
      # 2. atlas gets the second external_dirs entry. Only atlas: the default profile
      #    is Nix-generated, and no other profile gets this tree at all.
      cfg=/var/lib/hermes/.hermes/profiles/atlas/config.yaml
      if [ -f "$cfg" ]; then
        if ! out=$(${pkgs.python3}/bin/python3 ${./add-external-skill-dir.py} "$cfg" ${sharedD365foSkillsPath} 2>&1); then
          echo "shared-d365fo-skills: FAILED external-dirs atlas: $out" >&2
        fi
        echo "shared-d365fo-skills: $out" >&2
      else
        echo "shared-d365fo-skills: FAILED external-dirs atlas: $cfg missing" >&2
      fi
      # 3. the archive. The name list comes from Nix (sharedD365foSkillNames plus the
      #    third-party stub), so this file and the post-switch check agree on it. ONE
      #    shell word for the whole list: the parser reads the single argument after
      #    --names, so a second token would be dropped.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./archive-shared-d365fo-skills.py} --names "${lib.concatStringsSep " " (sharedD365foSkillNames ++ [ "d365-fo-developer" ])}" 2>&1); then
        echo "shared-d365fo-skills: archive reported a failure: $out" >&2
      else
        echo "shared-d365fo-skills: $out" >&2
      fi
      # 4. the post-switch baseline
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./shared-d365fo-undo.py} mark 2>&1); then
        echo "shared-d365fo-undo: FAILED post-switch baseline: $out" >&2
      fi
      echo "shared-d365fo-undo: $out" >&2
      )
    '';

  # ── rollback scope: dossier's one config.yaml ────────────────────────────
  # The ariadne switch's undo restored SEVEN profile config.yaml files plus nine
  # live skill texts and moved seven archived skill dirs back. All of that is
  # applied and verified now, so the automatic rollback must no longer touch those
  # files: restoring the ariadne snapshot today would overwrite the current configs
  # with copies that predate the ariadne change.
  #
  # rollback-to-recorded-generation.sh therefore restores dossier's ONE config.yaml
  # from THIS switch's own snapshot (profile-config-undo.py, taken in the activation
  # below) and no longer calls `ariadne-undo.py restore`. The ariadne snapshot at
  # /home/smolpanda/.hermes/ariadne-pre-switch stays where it is as the record, and
  # the activation's ariadne snapshot/mark calls are no-ops (that script refuses to
  # re-snapshot once `after.sha256` exists), so nothing of it is re-taken or applied.

  # ── the worker vision pin, from auxVision ────────────────────────────────
  # The default profile gets `auxiliary.vision` from Nix; a worker's config.yaml is
  # CLI-owned, so the merge never touches it and every worker kept whichever pin its
  # own file was last written with — one on a retired model whose every
  # `vision_analyze` call returned 403, the rest on older pins the shared value no
  # longer matched. Provider and model come from `auxVision` above, so there is one
  # place to change the pin next time.
  #
  # One loop over every worker profile, each one named in the journal line: a
  # failure in one profile does not stop the others and does not kill activation
  # (a non-zero exit inside the loop would only leave the rest unpatched, and a
  # bare `exit` here would end the whole activation script). The post-switch check
  # reads the real files and fails the switch if any profile still carries the
  # wrong pair.
  #
  # Chained after the ariadne patches: several snippets write this same config.yaml
  # (jev, kanban caps, copilot retire, the ariadne pair), and a later writer must
  # never read a half-patched file. The patcher is a text edit and idempotent, so a
  # switch re-runs it harmlessly and reports "already set — unchanged".
  #
  # NOT a silent `|| true`: a failure leaves that profile on the old pin, so the
  # profile name and the patcher's own message go to the journal, and the
  # post-switch check reads the REAL value out of every worker config.yaml.
  system.activationScripts.hermes-worker-vision =
    lib.stringAfter [ "users" "hermes-ariadne-profile-patches" ] ''
      (
      set -u
      # Snapshot dossier's config.yaml BEFORE the patch, for the rollback. The script
      # is idempotent (once it holds a snapshot it prints and changes nothing), so a
      # switch re-running it is harmless. It is NOT the ariadne snapshot: that one's
      # restore path is no longer wired to the rollback, and re-taking it here would
      # overwrite its seven originals with today's already-patched files.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./profile-config-undo.py} snapshot --pre-generation /run/hermes-rebuild/rollback-target 2>&1); then
        echo "profile-config-undo: FAILED pre-switch snapshot: $out" >&2
      fi
      echo "profile-config-undo: $out" >&2
      for profile in atlas dossier eris janus nix pandr; do
        cfg=/var/lib/hermes/.hermes/profiles/$profile/config.yaml
        if [ -f "$cfg" ]; then
          # A non-zero exit must NOT kill the switch (activation has already landed by
          # then) and must not stop the other profiles, but it MUST be visible: the
          # profile and the setting name go to the journal, never the values, and the
          # post-switch check reads the real pair out of every worker config.yaml and
          # fails the switch if it is not there.
          if ! out=$(${pkgs.python3}/bin/python3 ${./worker-vision.py} "$cfg" "$profile" \
                ${auxVision.provider} ${auxVision.model} 2>&1); then
            echo "worker-vision: FAILED profile=$profile setting=auxiliary.vision: $out" >&2
          fi
          echo "worker-vision: $out" >&2
        else
          echo "worker-vision: FAILED profile=$profile setting=auxiliary.vision: $cfg missing" >&2
        fi
      done
      # Post-switch baseline: WITHOUT this, `restore` has nothing but the snapshot to
      # compare against and would read a later unrelated edit as "changed by something
      # else", skipping the undo. A no-op when the baseline is already there.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pkgs.python3}/bin/python3 ${./profile-config-undo.py} mark 2>&1); then
        echo "profile-config-undo: FAILED post-switch baseline: $out" >&2
      fi
      echo "profile-config-undo: $out" >&2
      )
    '';

  # ── self-learning paused in the worker profiles ──────────────────────────
  # `settings` above only reaches the default profile. Chained after the last writers
  # of these files, so two never race one config.yaml.
  system.activationScripts.hermes-pause-learning =
    lib.stringAfter [ "users" "hermes-janus-plugin-pin" "hermes-worker-vision" ] ''
      ${pkgs.python3}/bin/python3 ${./pause-learning.py} \
        /var/lib/hermes/.hermes/profiles/{atlas,dossier,eris,janus,nix,pandr}/config.yaml
    '';

  # ── per-profile skills dir + profile settings + gateway defaults ──────────
  # Three writers of the same CLI-owned files, one snippet, so nothing races:
  #   1. the extra `skills.external_dirs` entry (add-external-skill-dir.py, one
  #      profile only; its own second-run no-op makes it idempotent);
  #   2. the settings JSON into config.yaml, plus the gateway defaults file;
  #   3. the pre-switch snapshot of both, so a failed switch can put them back.
  #
  # Chained after hermes-pause-learning, which is itself after every other
  # writer of dossier's config.yaml. The patcher decides "already there" on the
  # PARSEOS yaml, and it is a text edit, so a switch re-runs it harmlessly.
  #
  # NOT a silent `|| true`: the failing profile and the setting name go to the
  # journal (never an id, a prompt or a skill name), and the post-switch check
  # reads the real files and fails the switch if the setting is not there.
  system.activationScripts.hermes-profile-settings =
    lib.stringAfter [ "users" "hermes-pause-learning" ] ''
      (
      set -u
      profile=dossier
      profdir=/var/lib/hermes/.hermes/profiles/$profile
      cfg=$profdir/config.yaml

      # 0. the pre-switch snapshot, BEFORE anything in this snippet writes. It is
      #    idempotent: once a snapshot is spent (a completed restore clears it) the
      #    first activation after that takes a fresh one, and every later activation
      #    leaves it alone.
      #
      #    A FAILED snapshot means there is no way back from a patch, so nothing below
      #    runs: the failure is reported and both files stay exactly as they are.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pySettings}/bin/python3 ${./profile-settings-snapshot.py} snapshot --pre-generation /run/hermes-rebuild/rollback-target 2>&1); then
        echo "profile-settings-snapshot: FAILED profile=$profile snapshot: $out" >&2
        echo "profile-settings-snapshot: $profile: nothing patched, both files left as they are" >&2
      else
      echo "profile-settings-snapshot: $out" >&2

      # 1. the read-only tree as an EXTRA external_dirs entry (the CLI-owned config
      #    cannot be declared, so the same patcher carries both entries).
      if [ -f "$cfg" ]; then
        if ! out=$(${pySettings}/bin/python3 ${./add-external-skill-dir.py} "$cfg" ${profileSkillsPath "dossier"} 2>&1); then
          echo "profile-settings: FAILED profile=$profile setting=skills.external_dirs: $out" >&2
        fi
        echo "profile-settings: $out" >&2
      else
        echo "profile-settings: FAILED profile=$profile setting=skills.external_dirs: $cfg missing" >&2
      fi

      # 2. the settings JSON and the gateway defaults. Needs PyYAML: the check is on
      #    the PARSED yaml, because the CLI writes ids as numbers and wraps prompts.
      if ! out=$(${pySettings}/bin/python3 ${./profile-settings.py} \
            $profile "$cfg" \
            ${profileSettingsFile "dossier"} ${profileGatewayFile "dossier"} \
            "$profdir/gateway.json" 2>&1); then
        echo "profile-settings: FAILED profile=$profile setting=discord/session_reset: $out" >&2
      fi
      echo "profile-settings: $out" >&2

      # 3. post-switch baseline. A no-op when it is already there.
      if ! out=$(${pkgs.util-linux}/bin/runuser -u smolpanda -- ${pySettings}/bin/python3 ${./profile-settings-snapshot.py} mark 2>&1); then
        echo "profile-settings-snapshot: FAILED profile=$profile baseline: $out" >&2
      fi
      echo "profile-settings-snapshot: $out" >&2
      fi
      )
    '';

  # ── proactive-gate plugin install ────────────────────────────────────────
  # Relevancy/materiality gate for cron deliveries. Same lifecycle as jev-gate:
  # the plugin dir lives in the profile state dir that the CLI owns, so the
  # flake copies the source in on every switch. Without this, settings
  # plugins.enabled would point at a missing dir after a profile reset.
  #
  # Installed for the default profile ONLY: cron jobs are scheduled and
  # delivered by the default gateway. The worker profiles (atlas, dossier) run
  # kanban cards, not cron ticks, so the hook would never fire there and the
  # copy would be dead weight.
  #
  # decisions.jsonl is written next to this directory at runtime and is NOT
  # installed here - it is the tuning record, and clobbering it on every
  # rebuild would destroy exactly the data the dry-run mode exists to collect.
  system.activationScripts.hermes-proactive-gate = lib.stringAfter [ "users" ] ''
    dest="/var/lib/hermes/.hermes/plugins/proactive-gate"
    mkdir -p "$dest"
    install -o smolpanda -g users -m 0660 -D ${./proactive-gate/plugin.yaml} "$dest/plugin.yaml"
    install -o smolpanda -g users -m 0660 -D ${./proactive-gate/__init__.py} "$dest/__init__.py"
  '';

  # ── dispatch-gate plugin install ─────────────────────────────────────────
  # Same lifecycle as proactive-gate: the plugin dir lives in the profile state
  # dir the CLI owns, so the flake copies the source in on every switch (a
  # profile reset would otherwise leave plugins.enabled pointing at nothing).
  #
  # Default profile ONLY. This gates delegate_task, and Hermes is the only
  # profile the operator dispatches subagents through (atlas/dossier run cards,
  # they do not fan out). Worker-card delegation, if it ever happens, stays
  # ungated by this plugin but is still bounded by kanban.max_in_progress above.
  #
  # decisions.jsonl is runtime state and deliberately NOT installed — it is the
  # tuning record for the MemAvailable floor.
  system.activationScripts.hermes-dispatch-gate = lib.stringAfter [ "users" ] ''
    dest="/var/lib/hermes/.hermes/plugins/dispatch-gate"
    mkdir -p "$dest"
    install -o smolpanda -g users -m 0660 -D ${./dispatch-gate/plugin.yaml} "$dest/plugin.yaml"
    install -o smolpanda -g users -m 0660 -D ${./dispatch-gate/__init__.py} "$dest/__init__.py"
  '';

  # ── quota snapshot scripts ───────────────────────────────────────────────
  # Real subscription quota for CommandCode and OpenCode Go, consumed by the
  # "Quota watch" cron job and available to any skill that wants the numbers.
  #
  # Why flake-owned: both scripts are load-bearing for a cron job, and a profile
  # reset or a fresh box would silently leave the job pointing at a missing file
  # (same failure mode as the jev-gate activation above). Copies live in
  # hosts/smolpanda/quota/.
  #
  # Why the CryptoQuota path is a docker exec: CommandCode's own public API has
  # NO usage route (every /provider/v1/usage, /me, /subscription, /quota returns
  # 404), so 9router's admin endpoint is the only source. That endpoint needs a
  # session cookie, and the login password lives in the container's own env as
  # INITIAL_PASSWORD — running the probe in-container keeps the secret off the
  # host shell and off disk.
  #
  # Why Copilot is no longer read: the org disabled the seat on 2026-12-01
  # (copilot_internal/user -> plan=individual, sku=no_access), so the collector
  # and its card section were removed rather than left failing every tick.
  system.activationScripts.hermes-quota-scripts = lib.stringAfter [ "users" ] ''
    dest="/var/lib/hermes/.hermes/scripts"
    mkdir -p "$dest"
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/quota_snapshot.py "$dest/quota_snapshot.py"
    # quota_live.py writes its own live.json and never latest.json (which holds the
    # _sent_keys the subscription watchdog relies on). Installed with its importer.
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/quota_live.py "$dest/quota_live.py"
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/render_report.py "$dest/render_report.py"
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/timesheet_card.py "$dest/timesheet_card.py"
    install -o smolpanda -g users -m 0770 -D ${harness}/scripts/nix-installed/quota_watch.sh "$dest/quota_watch.sh"
    install -o smolpanda -g users -m 0770 -D ${harness}/scripts/nix-installed/quota_digest.sh "$dest/quota_digest.sh"
    install -o smolpanda -g users -m 0770 -D ${harness}/scripts/nix-installed/usage_digest.sh "$dest/usage_digest.sh"
    install -o smolpanda -g users -m 0770 -D ${harness}/scripts/nix-installed/timesheet_digest.sh "$dest/timesheet_digest.sh"
    # Weekly card chain. These were hand-managed until 2026-12-04, which is how
    # weekly_digest.sh ended up calling a `weekly` renderer kind that did not
    # exist: the wrapper was editable, the renderer was not, and nothing compared
    # them. Installing all four makes that class of drift impossible.
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/weekly_card.py "$dest/weekly_card.py"
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/gcal_meetings.py "$dest/gcal_meetings.py"
    install -o smolpanda -g users -m 0660 -D ${harness}/scripts/nix-installed/weekly_work_report_ods.py "$dest/weekly_work_report_ods.py"
    install -o smolpanda -g users -m 0770 -D ${harness}/scripts/nix-installed/weekly_digest.sh "$dest/weekly_digest.sh"
  '';

  # ── Default (mastermind) + pandr SOUL: one source, two installs ──────────
  # Both were hand-written and unmanaged until 2026-10-11, and their content
  # was already byte-identical (the shared Hindsight policy), so one file
  # serves both. Why flake-owned: the rebuild-trigger knowledge
  # (`touch ~/.hermes/rebuild-trigger`, never `nixos-rebuild switch` from an
  # agent) is spread across many skills that an agent has to *choose* to load
  # at the right moment, which is why it kept getting missed. SOUL.md is slot
  # #1 of the system prompt — always in context — so pinning it here is what
  # actually raises the hit rate. Edit hosts/smolpanda/default-SOUL.md, not the
  # profile dirs (activation overwrites them; the epoch bump restarts the
  # default gateway so the new content is read).

  # Run with full access to the smolpanda home so Hermes can drive the user's
  # opencode CLI (auth in ~/.local/share/opencode) and reach git/ssh configs.
  # Worker gateways (defined at top of file): each worker profile runs its own
  # gateway systemd service so it connects to Discord as its own bot.
  # Single mkMerge so it composes with the module's own systemd.services defs.
  systemd.services = lib.mkMerge [
    (lib.mergeAttrsList (map (name: {
      "hermes-gateway-${name}" = workerGateway name;
    }) workerProfiles))
    {
      hermes-agent = {
        environment.HOME = lib.mkForce "/home/smolpanda";
        # Gateway-level Discord allowlist. The gateway authz layer reads this
        # from the ENVIRONMENT only (config allow_from gates the adapter, not
        # the gateway), so both accounts must be here too.
        environment.DISCORD_ALLOWED_USERS = discordAllowedUsers;
        # Epoch forces gateway restart on switch (config.yaml rewrites land
        # after restartTriggers hash, so settings changes never restart it).
        # 2026-09-30: bumped 2 -> 3 for the work/atlas gpt-6-luna rollout.
        # 2026-10-11: bumped 3 -> 4 so the flake-owned default/SOUL.md (the
        # rebuild-trigger knowledge that must live in slot #1) lands in the
        # running gateway — the SOUL is written by an activation script, so
        # restartTriggers cannot hash its new content within the same switch.
        # 2026-10-22: bumped 4 -> 5 for the approvals policy (allowlist + 30m
        # timeout + deny floor) so the running gateway stops raising cards that
        # time out silently on Discord.
        # 2026-10-22 (2): bumped 5 -> 6 to restart the gateway after the
        # jev-gate plugin landed (plugins load once per process).
        # 2026-10-31: bumped 6 -> 7 for discord.allow_from (the alt account).
        # 2026-11-01: bumped 7 -> 8 so the gateway respawns the jev MCP child
        # from the new jev-mcp store path (dual-backend build). MCP stdio
        # servers are spawned once per gateway process, so a switch alone
        # leaves the old binary — and its stale ORVIX-only config — running.
        # 2026-11-07: bumped 8 -> 9 so the proactive-gate plugin actually loads.
        # plugins.enabled gained the entry and the activation script copied the
        # source in, but the running gateway had been up since 2026-11-02 and
        # plugins are loaded ONCE per process — the config was correct and
        # completely inert until this bump forced the restart.
        # 2026-11-14: bumped 9 -> 10 for the d365fo-mcp schema-5 binary. The
        # restartTriggers hash on config.yaml did NOT fire (the file is written
        # during activation), so the gateway kept a Nov-7 child running the old
        # tool set against a schema-5 index -> every d365fo call returned
        # schema_mismatch. MCP stdio children spawn once per process.
        # 2026-11-14 (later): bumped 10 -> 11 so the gateway respawns the
        # d365fo-mcp MCP child from the issue-burndown binary (587fbf7 ->
        # 68a7de4: scan-stop classification #1/#7/#14, claims-includes-members
        # #2, excerpt envelope #3/#4, AxMenu parser, scan-cursor round-trip
        # #17). Same failure mode as the line above: the switch replaced the
        # store path and the unit file, but systemd did not restart the
        # service, so the 03:38 gateway kept the pre-burndown child alive.
        # 2026-11-15: bumped 11 -> 12 for auxiliary.vision moving from
        # commandcode/meta/muse-spark-1.3-contributor to
        # 9router/ocg/muse-spark-1.3-contributor. CommandCode credits hit zero
        # and vision had been failing with _AuxProbeClientStub. Same trap as
        # 2026-11-14: the config.yaml restartTrigger cannot fire because the
        # file is rewritten during activation, so the epoch is the only lever.
        # 2026-11-15 (later): bumped 12 -> 13 for the d365fo-mcp schema-6
        # binary (68a7de4 -> a982773: citation verified/mode derived from the
        # file, stale_index precedence, named empty states, table-extension
        # composition 46 -> 262). Binary and index must move together: schema 5
        # and 6 refuse each other, and the MCP stdio child is spawned once per
        # gateway process, so the pointer swap alone would leave a schema-5
        # client talking to a schema-6 generation.
        # 2026-11-15 (later still): bumped 13 -> 14 for the get_object stale-state
        # fix (a982773 -> 6d18bf7). get_object was the one surface reporting a
        # changed file as coverage_gap instead of stale_index; the index is
        # unchanged (same schema 6, same generation), so only the binary moves.
        # 2026-11-16: bumped 14 -> 15 for the UX-feedback binary
        # (6d18bf7 -> 02a1a8a). Five feedback items are new tools (outline,
        # list_members, callers, read_objects) plus the fix that made source
        # bodies real X++ rather than the <Method><Source><![CDATA[ wrapper.
        # The index is unchanged — same schema 6, same generation — so only
        # the binary moves and no rebuild of the catalog is needed.
        # 2026-11-16 (later): bumped 15 -> 16 for the review-fix binary
        # (02a1a8a -> 2038ff3). read_object's named methods now lead the page
        # axis, so a table's requested body is reachable at any budget;
        # read_objects refuses budget_too_small rather than returning
        # truncated-with-no-cursor; callers scans the whole corpus by default
        # and has --exhaustive. Index unchanged (schema 6, same generation).
        # 2026-11-16 (last): bumped 16 -> 17 for the callers --exhaustive budget
        # fix (2038ff3 -> 403ae13). server.go handed d365fo_callers the generic
        # 4s query default, which made CallersDefaultTimeoutMS (120s) unreachable
        # dead code on the MCP path — exhaustive callers stopped at ~8% of the
        # corpus and could not answer "nothing calls this". Now `timeout_ms` is
        # honoured and an unspecified budget defers to callers' own default.
        # Index unchanged (schema 6, same generation): binary only.
        #
        # Derived, not counted — see the atlas block above for the 2026-11-16
        # incident where a hand-incremented epoch raced between two sessions and
        # silently left a stale MCP child. d365foEpoch is the store hash of the
        # d365fo-mcp binary, so any new binary changes this string and systemd
        # restarts the gateway with no human bookkeeping.
        # 2026-11-18: bumped 17 -> 18 for the pixel-agents office. Atlas runs
        # kanban cards, which is exactly the traffic worth watching: the hook
        # bridge is wired into atlas/config.yaml by activation, and shell hooks
        # register only at gateway boot. Carries pixelAgentsEpoch so a bridge
        # edit forces the restart (see the default profile's comment).
        # 2026-11-28: bumped 18 -> 19 so the gateway picks up
        # platforms.webhook (proactive watchers POST to 127.0.0.1:8644).
        # Platform adapters connect at gateway START; a config-only change
        # would leave the listener absent and every watcher POST refused.
        # 2026-11-29: hand counter replaced by soulEpoch, derived from the
        # SOUL.md sources — see the comment near d365foEpoch.
        # 2026-12-25: carries sharedD365foSkillsEpoch. The default profile gets the
        # shared D365FO skill tree through the second external_dirs entry written by
        # activation (after restartTriggers hashes config.yaml), so the epoch is what
        # makes the running gateway re-read the index and see the nine skills.
        environment.HERMES_CONFIG_EPOCH = "${soulEpoch}-${researchSourcesEpoch}-${compressionEpoch}-${ariadneEpoch}-${sharedSkillsEpoch}-${sharedD365foSkillsEpoch}-${pixelAgentsEpoch}-${dispatchGateEpoch}-${copilotRetireEpoch}-${learningPauseEpoch}-${kanbanDispatchOwnerEpoch}-${jevGateEpoch}";
        serviceConfig.ReadWritePaths = [ "/home/smolpanda" ];
        # Cgroup memory caps (2026-11-24). Previously BOTH were infinity, which
        # is why the kernel OOM killer picked victims host-wide instead of
        # failing inside the cgroup: on 2026-11-19 it killed hermes-agent's own
        # MainThread at 3.7G twice, plus chromium at oom_score_adj=300, and took
        # the dispatcher and every in-flight worker with it.
        #
        # Kanban workers are CHILDREN of this unit (same cgroup, since
        # _default_spawn uses plain Popen), so this ceiling covers the gateway
        # AND its workers — the unit that actually needs a limit.
        #
        # MemoryHigh is set CLOSE to MemoryMax on purpose. The old 800M high /
        # 1200M max shape on the worker gateways produced pure throttling, not
        # kills: 280,988 throttle events, patch writes hanging, `echo hi` taking
        # 57s. A wide gap between high and max buys reclaim stalls, not safety.
        #
        # 4G with max_in_progress=2 (2 workers ~1G each + ~600M gateway) leaves
        # headroom for one spike. Nothing here makes a >2G single task safe —
        # that must not be carded to a worker at all (builds, nix eval, npm
        # install); it belongs in the parent session, which the dispatch-gate
        # plugin's block message says explicitly.
        #
        # OOMPolicy=stop + Restart=always means hitting the cap restarts the
        # gateway in 5s; in-flight cards are reclaimed and re-queued by the
        # dispatcher, which is a scoped failure instead of a random host-wide kill.
        serviceConfig.MemoryHigh = "3G";
        serviceConfig.MemoryMax = "4G";
        # Restart the gateway when the generated config.yaml or the merged .env
        # changes (auxiliary.vision, mcp_servers, secrets from sops, ...).
        # Without this, a nixos-rebuild switch regenerates them but the running
        # process never re-reads them.
        restartTriggers = [
          resetRules
          "/var/lib/hermes/.hermes/config.yaml"
          "/var/lib/hermes/.hermes/.env"
          "/var/lib/hermes/.hermes/SOUL.md"
          # Plugin sources: plugins are loaded ONCE per gateway process, so a
          # changed plugin file would not take effect until a manual restart.
          "/var/lib/hermes/.hermes/plugins"
          "/run/secrets/hermes-extra"
        ];
        serviceConfig.TimeoutStartSec = "300";
      };
      # Root rebuild trigger for the Hermes agent. The agent writes
      # /home/smolpanda/.hermes/rebuild-trigger; this .path unit sees the file
      # appear and the oneshot applies the flake as root — the agent never needs
      # sudo (its unit runs NoNewPrivileges). The service deletes the trigger
      # first so each write fires exactly one rebuild.
      hermes-rebuild = {
        description = "Rebuild the smolpanda NixOS system from the local flake";
        wants = [ "network-online.target" ];
        after = [ "network-online.target" ];
        # THE UNIT MUST NOT BE RESTARTED BY ITS OWN SWITCH.
        #
        # This unit runs `nixos-rebuild switch`, and switch-to-configuration
        # restarts any active unit whose definition changed. When the definition
        # changes -- as it does in the very commit that adds the rollback, the
        # post-check and ExecStopPost -- systemd would stop this unit to restart it,
        # killing the nixos-rebuild that is midway through applying the change. The
        # switch would die part-applied, and the new unit that was supposed to guard
        # it would be exactly the thing that broke it.
        #
        # nixos-upgrade sets both of these for the same reason; this mirrors it.
        #   restartIfChanged = false  -> definition changes are picked up next run
        #   X-StopOnRemoval = false   -> removing the unit does not stop a running one
        restartIfChanged = false;
        unitConfig.X-StopOnRemoval = false;
        # Belt and braces for a failed switch: OnFailure still posts if ExecStopPost
        # cannot run. It is a [Unit] key -- putting it in serviceConfig makes systemd
        # log "Unknown key 'OnFailure' in section [Service], ignoring", and because the
        # unit then has no recognised start command it refuses to load at all
        # ("Service has no ExecStart="). That is how the first drill attempt failed
        # silently: the path unit could not even queue the job.
        unitConfig.OnFailure = [ "hermes-rebuild-notify.service" ];
        serviceConfig = {
          Type = "oneshot";
          User = "root";
          WorkingDirectory = "/home/smolpanda/nix-config";
          Environment = [
            "PATH=${pkgs.nix}/bin:${pkgs.git}/bin:${pkgs.coreutils}/bin:/run/current-system/sw/bin"
            # DRILL OVERRIDE, and nothing else reads it. The post-check compares the
            # gateway's resolved api_url against the Nix option; pointing this at any
            # other value makes that comparison fail deterministically, BEFORE a gateway
            # is restarted, so the rollback can be exercised without damaging anything.
            #
            # Empty by default, which the post-check treats as "no override" and falls
            # back to the option value. Arming the drill is then a drop-in that sets this
            # variable plus a trigger touch: no edit, no rebuild, and nothing to remember
            # to revert in a commit.
            "HINDSIGHT_EXPECT_URL_OVERRIDE="
          ];
          # Snapshot the flake into a root-owned location: Nix refuses to open
          # a git repo owned by another user, so the agent's repo
          # (/home/smolpanda) must be copied before the root switch can read it.
          # Deploys come from COMMITS. There is no dirty-tree escape hatch: the
          # deploy path clones HEAD, so honouring a "dirty switch" would deploy the
          # clean commit while claiming `<sha>-dirty`, and the uncommitted edits
          # would silently not ship. A hatch that lies is worse than no hatch --
          # iterate by committing to a branch instead.
          #
          # Untracked files are ignored (--untracked-files=no): they cannot reach a
          # clone of HEAD, so they cannot affect what is deployed, and refusing over
          # them would block a switch for a stray scratch file.
          ExecStartPre = [
            # ONE SWITCH AT A TIME, and an already-armed rollback is not yours to cancel.
            #
            # If the timer is active, a previous switch is still unverified. Re-entering
            # here would overwrite its rollback target and, worse, its arm-rollback would
            # stop that timer and fail to re-arm (transient name taken) -- leaving a failed
            # switch with nothing to undo it. That is exactly what happened at 14:33 on
            # 2026-12-06: a queued second start ran after the first failed, disarmed the
            # pending rollback and died on the name collision, so the generation stayed.
            "${pkgs.writeShellScript "refuse-while-armed" ''
              set -eu
              if ${pkgs.systemd}/bin/systemctl is-active --quiet hermes-rebuild-rollback.timer; then
                echo "REFUSING: a rollback timer is already armed — a previous switch is"
                echo "still unverified. Let it fire or expire before switching again."
                exit 1
              fi
              echo "no rollback armed; this switch owns the timer"
            ''}"
            # CONSUME THE TRIGGER FIRST, before anything heavy runs. It used to be deleted
            # as the last ExecStartPre, so for the ~90 seconds a switch takes, the trigger
            # was still present. hermes-rebuild has no --on-failure=keep-going, so when the
            # post-check failed and the unit was torn down, the .path unit saw the file and
            # queued the whole switch AGAIN -- re-running arm-rollback, which stopped the
            # timer that was supposed to fire and failed to re-arm it (its transient name
            # was still taken). Result: a failed switch with NOTHING armed, the exact
            # opposite of what the timer exists for. Seen live 2026-12-06 14:33.
            "${pkgs.coreutils}/bin/rm -f /home/smolpanda/.hermes/rebuild-trigger"
            "${pkgs.coreutils}/bin/rm -rf /root/.hermes-rebuild-flake"
            "${pkgs.writeShellScript "refuse-dirty-tree" ''
              set -eu
              # The repo is an argument so this can be exercised against a scratch
              # clone in both directions -- a guard that cannot be tested is a guard
              # nobody knows works. The unit calls it with no argument.
              repo="''${1:-${hermesDir}}"
              g() { git -c safe.directory='*' -C "$repo" "$@"; }
              dirty="$(g status --porcelain --untracked-files=no)"
              if [ -n "$dirty" ]; then
                echo "REFUSING to switch a dirty working tree:"
                printf '%s\n' "$dirty" | head -20
                echo
                echo "A deployed generation must come from a commit, so the running"
                echo "system can be traced to one. Commit the change (a branch is"
                echo "fine), then re-touch the trigger. Untracked files do not block."
                exit 1
              fi
              echo "tree clean at $(g rev-parse --short HEAD)"
            ''}"
            # Clone the rev that was just checked, rather than copying the tree and
            # hoping it has not changed since. `cp -r` after a `git status` is a
            # check-then-use race: a write landing between the two puts uncommitted
            # content into a generation the guard reported as clean. Cloning HEAD
            # and detaching onto that exact sha makes "what was checked" and "what
            # is deployed" the same object.
            #
            # -c safe.directory='*' on the clone ITSELF, not only on later commands:
            # the source repo belongs to smolpanda and this runs as root, and git
            # refuses a repository it considers dubiously owned -- so the ownership
            # check has to be relaxed for the process that opens the source.
            "${pkgs.writeShellScript "clone-checked-rev" ''
              set -eu
              repo="''${1:-${hermesDir}}"
              rev="$(git -c safe.directory='*' -C "$repo" rev-parse HEAD)"
              git -c safe.directory='*' clone --quiet --no-local --no-hardlinks "$repo" /root/.hermes-rebuild-flake
              git -c safe.directory='*' -C /root/.hermes-rebuild-flake checkout --quiet --detach "$rev"
              deployed="$(git -c safe.directory='*' -C /root/.hermes-rebuild-flake rev-parse HEAD)"
              [ "$deployed" = "$rev" ] || { echo "clone-checked-rev: HEAD is $deployed, expected $rev"; exit 1; }
              echo "deploying $deployed"
            ''}"
            "${pkgs.coreutils}/bin/chown -R root:root /root/.hermes-rebuild-flake"
            # KEEP THE INPUT SOURCES IN THE STORE, REVISION-AWARE.
            #
            # nix has no setting that roots flake *source* inputs (keep-outputs and
            # keep-derivations only cover build outputs/derivations), and a GC root
            # names one store path -- so a bump of flake.lock unroots the new
            # revision. Hence re-derive the roots from the flake on EVERY switch
            # rather than pinning today's paths once.
            #
            # This is the reason the 00:03 switch on 2026-12-15 failed: nix-gc had
            # deleted jev-mcp's source at 00:00:22, so nix had to open the live
            # clone, and root's git refused it as dubiously owned. Re-rooting here
            # means the store copy is already present and that path is never taken.
            #
            # Runs AS THE OWNER on purpose. Root cannot open git+file:// clones in
            # /home/smolpanda until base.nix's scoped /etc/gitconfig is installed --
            # and that file is written by this very switch, so depending on it here
            # would fail the first time it matters. The committed HEAD is what gets
            # cloned above, so the owner's checkout has the same flake.lock.
            #
            # Not fatal: if rooting fails the switch is no worse off than before it
            # existed, so warn instead of refusing a deploy over a cache warm-up.
            "${pkgs.writeShellScript "root-flake-inputs" ''
              set -u
              # HOME explicitly: nix needs it to find the owner's ~/.gitconfig, and
              # runuser's PAM HOME is not something to bet a deploy path on.
              ${pkgs.util-linux}/bin/runuser -u smolpanda -- \
                ${pkgs.coreutils}/bin/env HOME=/home/smolpanda \
                ${pkgs.bash}/bin/bash ${./root-flake-inputs.sh} \
                  ${hermesDir} /home/smolpanda/.hermes/flake-input-roots \
                || echo "root-flake-inputs: failed; continuing unrooted" >&2
            ''}"
            # ARM THE ROLLBACK before the switch can change anything.
            #
            # This unit IS the switch path, so without this every switch is
            # unguarded: generations 252 and 253 both ran with no automatic way
            # back, and the 15-minute rollback the protocol requires existed only
            # when the agent was awake to run it by hand. Recording the generation
            # that is live right now, then arming a timer, makes "switch back" a
            # property of the unit instead of a thing someone remembers.
            "${pkgs.writeShellScript "arm-rollback" ''
              set -eu
              mkdir -p /run/hermes-rebuild
              readlink -f /run/current-system > /run/hermes-rebuild/rollback-target
              date +%s > /run/hermes-rebuild/armed-at
              # A fresh switch starts with NO confirmation. Nothing deleted this
              # before, so a healthy marker left by an earlier switch survived into the
              # next one: on 2026-12-06 the rollback refused because the marker named a
              # generation from the previous confirmed switch. It refused, which is the
              # safe direction, but for the wrong reason -- the marker should never have
              # been there. Deleting it up front makes "no marker" mean exactly what it
              # says: this generation has not been verified yet.
              rm -f /run/hermes-rebuild/healthy
              # A fresh switch starts with an empty restart list. Nothing truncated this
              # before, and /run survives a switch, so the list grew across runs and the
              # operator prompt named each unit two, three, then four times.
              rm -f /run/hermes-rebuild/gateways-restarted
              cat /run/hermes-rebuild/rollback-target
              # Pinned systemd binaries, not /run/current-system/sw/bin: this step
              # runs immediately before the switch, and that symlink is exactly what
              # the switch repoints. Using the pinned store paths removes the race
              # and the "command not found" that a half-switched PATH would produce.
              # Only clear the SERVICE's failed state. Do NOT stop the timer here: the
              # guard above has already established that none is armed, and stopping one
              # was how a re-entrant run disarmed a pending rollback.
              ${pkgs.systemd}/bin/systemctl reset-failed hermes-rebuild-rollback.service 2>/dev/null || true
              # DRY RUN THE INSTALLED SCRIPT FIRST. This runs the same file the timer
              # will run, as the same user, with the same interpreter -- so a script
              # that cannot execute refuses the switch instead of being discovered by
              # a timer that fires into nothing 15 minutes later. On 2026-12-05 that
              # exact failure happened: the timer exec'd a 0644 copy and died with
              # 203/EXEC while the switch reported success.
              ${pkgs.bash}/bin/bash ${rollbackScript} --dry-run >/dev/null || {
                echo "REFUSING to arm a rollback that cannot execute:" >&2
                ${pkgs.bash}/bin/bash ${rollbackScript} --dry-run >&2 || true
                exit 1
              }
              # ...and arm through bash, not by exec'ing the file, so a lost exec bit
              # degrades to a clean failure instead of EACCES at fire time.
              #
              # OnFailure on the transient unit: a rollback that fails must reach the
              # operator. Without it the timer fires, the unit dies, and nobody is
              # told -- which is precisely how the 17:05 attempt was missed.
              # The .timer and the .service share a base name by design, so the collision
              # message at 14:33 ("...service was already loaded or has a fragment file")
              # was a leftover SERVICE, not the timer. Clear that service explicitly by
              # reset-failed above, and give the run a unique scope so a stale unit from a
              # previous switch can never block the new one.
              #
              # OnFailure points at the notice unit that actually exists
              # (hermes-rebuild-notify), not a "-onfailure" name that resolves to nothing.
              # And DRY-RUN FIRST: a timer armed into a script that cannot run is worse
              # than no timer, because it looks guarded.
              # THE FUSE. 15 minutes by default; a file can shorten it for a drill, so
              # the rollback can be proved in three minutes instead of fifteen. This is
              # the only way to test it without also testing the operator's patience.
              #
              # Validated rather than trusted: systemd-run takes an arbitrary --on-active
              # string, and a malformed one fails the arm, which fails the switch. An
              # unreadable or empty file falls back to the production value.
              DELAY=15min
              DELAY_FILE=/home/smolpanda/.hermes/rollback-delay
              if [ -r "$DELAY_FILE" ]; then
                CANDIDATE="$(cat "$DELAY_FILE" 2>/dev/null || true)"
                case "$CANDIDATE" in
                  [0-9]|[0-9][0-9]|[0-9]s|[0-9][0-9]s|[0-9]m|[0-9][0-9]m|[0-9]min|[0-9][0-9]min)
                    DELAY="$CANDIDATE"
                    echo "rollback fuse shortened to $DELAY by $DELAY_FILE" ;;
                  "") : ;;
                  *) echo "ignoring $DELAY_FILE (\"$CANDIDATE\" is not a duration); using $DELAY" ;;
                esac
              fi
              ${pkgs.systemd}/bin/systemd-run --quiet --collect --on-active="$DELAY" \
                --unit=hermes-rebuild-rollback \
                -p OnFailure=hermes-rebuild-notify.service \
                ${pkgs.bash}/bin/bash ${rollbackScript} --execute
            ''}"
          ];
          ExecStart = "${pkgs.nixos-rebuild}/bin/nixos-rebuild switch --flake /root/.hermes-rebuild-flake#smolpanda";
          # --expect-url falls back to the option value when the override is empty, so a
          # normal switch is byte-for-byte the same command as before.
          ExecStartPost = "${pkgs.writeShellScript "hermes-post-switch" ''
            exec ${pkgs.python3}/bin/python3 ${postSwitch} \
              --expect-url "''${HINDSIGHT_EXPECT_URL_OVERRIDE:-${hindsightApiUrl}}" \
              --expect-bank ${hindsightBankId} \
              --expect-vision-provider ${auxVision.provider} \
              --expect-vision-model ${auxVision.model} \
              --settings-profile dossier \
              --settings-python ${hermesPkg.passthru.hermesVenv}/bin/python3 \
              --settings-script ${./profile-settings-check.py} \
              --settings-json ${profileSettingsFile "dossier"} \
              --settings-gateway ${profileGatewayFile "dossier"} \
              --settings-skills-dir ${profileSkillsPath "dossier"} \
              --d365fo-skills-dir ${sharedD365foSkillsPath} \
              --d365fo-skill-names "${lib.concatStringsSep " " sharedD365foSkillNames}" \
              --d365fo-archive-names "d365-fo-developer" \
              --shared-skills-dir ${sharedSkillsPath}
          ''}";

          # A FAILED SWITCH MUST BE VISIBLE. ExecStartPost only runs when ExecStart
          # succeeds, so a switch that fails to apply would otherwise leave the
          # rollback armed and tell nobody -- the operator would find out at the
          # reboot. ExecStopPost runs in every terminal state (including failure) and
          # is where the unit's own result is known, so the notice can say whether the
          # switch failed or the check failed.
          #
          # ExecStopPost is used rather than OnFailure because OnFailure cannot
          # distinguish a failed switch from a failed check, and because it fires only
          # on failure -- this fires on success too and stays silent unless something
          # went wrong, which keeps the "healthy switch is quiet" property.
          ExecStopPost = "${pkgs.writeShellScript "rebuild-notify" ''
            set -u
            # Announce ALWAYS, then decide whether to shout. A silent script leaves no
            # trace, so "did ExecStopPost run?" could not be answered after the 16:17
            # failure -- absence of output is indistinguishable from absence of the
            # process. One line to the journal makes the hook auditable.
            echo "rebuild-notify: invoked (result=$SERVICE_RESULT exit=$EXIT_STATUS) at $(${pkgs.coreutils}/bin/date -Is)"
            # Only speak when this run was not a clean success.
            [ "$EXIT_STATUS" = "0" ] && [ "$SERVICE_RESULT" = "success" ] && exit 0
            # HERMES_HOME explicit so the profile is deterministic; HOME left alone
            # because root's own HOME is correct and overriding it was a misdiagnosis.
            ${pkgs.coreutils}/bin/env HERMES_HOME=/var/lib/hermes/.hermes \
              "${hermesPkg}/bin/hermes" send ${hermesSend} \
              "**hermes-rebuild FAILED** (result=$SERVICE_RESULT, exit=$EXIT_STATUS). The rollback timer is armed and will return the previous generation unless someone confirms. journalctl -u hermes-rebuild -n 50" || true
          ''}";

        };
      };
      # Target of hermes-rebuild's OnFailure. Separate unit so a failure notice still
      # goes out even if the main unit's own ExecStopPost could not run.
      hermes-rebuild-notify = {
        description = "Post a Discord notice when hermes-rebuild fails";
        serviceConfig = {
          Type = "oneshot";
          User = "root";
          # ExecStart is NOT a shell: a trailing `|| true` was passed to `hermes` as
          # literal argv and the unit died with "unrecognized arguments: || true",
          # which is exactly why no FAIL notice arrived on 2026-12-05 16:17. The
          # shell wrapper is load-bearing, not decoration.
          ExecStart = "${pkgs.writeShellScript "rebuild-notify-onfailure" ''
            # NO `set -u` here. The ExecStopPost script that this was copied from reads
            # $SERVICE_RESULT and $EXIT_STATUS, which systemd exports to ExecStopPost but
            # NOT to an OnFailure unit -- so under `set -u` the script died with
            # "EXIT_STATUS: unbound variable" at 14:33 and the notice never went out.
            # A notice script must not be able to fail on its own diagnostics.
            echo "rebuild-notify-onfailure: invoked at $(${pkgs.coreutils}/bin/date -Is)"
            # Do not assert the timer is armed: this unit cannot see that, and at 14:33 it
            # was not. Say what is true and point at the log.
            ${pkgs.coreutils}/bin/env HERMES_HOME=/var/lib/hermes/.hermes \
              "${hermesPkg}/bin/hermes" send ${hermesSend} \
              "**hermes-rebuild FAILED** (OnFailure). Check whether a rollback is armed before retrying; journalctl -u hermes-rebuild -n 50" || true
          ''}";
        };
      };
      # Nightly SQLite integrity check for every Hermes state.db.
      #
      # On 2026-11-01 the gateway replied "session storage could not be written"
      # and stopped the turn: state.db's `sessions` b-tree was malformed, so
      # INSERT failed while PK lookups still worked. Worse, after a restart
      # PRAGMA quick_check returned `ok` (WAL replay rewrote the page) even
      # though 108 session rows had already been silently dropped, orphaning
      # 12,403 messages. quick_check alone is therefore NOT proof of health.
      #
      # This timer runs hosts/smolpanda/db-integrity-check.py, which also
      # compares row counts to a stored baseline so slow row loss shows up as
      # drift. Silent when healthy; a non-zero exit surfaces in
      # `systemctl --failed`.
      hermes-db-integrity = {
        description = "Check Hermes state.db files for corruption and row loss";
        serviceConfig = {
          Type = "oneshot";
          User = "smolpanda";
          Group = "users";
          Environment = [
            "HERMES_HOME=/var/lib/hermes/.hermes"
            "PATH=${pkgs.coreutils}/bin:/run/current-system/sw/bin"
          ];
          ExecStart = "${pkgs.python3}/bin/python3 ${./db-integrity-check.py}";
          Restart = "no";
        };
      };
    }
  ];

  systemd.timers.hermes-db-integrity = {
    description = "Nightly Hermes state.db integrity check";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 04:17:00";
      Persistent = true;
      RandomizedDelaySec = "5m";
    };
  };

  # Root rebuild trigger for the Hermes agent. The agent writes
  # /home/smolpanda/.hermes/rebuild-trigger; this .path unit sees the file
  # appear and the oneshot applies the flake as root — the agent never needs
  # sudo (its unit runs NoNewPrivileges). The service deletes the trigger
  # first so each write fires exactly one rebuild.
  # ── drill marker ─────────────────────────────────────────────────────────
  # A harmless file whose CONTENT is committed. It exists so a drill switch produces a
  # different store path from the generation it replaces: nixos-rebuild is reproducible,
  # so a switch that changes nothing yields the identical toplevel, the rollback target
  # equals the live generation, and the rollback correctly reports "already on the target
  # — nothing to do". That is right behaviour and a useless drill. Seen 2026-12-06 14:58.

  # One `environment.etc` assignment, because a second one (a dotted `environment.etc."x"`
  # plus a whole-attrset definition) is two definitions of the same option and Nix
  # refuses that. Everything this file puts under /etc is merged in the one block here.

  # The ONE fixed path every profile's skills.external_dirs names. It is a symlink
  # Nix repoints on every switch, so a config that the CLI owns never carries a
  # store path that changes on rebuild.
  #
  # ONE assignment, not two: `environment.etc."a".source` and a later
  # `environment.etc = {...}` are two definitions of the same option and Nix refuses
  # them as such. So the shared entry and the per-profile ones are merged here.
  #
  # The per-profile tree uses the same fixed-path trick, for the profiles in
  # profileSkillsFor only. A profile not in that list gets no /etc entry at all, so
  # it cannot be pointed at one of these skills, and a switch that removes a profile
  # from the list drops its entry.
  environment.etc = {
    "hermes-drill-marker".text = "drill-02\n";
    # The ONE fixed path every profile's skills.external_dirs names. It is a symlink
    # Nix repoints on every switch, so a config that the CLI owns never carries a
    # store path that changes on rebuild.
    #
    # The per-profile tree uses the same fixed-path trick, for the profiles in
    # profileSkillsFor only. A profile not in that list gets no /etc entry at all, so
    # it cannot be pointed at one of these skills, and a switch that removes a profile
    # from the list drops its entry.
    "hermes/shared-skills".source = sharedSkills;
    # The D365FO tree, for the two profiles that get it. Same fixed-path trick: the
    # value written into atlas' config.yaml stays correct across rebuilds while the
    # symlink under /etc is repointed to the new store path.
    "hermes/shared-skills-d365fo".source = sharedD365foSkills;
  } // lib.listToAttrs (map (p: lib.nameValuePair "hermes/profile-skills/${p}" {
    source = profileSkillsTree p;
  }) profileSkillsFor);

  systemd.paths.hermes-rebuild = {
    description = "Watch for the Hermes rebuild trigger file";
    wantedBy = [ "multi-user.target" ];
    pathConfig.PathExists = "/home/smolpanda/.hermes/rebuild-trigger";
  };

  sops.secrets."hermes-env" = { };
  # Extra Hermes secrets (NOTION_TOKEN, TAVILY_API_KEY) in their own sops file.
  # Encrypted for the host ssh key (so sops-nix decrypts it at build) AND the
  # user's age key at ~/.config/sops/age/keys.txt (so the agent can edit it
  # without root). Kept separate from hermes-env because sops CLI cannot use
  # ssh keys as age identities (sops-nix can), so edits to hermes-env would
  # require root.
  sops.secrets."hermes-extra" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
  };
  sops.secrets."9router-api-key" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
  };
  sops.templates."hermes-9router.env" = {
    content = "NINE_ROUTER_API_KEY=${config.sops.placeholder."9router-api-key"}";
  };
  # Google OAuth for the proactive calendar lane, stored as opaque single-line
  # JSON strings so nothing has to parse YAML to use them.
  #
  # The SEED, not the runtime token: client_id/client_secret/refresh_token/
  # scopes only. The access token is minted at runtime and expires within the
  # hour, so storing it would put a live credential in the nix store and be
  # stale before the next boot.
  #
  # Mode 0600 + owner smolpanda because google_api.py rewrites this file
  # whenever it refreshes the access token: the activation script below
  # symlinks $HERMES_HOME/google_token.json at the decrypted secret, so the
  # refresh writes into tmpfs and is discarded at reboot, when
  # sops-install-secrets re-decrypts the stored seed. sops stays authoritative
  # — after a real re-auth push the new seed back with
  # `sops set secrets/secrets-extra.yaml '["google-oauth-seed"]' --value-file …`.
  sops.secrets."google-oauth-seed" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
    owner = "smolpanda";
    group = "users";
    mode = "0600";
  };
  sops.secrets."google-oauth-client-secret" = {
    sopsFile = ../../secrets/secrets-extra.yaml;
    owner = "smolpanda";
    group = "users";
    mode = "0600";
  };
  # Point the two Google credential paths at the decrypted secrets. Symlinks
  # rather than copies because the token file is written to on every refresh;
  # a copy would drift from sops and a symlink cannot.
  system.activationScripts.hermes-google-oauth = lib.stringAfter [ "users" ] ''
    if [ -e ${config.sops.secrets."google-oauth-seed".path} ]; then
      for pair in \
        "${config.sops.secrets."google-oauth-seed".path}:google_token.json" \
        "${config.sops.secrets."google-oauth-client-secret".path}:google_client_secret.json"
      do
        src="''${pair%%:*}"
        name="''${pair##*:}"
        dst="/var/lib/hermes/.hermes/$name"
        if [ -f "$dst" ] && [ ! -L "$dst" ]; then
          rm -f "$dst"   # plaintext copy from before this change
        fi
        ln -sfn "$src" "$dst"
        chown -h smolpanda:users "$dst"
      done
    else
      echo "hermes-google-oauth: $src not decrypted yet — skipping" >&2
    fi
  '';
}
