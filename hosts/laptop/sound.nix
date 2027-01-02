{ lib, ... }:
let
  speaker = "alsa_output.pci-0000_00_1f.3-platform-skl_hda_dsp_generic.HiFi__Speaker__sink";

  band = type: frequency: gain: q: {
    inherit type frequency gain q;
    mode = "RLC (BT)";
    slope = if type == "Hi-pass" then "x2" else "x1";
    solo = false;
    mute = false;
    width = 4.0;
  };
  bands = [
    (band "Hi-pass" 80.0 0.0 0.7)
    (band "Bell" 170.0 3.5 0.5)
    (band "Bell" 450.0 (-3.0) 0.5)
    (band "Bell" 2200.0 4.5 0.4)
    (band "Bell" 4300.0 (-3.0) 1.0)
    (band "Hi-shelf" 9000.0 2.5 0.5)
  ];
  channel = lib.listToAttrs (lib.imap0 (i: lib.nameValuePair "band${toString i}") bands);
in
{
  services.easyeffects = {
    enable = true;
    settings = {
      Window = {
        outputAutoloadingUsesFallback = true;
        outputAutoloadingFallbackPreset = "plain";
      };
      EffectsPipelines.processAllInputs = false;
    };
    extraPresets = {
      plain.output = {
        blocklist = [ ];
        plugins_order = [ ];
      };
      laptop-speakers.output = {
        blocklist = [ ];
        plugins_order = [
          "bass_enhancer#0"
          "equalizer#0"
          "limiter#0"
        ];
        "bass_enhancer#0" = {
          bypass = false;
          input-gain = -4.5;
          output-gain = 0.0;
          amount = 2.0;
          harmonics = 8.5;
          scope = 150.0;
          floor = 20.0;
          blend = 0.0;
          floor-active = false;
        };
        "equalizer#0" = {
          bypass = false;
          input-gain = 0.0;
          output-gain = 1.7;
          num-bands = lib.length bands;
          split-channels = false;
          mode = "IIR";
          balance = 0.0;
          left = channel;
          right = channel;
        };
        "limiter#0" = {
          bypass = false;
          input-gain = 0.0;
          output-gain = 0.0;
          threshold = -1.0;
          lookahead = 5.0;
          attack = 5.0;
          release = 5.0;
          gain-boost = false;
          stereo-link = 100.0;
        };
      };
    };
  };

  xdg.dataFile."easyeffects/autoload/output/${speaker}:Speaker.json".text = builtins.toJSON {
    device = speaker;
    device-description = "Laptop speakers";
    device-profile = "Speaker";
    preset-name = "laptop-speakers";
  };
}
