{ config, lib, pkgs, ariadne, enigma, ... }:
let
  ariadnePkg = ariadne.packages.x86_64-linux.default;

  # ONE config for every user and every profile, whatever their HOME is. The CLI
  # looks at $ARIADNE_CONFIG first, so a wrapper that exports it makes the path
  # irrelevant to the caller. The content lives in enigma (this repo is public,
  # so the custom-model prefix list must not), same pull request as the rest of
  # the switch, installed from the enigma flake input.
  #
  # index: the ariadne index directory (built 2026-12-24, generation 7506cacd).
  # custom_model_prefixes: the customer model prefixes, so a miss on one reads as
  # "not in this standard Microsoft metadata index" instead of "does not exist".
  # The values are NOT repeated here: this repo is public, so the list lives only
  # in enigma and this module installs the file verbatim.
  #
  # The file is `ariadne.json`, not `config.json`: enigma's .gitignore excludes
  # `hermes/**/config.json` as a credentials class, so a file with that name
  # cannot be committed there. The installed path is still config.json — Nix
  # renames it.
  configPath = "/etc/ariadne/config.json";
in
{
  # The wrapper, not the bare binary: ARIADNE_CONFIG has to be set for every
  # caller (atlas in a shell, mastermind, a cron job) and nobody's HOME may be
  # consulted. `exec` keeps the argv the same as the binary's own.
  environment.systemPackages = [
    (pkgs.writeShellScriptBin "ariadne" ''
      export ARIADNE_CONFIG=${configPath}
      exec ${ariadnePkg}/bin/ariadne "$@"
    '')
    # The undo command for the switch: restores the profile config.yaml files and
    # the live skill text from the pre-switch snapshot, and moves the archived
    # d365fo-mcp skill back. A generation rollback does NOT do this -- those are
    # CLI-owned runtime files.
    #
    # ONLY a convenience copy: it lives in the new generation, so after a rollback
    # it is gone. `ariadne-undo.py snapshot` copies the script next to the snapshot
    # (outside any generation), and THAT copy is the one to use when the switch
    # failed:
    #   /run/current-system/sw/bin/python3 <snapshot>/ariadne-undo.py restore
    (pkgs.writeShellScriptBin "ariadne-undo" ''
      exec ${pkgs.python3}/bin/python3 ${./ariadne-undo.py} "''${1:-verify}" "''${@:2}"
    '')
  ];

  environment.etc."ariadne/config.json".source = "${enigma}/hermes/ariadne/ariadne.json";

  # The index parent exists for the operator to populate; the index itself is
  # built outside Nix (`ariadne catalog`), read-only at serve time.
  systemd.tmpfiles.rules = [
    "d /home/smolpanda/.local/share/ariadne 0750 smolpanda users - -"
    "d /home/smolpanda/.local/share/ariadne/index 0750 smolpanda users - -"
  ];
}
