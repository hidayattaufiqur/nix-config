{ d365fo-mcp, ... }:
let
  d365foPkg = d365fo-mcp.packages.x86_64-linux.default;
  # Production index outside git/tmpfs: survives reboot, not in repo, read-only at serve time
  d365foIndex = "/home/smolpanda/.local/share/d365fo-mcp/index";
in
{
  # ── the d365fo MCP server, now off ───────────────────────────────────────
  # Declared with `enabled = false` rather than deleted. The config merge never
  # deletes a key, so removing this entry from the nix tree would leave whatever
  # the live config.yaml already carries — and a gateway would keep spawning a
  # d365fo-mcp child. `enabled: false` is the assertion that the running config
  # can actually be observed to make.
  environment.systemPackages = [ d365foPkg ];

  # Ensure index parent exists for the operator to populate; the index itself
  # is built externally via `d365fo-mcp catalog` (see docs/operations.md).
  systemd.tmpfiles.rules = [
    "d /home/smolpanda/.local/share/d365fo-mcp 0750 smolpanda users - -"
    "d ${d365foIndex} 0750 smolpanda users - -"
  ];

  services.hermes-agent.mcpServers.d365fo = {
    command = "${d365foPkg}/bin/d365fo-mcp";
    args = [ "mcp" "--index" d365foIndex ];
    enabled = false;
  };
}
