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
  # Three rungs, cheapest first: regex shapes, then the jev classifier, then an
  # agent only for what the classifier cannot decide.
  #
  # Lives in nix-config so it survives rebuilds and a fresh clone of the host;
  # the alternative -- hand-placed .git/hooks files -- is what got lost before.
  home.file.".config/git/hooks/commit-msg" = {
    source = ../git-hooks/commit-msg;
    executable = true;
  };
  # Per-repo policy. Lives here, beside the hook, and never inside the repo it
  # governs: a list inside enigma could widen its own exemptions. Repos listed
  # keep the credential tier blocking but downgrade personal-data findings to
  # warnings. Absent file ⇒ every repo behaves as before.
  home.file.".config/git/hooks/gate-repos.conf" = {
    source = ../git-hooks/gate-repos.conf;
  };
  # Notice-only companion: reports a --no-verify or JANUS_GATE=off commit to
  # Discord. Never fails a commit.
  home.file.".config/git/hooks/post-commit" = {
    source = ../git-hooks/post-commit;
    executable = true;
  };
  # The classifier. Reads no secrets of its own: the hook pulls the two jev keys
  # from the gateway's env file, which is 0640 and owned by this user.
  home.file.".config/git/hooks/jev-score.py" = {
    source = ../git-hooks/jev-score.py;
    executable = true;
  };
}
