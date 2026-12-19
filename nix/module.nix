# NixOS module: Klipper + Moonraker (from nixpkgs' own modules) + Mainsail and the hub on one port.
self:
{ config, lib, pkgs, ... }:
let
  cfg = config.services.klipper-webui;
  webui = self.packages.${pkgs.stdenv.hostPlatform.system};
  data = cfg.dataDir;
  loopback = lib.elem cfg.listenAddress [ "127.0.0.1" "::1" "localhost" ];
  share = "${webui.hub}/share/klipper-webui";
  mainsailCfg = pkgs.runCommand "mainsail.cfg" { } ''
    sed 's|~/printer_data|${data}|g' ${share}/configs/mainsail.cfg > $out
  '';
in
{
  options.services.klipper-webui = {
    enable = lib.mkEnableOption "Klipper with Mainsail (restyled), the klipper-webui setup hub and USB camera view";

    user = lib.mkOption {
      type = lib.types.str;
      default = "klipper";
      description = "User that runs Klipper, Moonraker and the hub. Created if left at the default.";
    };
    group = lib.mkOption {
      type = lib.types.str;
      default = "klipper";
      description = "Group for the services above.";
    };
    dataDir = lib.mkOption {
      type = lib.types.path;
      default = "/var/lib/klipper-webui";
      description = "printer_data style directory: config, logs, gcodes, comms, database.";
    };
    printerConfig = lib.mkOption {
      type = lib.types.path;
      default = "${share}/configs/printer.cfg";
      defaultText = lib.literalExpression "Ender 3 Pro (Creality 4.2.7) config from the original app";
      description = ''
        Initial printer.cfg. Copied only when ${"$"}{dataDir}/config/printer.cfg does not exist;
        after that the file is yours (SAVE_CONFIG and the hub's port picker write to it).
      '';
    };
    listenAddress = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      example = "0.0.0.0";
      description = "Address of the web UI. Anything but loopback lets private-network clients in.";
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 7136;
      description = "Port of the web UI (Mainsail + API proxy + /hub).";
    };
    allowedNetworks = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "100.64.0.0/10" ];
      description = "Extra client networks (CIDR) allowed besides loopback, or private ranges in LAN mode.";
    };
    openFirewall = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Open the web UI port in the firewall. Needs a non-loopback listenAddress.";
    };
    allowSystemControl = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Let Moonraker restart the klipper and moonraker services (used by Mainsail and the hub's
        restart buttons). Enables polkit.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [{
      assertion = cfg.openFirewall -> !loopback;
      message = "services.klipper-webui.openFirewall needs listenAddress set to a non-loopback address.";
    }];

    users.users = lib.mkIf (cfg.user == "klipper") {
      klipper = {
        isSystemUser = true;
        group = cfg.group;
        home = data;
        extraGroups = [ "dialout" "video" ];
      };
    };
    users.groups = lib.mkIf (cfg.group == "klipper") { klipper = { }; };

    systemd.tmpfiles.rules = [
      # ${data} itself is created by the moonraker module (its stateDir)
      "d ${data}/config 0775 ${cfg.user} ${cfg.group} - -"
      "d ${data}/logs 0775 ${cfg.user} ${cfg.group} - -"
      "d ${data}/gcodes 0775 ${cfg.user} ${cfg.group} - -"
      "d ${data}/comms 0775 ${cfg.user} ${cfg.group} - -"
      "d ${data}/database 0775 ${cfg.user} ${cfg.group} - -"
      # Mainsail's macros follow the release; read-only like upstream intends.
      "L+ ${data}/config/mainsail.cfg - - - - ${mainsailCfg}"
    ];

    services.klipper = {
      enable = true;
      user = cfg.user;
      group = cfg.group;
      configDir = "${data}/config";
      mutableConfig = true;
      configFile = cfg.printerConfig;
      apiSocket = "${data}/comms/klippy.sock";
      inputTTY = "${data}/comms/klippy.serial";
      logFile = "${data}/logs/klippy.log";
    };
    systemd.services.klipper = {
      after = [ "systemd-tmpfiles-setup.service" ];
      serviceConfig.SupplementaryGroups = [ "dialout" ];
    };

    services.moonraker = {
      enable = true;
      user = cfg.user;
      group = cfg.group;
      stateDir = data;
      address = "127.0.0.1";
      port = 7125;
      klipperSocket = "${data}/comms/klippy.sock";
      allowSystemControl = cfg.allowSystemControl;
      settings = {
        authorization = {
          trusted_clients = [ "127.0.0.0/8" "::1/128" ];
          cors_domains = [ "http://127.0.0.1:*" "http://localhost:*" ];
        };
        file_manager.enable_object_processing = "False";
        octoprint_compat = { };
        history = { };
      };
    };
    security.polkit.enable = lib.mkIf cfg.allowSystemControl true;

    # Let the hub hold a sleep inhibitor while a print runs (replaces Electron's powerSaveBlocker).
    security.polkit.extraConfig = lib.mkIf config.security.polkit.enable ''
      polkit.addRule(function(action, subject) {
        if ((action.id == "org.freedesktop.login1.inhibit-block-sleep" ||
             action.id == "org.freedesktop.login1.inhibit-block-idle") &&
            subject.user == "${cfg.user}") {
          return polkit.Result.YES;
        }
      });
    '';

    systemd.services.klipper-webui = {
      description = "Mainsail web UI and setup hub (klipper-webui)";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" "moonraker.service" ];
      wants = [ "moonraker.service" ];
      path = [ pkgs.systemd ];
      serviceConfig = {
        User = cfg.user;
        Group = cfg.group;
        # dialout: serial port list; video: USB cameras (/dev/video*, streamed with ffmpeg)
        SupplementaryGroups = [ "dialout" "video" ];
        ExecStart = lib.escapeShellArgs ([
          (lib.getExe webui.hub)
          "--data" data
          "--listen" cfg.listenAddress
          "--port" (toString cfg.port)
          "--moonraker" "http://127.0.0.1:7125"
          "--service-manager" (if cfg.allowSystemControl then "system" else "none")
        ] ++ lib.optionals (cfg.allowedNetworks != [ ]) [ "--allow" (lib.concatStringsSep "," cfg.allowedNetworks) ]);
        Restart = "always";
        RestartSec = 5;
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ReadWritePaths = [ data ];
        PrivateTmp = true;
        ProtectKernelTunables = true;
        ProtectControlGroups = true;
        RestrictNamespaces = true;
        LockPersonality = true;
      };
    };

    networking.firewall.allowedTCPPorts = lib.mkIf cfg.openFirewall [ cfg.port ];
  };
}
