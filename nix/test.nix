# NixOS VM test: boots the module, checks the UI, the proxy and the hub API.
self:
{
  name = "klipper-webui";
  nodes.machine = { pkgs, ... }: {
    imports = [ self.nixosModules.default ];
    services.klipper-webui.enable = true;
    environment.systemPackages = [ pkgs.curl ];
    virtualisation.memorySize = 1024;
  };
  testScript = ''
    machine.wait_for_unit("klipper.service")
    machine.wait_for_unit("moonraker.service")
    machine.wait_for_unit("klipper-webui.service")
    machine.wait_for_open_port(7136)
    machine.succeed("curl -sf http://127.0.0.1:7136/ | grep -q mainsail-theme.css")
    machine.succeed("curl -sf http://127.0.0.1:7136/hub | grep -q 'Printer setup'")
    machine.wait_until_succeeds("curl -sf http://127.0.0.1:7136/server/info | grep -q klippy_connected", timeout=120)
    machine.wait_until_succeeds("curl -sf http://127.0.0.1:7136/hub/api/status | grep -q '\"moonraker\": true'", timeout=120)
    machine.succeed("curl -sf http://127.0.0.1:7136/hub/api/serial | grep -q usb-1a86_USB_Serial")
    # camera: ffmpeg is on the hub's PATH; the VM has no camera, so the stream says so
    machine.succeed("curl -sf http://127.0.0.1:7136/hub/api/camera | grep -q '\"ffmpeg\": true'")
    machine.succeed("curl -sf http://127.0.0.1:7136/hub/api/camera | grep -q '\"cameras\": \\[\\]'")
    machine.succeed("test $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:7136/webcam/snapshot) = 503")
    machine.succeed("test -L /var/lib/klipper-webui/config/mainsail.cfg")
    machine.succeed("grep -q 'pid_kp = 20.619' /var/lib/klipper-webui/config/printer.cfg")
    # cross-site writes are refused
    machine.succeed("test $(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Origin: http://evil.example' http://127.0.0.1:7136/printer/restart) = 403")
  '';
}
