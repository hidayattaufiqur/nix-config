{ lib, pkgs, ... }:
let
  # libfprint does not support this reader (ELAN 04f3:0c72) yet.
  acerPatch = pkgs.fetchFromGitHub {
    owner = "PitamahBhishma-0";
    repo = "elan-0c72-driver";
    rev = "1ba82c1b733d2da64b9b756478b6e955dabbe4f9";
    hash = "sha256-u2qI1AhuUL+ctU+f93qbTYlAa9uL6L3A3qjKq1fYqww=";
  };

  libfprint = pkgs.libfprint.overrideAttrs (old: {
    version = "1.94.10-elanpress";
    src = pkgs.fetchFromGitHub {
      owner = "filip-rs";
      repo = "libfprint";
      rev = "157f5d68a5a9abe610a0841165fcd814ba4c3b3d";
      hash = "sha256-OlLVykfngMuu1knNGyYEgpaIe+M5yog++xeijPmgnM4=";
    };
    patches = (old.patches or [ ]) ++ [
      "${acerPatch}/acer-elan-0c72.patch"
      # Cancelling a scan halfway through an image crashes this reader for a few seconds.
      ./elanpress-finish-frame.patch
    ];
    # Move the reader from the unsupported to the supported device list.
    postPatch = old.postPatch + ''
      sed -i '/\.pid = 0x0c72 }/d' libfprint/fprint-list-udev-hwdb.c
    '';
    postBuild = "ninja sync-udev-hwdb";
  });
in
{
  services.fprintd = {
    enable = true;
    package = pkgs.fprintd.override { inherit libfprint; };
    # Would also cover services that have no use for a finger, such as sshd and su.
    enablePam = false;
  };

  # The password is asked for after the finger fails or after 10 seconds.
  security.pam.services = lib.genAttrs [ "sudo" "polkit-1" ] (_: {
    fprintAuth = true;
    rules.auth.fprintd.settings.timeout = 10;
  });
}
