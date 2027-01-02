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
      panel-pill-height = 22;
      panel-art-size = 18;

      use-custom-colors = true;
      custom-bg-color = "0,0,0";
      popup-follow-custom-bg = true;
      popup-follow-transparency = true;
      enable-blur-pill = false;
      enable-blur-popup = false;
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
