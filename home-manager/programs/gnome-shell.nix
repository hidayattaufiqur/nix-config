{ lib, pkgs, ... }:
let
  inherit (lib.hm) gvariant;
  inherit (lib.hm.gvariant) mkEmptyArray type;
  variantDict = lib.mapAttrsToList (name: value: gvariant.mkDictionaryEntry [ name (gvariant.mkVariant value) ]);
  blurPipelines = lib.mapAttrsToList (
    id: effects:
    gvariant.mkDictionaryEntry [
      id
      (variantDict {
        name = id;
        effects = lib.imap0 (
          i: effect:
          gvariant.mkVariant (variantDict {
            inherit (effect) type;
            id = "${id}_${toString i}";
            params = variantDict effect.params;
          })
        ) effects;
      })
    ]
  );
  blur = radius: {
    type = "dual_kawase_blur";
    params = {
      unscaled_radius = radius;
      brightness = 0.6;
    };
  };
  menuOpacity = 0.5;
  menuTint = {
    type = "color";
    params = {
      color = gvariant.mkTuple [ 0.118 0.118 0.129 menuOpacity ];
      blend_mode = 0;
    };
  };
  workspaceLabel = state: background: color: ''
    .space-bar-workspace-label.${state} {
      margin: 0 2px;
      background-color: ${background};
      color: ${color};
      border-color: rgba(0,0,0,0);
      font-weight: 700;
      border-radius: 4px;
      border-width: 0px;
      padding: 3px 5px;
    }
  '';
  # Gives every button in the bar the shape of the workspace labels. Space Bar loads this for the whole shell.
  # GNOME draws the highlight as a shadow inside a clear border, which makes it shorter than the labels.
  panelHighlight = state: opacity: ''
    #panel .panel-button${state},
    #panel .panel-button.clock-display${state} .clock {
      background-color: rgba(255,255,255,${opacity});
      box-shadow: none;
    }
    #panel .panel-button.clock-display${state} {
      background-color: transparent;
    }
  '';
  panelButtons =
    ''
      #panel .panel-button,
      #panel .panel-button.clock-display .clock {
        border-width: 0px;
        border-radius: 4px;
      }
      #panel .panel-button.screen-recording-indicator,
      #panel .panel-button.screen-sharing-indicator {
        border-radius: 7px;
      }
    ''
    + panelHighlight ":focus" "0.17"
    + panelHighlight ":hover" "0.17"
    + panelHighlight ":active" "0.28"
    + panelHighlight ":checked" "0.28"
    + panelHighlight ":checked:hover" "0.32";
  customKeys = "org/gnome/settings-daemon/plugins/media-keys/custom-keybindings";
  # GNOME opens Rofi's transient window behind the focused one, so activate it.
  # xdotool's own --sync only looks twice a second, which made Rofi feel slow.
  rofiInFront = pkgs.writeShellScript "rofi-in-front" ''
    ${pkgs.coreutils}/bin/timeout 5 ${pkgs.bash}/bin/sh -c '
      until ${pkgs.xdotool}/bin/xdotool search --onlyvisible --class "^Rofi$" windowactivate; do
        ${pkgs.coreutils}/bin/sleep 0.01
      done' 2>/dev/null &
    exec rofi -x11 -show "$1" -transient-window -no-lazy-grab -normal-window -steal-focus
  '';
  rofi = mode: "${rofiInFront} ${mode}";
