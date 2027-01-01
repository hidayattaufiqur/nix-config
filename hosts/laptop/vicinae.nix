{ lib, pkgs, upkgs, ... }:
let
  customKeys = "org/gnome/settings-daemon/plugins/media-keys/custom-keybindings";
in
{
  home.packages = [
    upkgs.vicinae
    pkgs.playerctl
  ];

  systemd.user.services.vicinae = {
    Unit = {
      Description = "Vicinae launcher";
      After = [ "graphical-session.target" ];
      PartOf = [ "graphical-session.target" ];
    };
    Service = {
      ExecStart = "${lib.getExe upkgs.vicinae} server --replace";
      Restart = "on-failure";
      KillMode = "process";
    };
    Install.WantedBy = [ "graphical-session.target" ];
  };

  # Vicinae saves changes made in its own settings to settings.json, so that file stays
  # writable and only imports this one.
  xdg.configFile."vicinae/nix.json".text = builtins.toJSON {
    telemetry.system_info = false;
    close_on_focus_loss = true;
    pop_to_root_on_close = true;
    # Ctrl+N and Ctrl+P move down and up.
    keybinding = "emacs";
    # The "@" ones are extensions in ~/.local/share/vicinae/extensions.
    providers = lib.recursiveUpdate
      (lib.mapAttrs (_: entrypoints: {
        entrypoints = lib.mapAttrs (_: alias: { inherit alias; }) entrypoints;
      }) {
        wm.switch-windows = "<";
        calculator.history = "=";
        system.run = ">";
        files.search = "file";
        applications."org.gnome.Settings" = "$";
        "@luleyleo/store.vicinae.wiktionary".define = "def";
        "@leonkohli/store.vicinae.process-manager".kill = "kill";
        "@dagimg-dot/store.vicinae.player-pilot".player-pilot = "pp";
        "@hidayat/notion-timesheet" = {
          start-task = "st";
          finish-task = "fin";
        };
      })
      {
        "@luleyleo/store.vicinae.wiktionary".preferences = {
          source = "empty";
          resultLanguages = "en";
        };
      };
  };
  home.activation.vicinaeSettings = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    settings="$HOME/.config/vicinae/settings.json"
    if [ ! -e "$settings" ]; then
      run mkdir -p "$(dirname "$settings")"
      run cp --no-preserve=mode ${
        pkgs.writeText "vicinae-settings.json" (builtins.toJSON { imports = [ "./nix.json" ]; })
      } "$settings"
    fi
  '';

  dconf.settings = {
    "org/gnome/shell".enabled-extensions = lib.mkAfter [ "vicinae@dagimg-dot" ];
    "${customKeys}/custom1".binding = lib.mkForce "<Alt>r";
    "org/gnome/settings-daemon/plugins/media-keys".custom-keybindings = [ "/${customKeys}/vicinae/" ];
    "${customKeys}/vicinae" = {
      name = "Vicinae";
      binding = "<Alt>space";
      command = "${lib.getExe upkgs.vicinae} toggle";
    };
  };
}
