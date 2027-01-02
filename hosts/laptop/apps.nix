{ pkgs, upkgs, ... }:
let
  # Warns instead of failing, so an upstream change brings the old layout back but never blocks an update.
  musicPill = upkgs.gnomeExtensions.dynamic-music-pill.overrideAttrs {
    postPatch = ''
      substituteInPlace src/uiWidgets.js \
        --replace-warn "y_expand: true, x_align: Clutter.ActorAlign.CENTER, y_align" "y_expand: true, x_align: isPopup ? Clutter.ActorAlign.CENTER : Clutter.ActorAlign.START, y_align" \
        --replace-warn "y_align: Clutter.ActorAlign.CENTER, x_align: Clutter.ActorAlign.CENTER, x_expand" "y_align: Clutter.ActorAlign.CENTER, x_align: isPopup ? Clutter.ActorAlign.CENTER : Clutter.ActorAlign.START, x_expand" \
        --replace-warn "overflows ? Clutter.ActorAlign.START" "overflows || !this._isPopup ? Clutter.ActorAlign.START"
      substituteInPlace src/uiMusicPill.js \
        --replace-warn "Math.min(confWidth, maxAvailableW)" "Math.min(Math.max(elementsW, 120), confWidth, maxAvailableW)" \
        --replace-warn "contentChanged && wasActive !== isActive" "contentChanged"
    '';
  };
in
{
  # The Bitwarden app lets the browser extension unlock with a fingerprint, through polkit.
  environment.systemPackages = [
    upkgs.bitwarden-desktop
    musicPill
    upkgs.gnomeExtensions.vicinae
    upkgs.stremio-linux-shell

    upkgs.claude-code
    upkgs.opencode
    upkgs.t3code
    upkgs.bun
    upkgs.gh
    upkgs.pnpm
    upkgs.uv
  ];

  # Notion's official Linux app only comes as a Flatpak:
  # flatpak --user install --from https://app.linux-packages.notion.com/notion.flatpakref
  services.flatpak.enable = true;
  systemd.user.services.flatpak-update = {
    description = "Update the user's Flatpak apps";
    serviceConfig.Type = "oneshot";
    script = "${pkgs.flatpak}/bin/flatpak update --user --noninteractive";
  };
  systemd.user.timers.flatpak-update = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "daily";
      Persistent = true;
      RandomizedDelaySec = "15m";
    };
  };
}