in
{
  xdg.dataFile."gnome-shell/extensions/instant-unlock@hidayattaufiqur" = {
    source = ./instant-unlock;
    recursive = true;
  };

  dconf.settings = {
    "org/gnome/shell" = {
      disable-user-extensions = false;
      disabled-extensions = mkEmptyArray type.string;
      enabled-extensions = [
        "instant-unlock@hidayattaufiqur"
        "app-hider@lynith.dev"
        "appindicatorsupport@rgcjonas.gmail.com"
        "blur-my-shell@aunetx"
        "compiz-alike-magic-lamp-effect@hermes83.github.com"
        "dash-to-dock@micxgx.gmail.com"
        "gsconnect@andyholmes.github.io"
        "just-perfection-desktop@just-perfection"
        "rounded-window-corners@fxgn"
        "space-bar@luchrioh"
        "tiling-assistant@leleat-on-github"
      ];
      favorite-apps = [
        "thunderbird.desktop"
        "nemo.desktop"
        "brave-browser.desktop"
        "org.telegram.desktop.desktop"
        "discord.desktop"
        "spotify.desktop"
        "code.desktop"
      ];
    };
    "org/gnome/shell/app-switcher".current-workspace-only = true;
    "org/gnome/shell/keybindings".show-screenshot-ui = [ "<Shift><Super>s" ];

    "org/gnome/shell/extensions/appindicator" = {
      icon-size = 14;
      icon-saturation = 1.0;
    };

    "org/gnome/shell/extensions/blur-my-shell".pipelines = blurPipelines {
      pipeline_default = [ (blur 30) ];
      pipeline_migrated_dynamic_blur = [ (blur 60) ];
      pipeline_menus = [
        (blur 80)
        menuTint
      ];
    };
    "org/gnome/shell/extensions/blur-my-shell/popup".pipeline = "pipeline_menus";
    "org/gnome/shell/extensions/blur-my-shell/panel" = {
      override-background = true;
      override-background-dynamically = false;
      pipeline = "pipeline_default";
      static-blur = true;
      style-panel = 0;
    };
    "org/gnome/shell/extensions/blur-my-shell/dash-to-dock" = {
      blur = true;
      override-background = true;
      pipeline = "pipeline_default";
      static-blur = true;
      style-dash-to-dock = 0;
    };

    "org/gnome/shell/extensions/dash-to-dock" = {
      apply-custom-theme = false;
      background-color = "rgb(17,18,22)";
      background-opacity = 0.95;
      click-action = "focus-minimize-or-appspread";
      custom-background-color = true;
      custom-theme-shrink = true;
      dash-max-icon-size = 38;
      dock-position = "LEFT";
      extend-height = false;
      height-fraction = 0.9;
      isolate-locations = true;
      middle-click-action = "launch";
      running-indicator-style = "DOTS";
      scroll-action = "do-nothing";
      shift-click-action = "minimize";
      shift-middle-click-action = "launch";
      show-apps-at-top = true;
      show-icons-notifications-counter = false;
      show-mounts = false;
      show-show-apps-button = false;
      transparency-mode = "FIXED";
    };

    "org/gnome/shell/extensions/just-perfection" = {
      hot-corner = false;
      notification-banner-position = 2;
      panel-button-padding-size = 6;
      panel-icon-size = 14;
      panel-indicator-padding-size = 0;
      panel-size = 24;
      startup-status = 1;
      theme = false;
      top-panel-position = 1;
      window-demands-attention-focus = false;
    };

    "org/gnome/shell/extensions/space-bar/appearance" = {
      active-workspace-padding-h = 5;
      empty-workspace-padding-h = 5;
      inactive-workspace-padding-h = 5;
      workspace-margin = 2;
      workspaces-bar-padding = 0;
      custom-styles-enabled = true;
      custom-styles = panelButtons;
      application-styles =
        ".space-bar { -natural-hpadding: 0px; }\n"
        + workspaceLabel "active" "rgba(255,255,255,0.3)" "rgba(255,255,255,1)"
        + workspaceLabel "inactive" "rgba(0,0,0,0)" "rgba(255,255,255,1)"
        + workspaceLabel "inactive.empty" "rgba(0,0,0,0)" "rgba(255,255,255,0.5)";
    };
    "org/gnome/shell/extensions/space-bar/behavior" = {
      scroll-wheel = "workspaces-bar";
      show-empty-workspaces = false;
    };

    "org/gnome/shell/extensions/tiling-assistant" = {
      active-window-hint = 1;
      single-screen-gap = 4;
      window-gap = 4;
    };

    "org/gnome/mutter" = {
      dynamic-workspaces = true;
      edge-tiling = false;
      workspaces-only-on-primary = true;
    };
    "org/gnome/desktop/interface" = {
      clock-format = "12h";
      clock-show-date = false;
      show-battery-percentage = true;
    };
    "org/gnome/desktop/peripherals/touchpad" = {
      click-method = "areas";
      tap-to-click = true;
      two-finger-scrolling-enabled = true;
    };
    "org/gnome/desktop/wm/keybindings" = {
      close = [ "<Shift><Control>q" ];
      toggle-fullscreen = [ "F11" ];
      toggle-maximized = [ "<Super>Down" ];
    };

    "org/gnome/settings-daemon/plugins/media-keys".custom-keybindings =
      map (n: "/${customKeys}/custom${toString n}/") (lib.range 0 5);
    "${customKeys}/custom0" = {
      name = "Open Terminal";
      binding = "<Control><Alt>t";
      command = "alacritty";
    };
    "${customKeys}/custom1" = {
      name = "Rofi Drun";
      binding = "<Alt>space";
      command = rofi "drun";
    };
    "${customKeys}/custom2" = {
      name = "Files";
      binding = "<Super>e";
      command = "nemo";
    };
    "${customKeys}/custom3" = {
      name = "Rofi Emoji";
      binding = "<Alt>e";
      command = rofi "emoji";
    };
    "${customKeys}/custom4" = {
      name = "Rofi Calc";
      binding = "<Alt>c";
      command = rofi "calc";
    };
    "${customKeys}/custom5" = {
      name = "Rofi Window";
      binding = "<Alt>w";
      command = rofi "window";
    };
  };
}
