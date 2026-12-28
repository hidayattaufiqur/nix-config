# Once a day: new photos from the private Drive folder, a description for each,
# a rebuild of the personal site, and a Discord message about what changed.
# The live folder is only touched after the new build passed its check.
{ config, pkgs, ... }:
let
  role = config.services.server-role;
  site = "${role.homeDir}/Fun/Projects/hidayattaufiqur.dev-next/site";
  hermesHome = "HERMES_HOME=/var/lib/hermes/.hermes";
  systemPath = "/run/current-system/sw/bin";
  liveFolder = "/var/lib/nginx/hidayattaufiqur.dev";
in
{
  systemd.services.site-photos = {
    description = "Publish new photos on the personal site";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    onFailure = [ "site-photos-failed.service" ];
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = site;
      Environment = [ hermesHome "PATH=${pkgs.rsync}/bin:${systemPath}" ];
      # The folder sits in the state directory of nginx, and a system upgrade once gave it all to nginx.
      ExecStartPre = "+${pkgs.coreutils}/bin/chown -R ${role.user}:users ${liveFolder}";
      ExecStart = "${pkgs.nodejs_24}/bin/node photo-sync/publish.mjs";
      TimeoutStartSec = "15min";
      Nice = 10;
    };
  };

  systemd.services.site-photos-failed = {
    description = "Report that the photo check crashed";
    serviceConfig = {
      Type = "oneshot";
      User = role.user;
      Group = "users";
      WorkingDirectory = site;
      Environment = [ hermesHome "PATH=${systemPath}" ];
      ExecStart = "${pkgs.nodejs_24}/bin/node photo-sync/crashed.mjs";
    };
  };

  systemd.timers.site-photos = {
    description = "Check for new photos every morning";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 07:00:00";
      Persistent = true;
    };
  };
}
