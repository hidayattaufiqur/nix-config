{ pkgs, upkgs, ... }:
let
  palette = "darkblue"; # darkblue, royalblue or black
  icons = "whitesur"; # whitesur or papirus
  buttonLayout = "close,minimize,maximize:";

  palettes = {
    darkblue = {
      window = "#1a1d23";
      view = "#23262e";
      bar = "#15171c";
      raised = "#2a2e38";
      text = "#d8dee9";
      accent = "#007db8";
      accentText = "#4db8e8";
    };
    royalblue = {
      window = "#0f1a3a";
      view = "#14224a";
      bar = "#0b1430";
      raised = "#1b2c5e";
      text = "#e3e9f8";
      accent = "#4169e1";
      accentText = "#8ca6f5";
    };
    black = {
      window = "#000000";
      view = "#0c0c0e";
      bar = "#000000";
      raised = "#1a1a1d";
      text = "#e6e6e6";
      accent = "#007db8";
      accentText = "#4db8e8";
    };
  };
  c = palettes.${palette};

  colors = {
    window_bg_color = c.window;
    window_fg_color = c.text;
    view_bg_color = c.view;
    view_fg_color = c.text;
    headerbar_bg_color = c.bar;
    headerbar_fg_color = c.text;
    headerbar_backdrop_color = c.window;
    sidebar_bg_color = c.bar;
    sidebar_fg_color = c.text;
    sidebar_backdrop_color = c.window;
    secondary_sidebar_bg_color = c.window;
    secondary_sidebar_fg_color = c.text;
    card_bg_color = c.view;
    card_fg_color = c.text;
    dialog_bg_color = c.raised;
    dialog_fg_color = c.text;
    popover_bg_color = c.raised;
    popover_fg_color = c.text;
    accent_bg_color = c.accent;
    accent_fg_color = "#ffffff";
    accent_color = c.accentText;
  };
  lines = f: pkgs.lib.concatStringsSep "\n" (pkgs.lib.mapAttrsToList f colors);
  gtk3Colors = lines (name: value: "@define-color ${name} ${value};");
  gtk4Colors = ":root {\n${
    lines (name: value: "  --${builtins.replaceStrings [ "_" ] [ "-" ] name}: ${value};")
  }\n}";

  gtk3ThinBars = ''
    headerbar { min-height: 30px; padding-top: 0; padding-bottom: 0; }
    headerbar button, headerbar entry { min-height: 18px; padding-top: 3px; padding-bottom: 3px; margin-top: 2px; margin-bottom: 2px; }
  '';
  gtk4ThinBars = ''
    headerbar { min-height: 30px; }
    headerbar > windowhandle > box { padding: 1px 6px; }
    headerbar button { min-height: 18px; padding-top: 3px; padding-bottom: 3px; margin-top: 2px; margin-bottom: 2px; }
    headerbar windowcontrols > button { min-height: 18px; padding: 0 2px; margin: 0; }
    headerbar windowcontrols > button > image { min-width: 12px; min-height: 12px; padding: 3px; }
    headerbar entry { min-height: 24px; margin-top: 2px; margin-bottom: 2px; }
    headerbar stack, headerbar stack > *, headerbar splitbutton, headerbar splitbutton > * { min-height: 0; }
    headerbar splitbutton > separator { margin-top: 4px; margin-bottom: 4px; }
    headerbar stack entry, headerbar stack .linked > *, headerbar stack .search, headerbar stack text { min-height: 22px; margin-top: 0; margin-bottom: 0; padding-top: 0; padding-bottom: 0; }
    headerbar .nautilus-pathbar { min-height: 24px; }
    headerbar .nautilus-pathbar > *, headerbar .nautilus-pathbar button { min-height: 18px; margin-top: 0; margin-bottom: 0; }
    toolbarview > .top-bar .collapse-spacing { padding-top: 0; padding-bottom: 0; }
    /* Only Chromium browsers build a headerbar with this class. */
    headerbar.header-bar { padding: 4px 8px 0; }
    headerbar.header-bar button.titlebutton { background: none; box-shadow: none; }
  '';

  # On Wayland, Alacritty draws its own title bar and ignores the GTK theme.
  alacrittyWithThemedBar = pkgs.symlinkJoin {
    name = "alacritty-themed-bar-${pkgs.alacritty.version}";
    inherit (pkgs.alacritty) version meta;
    paths = [ pkgs.alacritty ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = "wrapProgram $out/bin/alacritty --unset WAYLAND_DISPLAY";
  };

  whitesurWithPlainStatusIcons =
    pkgs.runCommand "whitesur-plain-status-icons" { nativeBuildInputs = [ pkgs.gtk3 ]; }
      ''
        mkdir -p $out/share
        cp -r --no-preserve=mode ${pkgs.whitesur-icon-theme}/share/icons $out/share/icons
        rm -rf $out/share/icons/hicolor
        find $out/share/icons -path '*/status/*' -name '*symbolic*.svg' -delete
        find $out/share/icons -name icon-theme.cache -delete
        for theme in $out/share/icons/WhiteSur*; do
          sed -i 's/^Inherits=.*/Inherits=Adwaita,hicolor/' $theme/index.theme
          gtk-update-icon-cache --force $theme
        done
      '';

  iconThemes = {
    whitesur = {
      name = "WhiteSur-dark";
      package = whitesurWithPlainStatusIcons;
    };
    papirus.name = "ePapirus-Dark";
  };
in
{
  home.packages = [ pkgs.inter ];

  gtk = {
    enable = true;
    colorScheme = "dark";
    font = {
      name = "Inter";
      size = 11;
    };
    theme = {
      name = "adw-gtk3-dark";
      package = pkgs.adw-gtk3;
    };
    iconTheme = iconThemes.${icons};
    cursorTheme = {
      name = "WhiteSur-cursors";
      package = pkgs.whitesur-cursors;
      size = 24;
    };
    gtk3.extraCss = gtk3Colors + "\n" + gtk3ThinBars;
    gtk4 = {
      theme = null;
      extraConfig.gtk-decoration-layout = buttonLayout;
      extraCss = gtk4Colors + "\n" + gtk4ThinBars;
    };
  };

  programs.alacritty = {
    package = pkgs.lib.mkForce alacrittyWithThemedBar;
    settings.env.WAYLAND_DISPLAY = "wayland-0";
  };

  # Nemo is also called "Files", so the launcher showed two identical entries.
  xdg.desktopEntries."org.gnome.Nautilus" = {
    name = "Files";
    exec = "nautilus --new-window %U";
    icon = "org.gnome.Nautilus";
    noDisplay = true;
  };

  xdg.dataFile."dbus-1/services/org.freedesktop.FileManager1.service".text = ''
    [D-BUS Service]
    Name=org.freedesktop.FileManager1
    Exec=${upkgs.nemo-with-extensions}/bin/nemo --no-default-window
  '';

  dconf.settings = {
    "org/gnome/desktop/interface".document-font-name = "Inter 11";
    "org/gnome/desktop/wm/preferences".button-layout = buttonLayout;
  };
}
