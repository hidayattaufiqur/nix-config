{ pkgs ? null, upkgs ? null, config ? null, pinnedPkgs ? null, ... }:
{
  nurPackages = [];

  # nodePackages = [
  #   # pkgs.nodePackages_latest.@astrojs/language-server
  #   upkgs.nodePackages."@astrojs/language-server"
  #   upkgs.nodePackages_latest.typescript-language-server
  # ];

  gnomePackages = with pkgs.gnomeExtensions; [
    tiling-assistant # the upkgs version is not supported yet (version 49)
  ];

  gnomeExtensions = with upkgs.gnomeExtensions; [
    # Gnome extensions
    app-hider
    compiz-alike-magic-lamp-effect
    just-perfection
    # resource-monitor # unsupported version in Nix repo
    dash-to-dock
    blur-my-shell
    appindicator
    rounded-window-corners-reborn
    focus # transparent inactive windows
    cronomix # a todo, pomodoro, stopwatch, and alarms app
    space-bar # i3-like workspace indicator
    dynamic-panel # a dynamic top panel for gnome
  ];

  # ------------------------------------------------------------------------------

  pinnedPkgs = with pinnedPkgs; [
    firefoxpwa
  ];

  unstablePackages = with upkgs; [
    # Basic apps
    brave
    spotify-player
    # zotero # built on an insecure Firefox ESR 140 for now
    vlc
    rofi
    microsoft-edge
    spotify
    telegram-desktop
    qbittorrent
    kdePackages.kdenlive

    # Dev apps 
    bruno
    go
    semgrep # a CLI tool for finding vulnerabalities in code
    neovim
    vimPlugins.nvim-treesitter
    imhex 
    vim
    zed-editor
    atac # a TUI API client
    # gobang # removed in nixpkgs 25.11 (unmaintained upstream), kept for history — use lazysql or rainfrog instead
    # a TUI database manager

    # Terminal apps
    yazi # a TUI file manager
    cpu-x # cpu-z like app for linux
    httpstat

    # Nix utilities
    dconf2nix # a tool to convert dconf settings to nix

    # Linux utilities
    logiops # a tool for my mx master mouse
    # ueberzugpp # a dependency to draw images on terminal for yazi 

    # LSP
    basedpyright
    
    # Gnome apps
    # andromeda-gtk-theme # removed in nixpkgs 25.11 (depended on removed gtk-engine-murrine/GTK2), kept for history
    gnome-tweaks
    gnome-session

    # Games
    moonlight-qt
  ];

  packages = with pkgs; [
    # Basic Apps
    # (callPackage ./hanabi/default.nix{}).hanabi
    gimp
    # spotify-tui # unmaintained as per nixpkgs version 24.05
    discord
    nemo-with-extensions
    nemo-fileroller
    # stremio # removed in nixpkgs 25.11 (pulls insecure qtwebengine-5.15, unmaintained upstream), kept for history
    # re-enable by adding "qtwebengine-5.15.19" to nixpkgs.config.permittedInsecurePackages if desired
    gparted
    obs-studio
    calibre
    blender
    thunderbird
    blanket
    libreoffice    
    mendeley
    zathura

    # Dev apps 
    sops
    gofumpt
    blackfire
    lazygit
    rustup
    redis
    perl
    vscode
    docker
    docker-compose
    jdk    
    nodejs_24
    jetbrains.datagrip
    google-cloud-sdk
    python3
    commitizen
    cz-cli
    mosh # a UDP-based SSH client

    libgcc
    gcc
    gpp
    gnumake
    cmake
    gdb
    autoconf
    automake
    libtool
    pkg-config
    glibc
    glibc.dev

    # Programming languages
    gccNGPackages_15.libstdcxx
    llvmPackages_18.libcxxClang

    ## Python packages
    python311Packages.pip
    python311Packages.virtualenv
    python311Packages.autopep8
    python311Packages.yapf
    python312Packages.lxml

    ## LSP servers
    pyright
    ccls 
    nil
    golangci-lint
    gopls
    lua-language-server
    rust-analyzer

    # Linux utilities 
    jq
    ngrep
    tcpdump
    bat
    fzf
    nmap
    busybox
    speedtest-cli
    gnumake42
    xdotool
    wtype
    wl-clipboard
    xclip
    rar 
    unrar
    zip
    unzip
    fastfetch
    tlp
    git
    wget
    htop
    usbutils
    oh-my-zsh
    zsh-powerlevel10k
    tree
    tldr
    cron
    noisetorch 
    ripgrep     
    syncthing
    btop
    # xwaylandvideobridge # removed in nixpkgs 25.11 (KDE Gear 5 EOL), kept for history — Plasma 6 screen sharing covers this
    # allow streaming from Wayland to X apps [https://blog.davidedmundson.co.uk/blog/xwaylandvideobridge/]

    # Nix utilities
    nix-tree
    nix-index
    dos2unix 

    # GTK themes 
    qgnomeplatform
    nordic
    themechanger
  ];
}
