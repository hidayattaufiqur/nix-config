{
  sops = {
    age.keyFile = "/home/nixos/.config/sops/age/keys.txt";
    age.sshKeyPaths = [ ];
    gnupg.sshKeyPaths = [ ];
    secrets.notion-timesheet-token = {
      sopsFile = ../../secrets/swift.yaml;
      owner = "nixos";
    };
  };
}
