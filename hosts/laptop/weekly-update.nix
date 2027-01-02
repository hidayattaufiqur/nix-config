{ pkgs, ... }:
{
  # Only the man pages are used, and a broken manual would block every update.
  documentation.doc.enable = false;

  systemd.timers.weekly-update = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "Sat 10:00";
      Persistent = true;
    };
  };

  systemd.services.weekly-update = {
    description = "Build the newest packages for the next restart";
    restartIfChanged = false;
    path = with pkgs; [ coreutils curl diffutils git gnugrep libnotify nix util-linux ];
    serviceConfig = {
      Type = "oneshot";
      PrivateTmp = true;
      RestartSec = "30min";
      RestartForceExitStatus = 75;
    };
    script = ''
      repo=/home/nixos/nix-config
      profile=/nix/var/nix/profiles/system
      work=$(mktemp -d)
      chown nixos "$work"

      as_user() { runuser -u nixos -- env HOME=/home/nixos XDG_RUNTIME_DIR=/run/user/1000 "$@"; }
      tell() { as_user notify-send -a "Weekly update" "$1" "$2" || echo "no desktop to notify: $1"; }
      online() { curl -sf -m 20 -o /dev/null https://cache.nixos.org/nix-cache-info; }
      finish() {
        code=$?
        rm -rf "$work"
        if [ "$code" -ne 0 ] && ! online; then
          echo "offline, trying again in 30 minutes"
          exit 75
        fi
        if [ "$code" -ne 0 ]; then
          tell "Weekly update failed" "Nothing changed. Details: journalctl -u weekly-update"
        fi
      }
      trap finish EXIT
      online

      if as_user git -C "$repo" status --porcelain | grep -v ' flake.lock$'; then
        tell "Weekly update skipped" "nix-config has unsaved changes. Commit them first."
        exit 0
      fi

      as_user nix flake update nixpkgs nixpkgs-unstable --flake "$repo" --output-lock-file "$work/flake.lock"
      as_user nix build "$repo#nixosConfigurations.swift.config.system.build.toplevel" \
        --reference-lock-file "$work/flake.lock" --no-write-lock-file --out-link "$work/system"

      new=$(readlink -f "$work/system")
      as_user cp "$work/flake.lock" "$repo/flake.lock"
      if [ "$new" = "$(readlink -f "$profile")" ]; then
        exit 0
      fi
      nix-env -p "$profile" --set "$new"
      "$new/bin/switch-to-configuration" boot
      tell "Updates are ready" "They start the next time you restart."
    '';
  };
}
