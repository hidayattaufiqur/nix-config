{ pkgs, upkgs, pinnedPkgs, ... }:
let 
  wallpaper = pkgs.fetchurl {
    url = "https://r4.wallpaperflare.com/wallpaper/626/913/146/cyberpunk-skyscraper-upside-down-animated-movies-wallpaper-6f13244f1d114a1e998a42c94e3c5194.jpg";
    hash = "sha256-stVaIuMHP/LJ4dEM5URi7BzjLrzQbaGtnFs01dh71tc=";
  };
in
{
  home.username = "nixos-box"; 
  home.homeDirectory = "/home/nixos-box";

  imports = [
    (import ../../home-manager/programs/nvim)
    # (import ../../home-manager/programs/yazi) # FIXME: somehow home-manager doesn't recognize yazi options
    (import ../../home-manager/programs/lazygit)
    (import ../../home-manager/programs/alacritty)
    (import ../../home-manager/programs/rofi)
    (import ../../home-manager/programs/git.nix)
    (import ../../home-manager/programs/zsh.nix)
    (import ../../home-manager/programs/tmux.nix { upkgs = upkgs; })
    (import ../../home-manager/programs/dconf-box.nix)
    (import ../../home-manager/programs/look.nix)
    (import ../../home-manager/programs/gnome-shell.nix)
    (import ../../home-manager/programs/dock.nix)
    (import ../../home-manager/programs/firefox.nix { pinnedPkgs = pinnedPkgs; })
  ];

  programs = {
    fzf = {
      enable = true; 
      enableZshIntegration = true; 
    };

    direnv = {
      enable = true;
      enableZshIntegration = true;
      nix-direnv.enable = true;
    };
  };

  dconf = {
    settings = { 
      "org/gnome/desktop/background" = {
        picture-uri = "file://${wallpaper}";
      };
    };
  };

  home.sessionVariables = {
    PATH = "$HOME/.config/rofi/scripts:$PATH";
  };
  
  home.packages = with pkgs; [
    # # adds the "hello" command to your environment. it prints a friendly
    # # "hello, world!" when run.
    pkgs.hello

    # # it is sometimes useful to fine-tune packages, for example, by applying
    # # overrides. you can do that directly here, just don"t forget the
    # # parentheses. maybe you want to install nerd fonts with a limited number of
    # # fonts?
    # (pkgs.nerdfonts.override { fonts = [ "fantasquesansmono" ]; })

    # # you can also create simple shell scripts directly inside your
    # # configuration. for example, this adds a command "my-hello" to your
    # # environment:
    # (pkgs.writeshellscriptbin "my-hello" ""
    #   echo "hello, ${config.home.username}!"
    # "")
    # spotify-tui
  ];

  home.stateVersion = "23.11";

  # Let home Manager install and manage itself.
  programs.home-manager.enable = true;
}
