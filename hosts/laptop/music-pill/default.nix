{
  fetchzip,
  gnomeExtensions,
  python3,
  writeText,
}:
let
  python = python3.withPackages (ps: [
    ps.fugashi
    ps.jaconv
    ps.pypinyin
    ps.unidic-lite
  ]);

  # extensions.gnome.org rewrites this file without a new release, so it stays out of the hash.
  metadata = writeText "metadata.json" (
    builtins.toJSON {
      uuid = "dynamic-music-pill@andbal";
      name = "Dynamic Music Pill";
      description = "Music player and synced lyrics in the bar";
      url = "https://github.com/Andbal23/dynamic-music-pill";
      gettext-domain = "dynamic-music-pill";
      settings-schema = "org.gnome.shell.extensions.dynamic-music-pill";
      shell-version = [
        "50"
        "51"
      ];
      version = 71;
    }
  );
in
# Pinned because of the patch: a new upstream version must not break the weekly update.
gnomeExtensions.dynamic-music-pill.overrideAttrs {
  version = "71";
  src = fetchzip {
    url = "https://extensions.gnome.org/extension-data/dynamic-music-pillandbal.v71.shell-extension.zip";
    stripRoot = false;
    postFetch = "rm $out/metadata.json";
    hash = "sha256-xRoH2465VJpgEQwZBx+lzbh6JhJyf6ox6O2yulgRlEU=";
  };
  patches = [ ./lyrics.patch ];
  postPatch = ''
    cp ${metadata} metadata.json
    substituteInPlace src/romanize.js --replace-fail @python@ ${python}/bin/python --replace-fail @script@ ${./romanize.py}
  '';
}
