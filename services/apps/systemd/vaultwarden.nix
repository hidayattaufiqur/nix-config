# Password manager for the owner's own devices, used through the Bitwarden apps.
# Reachable over HTTPS inside the tailnet only: it listens on 127.0.0.1 and `tailscale serve` is
# the one way in. No admin page (no ADMIN_TOKEN).
{ config, pkgs, ... }:
let
  # Open only until the one account exists.
  signupsAllowed = false;
  port = 8222;
  httpsPort = 8445;
in
{
  services.vaultwarden = {
    enable = true;
    config = {
      ROCKET_ADDRESS = "127.0.0.1";
      ROCKET_PORT = port;
      SIGNUPS_ALLOWED = signupsAllowed;
      INVITATIONS_ALLOWED = false;
      SHOW_PASSWORD_HINT = false;
    };
  };
  systemd.services.vaultwarden.serviceConfig.MemoryMax = "256M";

  systemd.services.vaultwarden-tailnet = {
    description = "HTTPS inside the tailnet for Vaultwarden";
    wantedBy = [ "multi-user.target" ];
    after = [ "tailscaled.service" "vaultwarden.service" ];
    wants = [ "tailscaled.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      Restart = "on-failure";
      RestartSec = "10s";
      ExecStartPre = "${pkgs.coreutils}/bin/timeout 60 ${config.services.tailscale.package}/bin/tailscale wait";
      ExecStart = "${pkgs.tailscale}/bin/tailscale serve --bg --https=${toString httpsPort} http://127.0.0.1:${toString port}";
      ExecStop = "${pkgs.tailscale}/bin/tailscale serve --https=${toString httpsPort} off";
    };
  };

  # hermes-backup (03:17) picks this copy up; it reports a missing or old one.
  systemd.tmpfiles.settings."10-vaultwarden-copy"."/var/backup/vaultwarden".d = {
    user = "vaultwarden";
    group = "users";
    mode = "0750";
  };
  systemd.services.vaultwarden-copy = {
    description = "Consistent copy of the vault for the nightly backup";
    path = [ pkgs.sqlite pkgs.gnutar ];
    serviceConfig = {
      Type = "oneshot";
      User = "vaultwarden";
      Group = "users";
      UMask = "0027";
      ExecStart = "${pkgs.bash}/bin/bash ${./vaultwarden-copy.sh} /var/lib/vaultwarden /var/backup/vaultwarden";
    };
  };
  systemd.timers.vaultwarden-copy = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 02:50:00";
      Persistent = true;
    };
  };
}
