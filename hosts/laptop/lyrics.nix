{ lib, ... }:
{
  dconf.settings = {
    "org/gnome/shell".enabled-extensions = lib.mkAfter [ "dynamic-music-pill@andbal" ];
    "org/gnome/shell/extensions/dynamic-music-pill" = {
      enable-lyrics = true;
      has-seen-first-hint = true;

      target-container = 1;
      position-mode = 3;
      pill-dynamic-width = true;
      panel-pill-width = 600;
      panel-pill-height = 24;
      vertical-offset = 0;
      panel-art-size = 18;

      # Looks like the bar's own buttons: a highlight on hover, with the same corners.
      border-radius = 4;
      enable-shadow = false;
      enable-blur-pill = false;
      popup-follow-radius = false;

      use-custom-colors = true;
      custom-bg-color = "0,0,0";

      # Copies the blur of the menus. The extension turns it off when enable-transparency is on.
      enable-blur-popup = true;
      blur-blend-color = false;
      enable-transparency = false;
      show-pill-border = false;

      action-left-click = "toggle_menu";
      action-middle-click = "play_pause";
      action-right-click = "open_app";
      action-double-click = "none";
      popup-use-custom-width = true;
      popup-custom-width = 420;
    };
  };
}
