# Nightly Hermes state backup + encrypted offsite copy (storage-conscious).
# Runs hermes-backup.sh as the smolpanda user: consistent sqlite snapshots of
# live WAL DBs, a consistent pg_dump of the Hindsight Postgres, tar.gz of
# state/config/skills/memories/cron, 7-snapshot retention, then an encrypted
# (rclone crypt) copy to Google Drive keeping 3 nights. Archives 700/600
# (auth.json and the Hindsight dump contain credentials).
#
# The scripts are installed into /var/lib/hermes/.hermes/scripts/ by the
# services/apps/systemd/default.nix module; that copy is authoritative.
#
# sops entries the offsite copy needs (secrets-extra.yaml):
#   rclone-backup-config  the whole rclone.conf text: [gdrive-backup] (drive,
#                        scope drive.file) and [backup-crypt] (crypt on
#                        gdrive-backup:smolpanda-backup) with the crypt
#                        password/password2. Rendered read-only; the script
#                        copies it to a writable path because rclone rewrites
#                        its token there.
{ config, pkgs, ... }:
{
  # Rendered 0600 owned by smolpanda: the backup unit runs as that user and must
  # READ it; sops-nix's default (0400 root:root) would make the seed
  # unreadable to the service. The script seeds a writable copy from it; no unit
  # ever reads the token from this file directly.
  sops.secrets."rclone-backup-config" = {
    sopsFile = ../../../secrets/secrets-extra.yaml;
    owner = "smolpanda";
    group = "users";
    mode = "0600";
  };

  systemd.services.hermes-backup = {
    description = "Nightly Hermes state backup";
    after = [ "network-online.target" "docker.service" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      User = "smolpanda";
      Group = "users";
      Environment = [
        "PATH=${pkgs.coreutils}/bin:${pkgs.findutils}/bin:${pkgs.gnutar}/bin:${pkgs.gzip}/bin:${pkgs.sqlite}/bin:${pkgs.rclone}/bin:${pkgs.python3}/bin:/run/current-system/sw/bin"
        "OFFSITE_RCLONE_SEED=${config.sops.secrets."rclone-backup-config".path}"
      ];
      ExecStart = "/var/lib/hermes/.hermes/scripts/hermes-backup.sh";
      StandardOutput = "journal";
      StandardError = "journal";
      # The offsite copy must not be cut off mid-upload by the default 90 s
      # stop timeout; the service is a oneshot with no other stop semantics.
      TimeoutStopSec = "10min";
    };
  };

  systemd.timers.hermes-backup = {
    description = "Run Hermes state backup nightly at 03:17";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 03:17:00";
      Persistent = true;
      Unit = "hermes-backup.service";
    };
  };
}
