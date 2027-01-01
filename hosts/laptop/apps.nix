{ pkgs, upkgs, ... }:
{
  # The Bitwarden app lets the browser extension unlock with a fingerprint, through polkit.
  environment.systemPackages = [
    pkgs.bitwarden-desktop
    pkgs.gnomeExtensions.vicinae
    pkgs.stremio-linux-shell

    upkgs.claude-code
    upkgs.opencode
    upkgs.t3code
    pkgs.bun
    pkgs.gh
    pkgs.pnpm
    pkgs.uv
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
