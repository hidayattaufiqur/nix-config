{ pkgs, ... }:
{
  services.udev.extraRules = ''
    ACTION=="add", SUBSYSTEM=="video4linux", ATTR{index}=="0", ATTRS{idVendor}=="0408", ATTRS{idProduct}=="a094", RUN+="${pkgs.v4l-utils}/bin/v4l2-ctl -d $devnode -c brightness=8,contrast=28,gamma=130,saturation=72,sharpness=4"
  '';
}
