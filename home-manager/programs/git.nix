{ ... }: {
   programs.git = { 
     enable = true; 
     settings = {
       user = {
       name = "Hidayat Taufiqur";
       email = "hidayattaufiqur@gmail.com";
     };
     # Global commit gate. Points at hooks/ beside this file, installed to
     # ~/.config/git/hooks by home-manager. Every repo without its own
     # core.hooksPath therefore runs the gate; repos that set their own
     # override it by design.
     core.hooksPath = "~/.config/git/hooks";
   };
  };

  # Janus reads the staged diff before it becomes public history. Two tiers:
  # deterministic regex for known leak shapes, then the janus profile for
  # personal information regex cannot see (names in attributes, addresses in
  # comments, family circumstances in prose).
  #
  # Lives in nix-config so it survives rebuilds and a fresh clone of the host;
  # the alternative -- hand-placed .git/hooks files -- is what got lost before.
  home.file.".config/git/hooks/commit-msg" = {
    source = ../git-hooks/commit-msg;
    executable = true;
  };
}
