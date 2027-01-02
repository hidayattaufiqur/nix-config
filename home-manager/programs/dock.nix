{ lib, pkgs, ... }:
let
  defaults = [
    "nemo.desktop"
    "brave-browser.desktop"
    "org.telegram.desktop.desktop"
    "discord.desktop"
    "spotify.desktop"
    "code.desktop"
    "Alacritty.desktop"
    "com.notion.app.desktop.notion.desktop"
    "com.stremio.Stremio.desktop"
    "t3code.desktop"
    "org.gnome.Snapshot.desktop"
    "org.gnome.Settings.desktop"
  ];

  # Managing favorite-apps through dconf.settings would undo every pin made by hand.
  # This pins each default once per device, when its app is installed, and then leaves the dock alone.
  pinDefaults = pkgs.writeShellApplication {
    name = "pin-dock-defaults";
    runtimeInputs = [ pkgs.coreutils pkgs.dbus pkgs.dconf pkgs.gnugrep ];
    text = ''
      key=/org/gnome/shell/favorite-apps
      pinned_before="''${XDG_STATE_HOME:-$HOME/.local/state}/dock-defaults"
      app_dirs=(
        /run/current-system/sw/share/applications
        "/etc/profiles/per-user/$USER/share/applications"
        "$HOME/.nix-profile/share/applications"
        "$HOME/.local/share/applications"
        "$HOME/.local/share/flatpak/exports/share/applications"
        /var/lib/flatpak/exports/share/applications
      )

      installed() {
        local dir
        for dir in "''${app_dirs[@]}"; do
          [[ -e "$dir/$1" ]] && return
        done
        return 1
      }

      with_bus() {
        if [[ -v DBUS_SESSION_BUS_ADDRESS ]]; then
          "$@"
        else
          dbus-run-session --dbus-daemon=${pkgs.dbus}/bin/dbus-daemon "$@"
        fi
      }

      mkdir -p "$(dirname "$pinned_before")"
      touch "$pinned_before"
      dock="$(dconf read "$key")"
      if [[ -z "$dock" ]]; then
        : > "$pinned_before"
      fi
      dock="''${dock#@as }"
      dock="''${dock:-[]}"

      added=()
      changed=false
      for app in "$@"; do
        if grep -qxF -- "$app" "$pinned_before" || ! installed "$app"; then
          continue
        fi
        added+=("$app")
        if [[ "$dock" == *"'$app'"* ]]; then
          continue
        fi
        dock="''${dock%]}"
        [[ "$dock" == "[" ]] || dock+=", "
        dock+="'$app']"
        changed=true
      done

      if "$changed"; then
        with_bus dconf write "$key" "$dock"
      fi
      if (( ''${#added[@]} )); then
        printf '%s\n' "''${added[@]}" >> "$pinned_before"
      fi
    '';
  };
in
{
  home.activation.pinDockDefaults = lib.hm.dag.entryAfter [ "dconfSettings" ] ''
    run ${lib.getExe pinDefaults} ${lib.escapeShellArgs defaults}
  '';
}
