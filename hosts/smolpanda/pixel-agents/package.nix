# pixel-agents: the pixel-art office dashboard (github.com/pixel-agents-hq/pixel-agents)
#
# WHY this file exists: the office is a local Fastify server + browser SPA. The
# obvious install is `npx pixel-agents`, but that needs the network at boot,
# writes a fresh copy into ~/.npm/_npx every version, and leaves the process
# parented to whatever shell started it. A store path is reproducible, works
# offline, and gives systemd something stable to exec.
#
# Upstream ships a PREBUILT dist/ in the npm tarball (esbuild bundle + the
# webview SPA + sprite assets), so there is nothing to compile: dontNpmBuild.
# Only the four runtime deps (fastify, @fastify/{cors,static,websocket}) need
# resolving, which is what npmDepsHash pins.
#
# Bumping: change version + both hashes.
#   tarball:  nix store prefetch-file --json \
#               https://registry.npmjs.org/pixel-agents/-/pixel-agents-<v>.tgz
#   npmDeps:  extract the tarball, `npm install --package-lock-only` inside it,
#             then `nix run nixpkgs#prefetch-npm-deps -- package-lock.json`
#             and drop the new lock in as pixel-agents-package-lock.json.
{
  lib,
  buildNpmPackage,
  fetchurl,
  nodejs,
  makeWrapper,
  runCommandLocal,
}:

let
  version = "1.6.0";

  tarball = fetchurl {
    url = "https://registry.npmjs.org/pixel-agents/-/pixel-agents-${version}.tgz";
    hash = "sha256-o4EQFKHy2ZCuaMTwK+pQNRGxL0vOhbtirIxrl4bp5f8=";
  };

  # The published tarball has no package-lock.json (npm strips it), and
  # fetchNpmDeps requires one at $sourceRoot. Rebuild the tree with the lock we
  # generated from the published package.json — same dependency graph npm would
  # resolve, just pinned.
  src = runCommandLocal "pixel-agents-${version}-src" { } ''
    mkdir -p $out
    tar xzf ${tarball} -C $out --strip-components=1
    cp ${./pixel-agents-package-lock.json} $out/package-lock.json
  '';
in
buildNpmPackage {
  pname = "pixel-agents";
  inherit version src;

  npmDepsHash = "sha256-VyGYBrRjRvbXFhwz4HtJEzFn+BKmBFRl8eM2LxHdWrg=";

  # dist/ is prebuilt upstream; the tarball's scripts are all dev-side.
  dontNpmBuild = true;
  npmFlags = [
    "--omit=dev"
    "--ignore-scripts"
    "--no-audit"
    "--no-fund"
  ];

  # Runtime needs node_modules next to dist/ (the esbuild bundle externalised
  # fastify), so the deps ship in $out rather than being pruned away.
  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/pixel-agents $out/bin
    cp -r dist package.json icon.png LICENSE $out/lib/pixel-agents/
    cp -r node_modules $out/lib/pixel-agents/
    makeWrapper ${nodejs}/bin/node $out/bin/pixel-agents \
      --add-flags "$out/lib/pixel-agents/dist/cli.js"
    runHook postInstall
  '';

  meta = {
    description = "Pixel-art office where your coding agents show up as animated characters";
    homepage = "https://github.com/pixel-agents-hq/pixel-agents";
    license = lib.licenses.mit;
    mainProgram = "pixel-agents";
    platforms = lib.platforms.linux;
  };
}
