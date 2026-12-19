# Packages: mainsail (pinned release), hub (web server, theme, USB camera view), launcher (`nix run`).
{ pkgs, ... }:
let
  inherit (pkgs) lib;
  version = "1.1.0";

  mainsail = pkgs.stdenvNoCC.mkDerivation rec {
    pname = "mainsail";
    version = "2.19.0";
    src = pkgs.fetchurl {
      url = "https://github.com/mainsail-crew/mainsail/releases/download/v${version}/mainsail.zip";
      sha256 = "c4d9d96f89851c6ae0709c2f20725447f3fe8c57cf193869b0083441bd93378a";
    };
    nativeBuildInputs = [ pkgs.unzip ];
    dontUnpack = true;
    installPhase = ''
      runHook preInstall
      mkdir -p $out/share/mainsail
      unzip -q $src -d $out/share/mainsail
      runHook postInstall
    '';
    meta = {
      description = "Mainsail web interface for Klipper (release build)";
      homepage = "https://github.com/mainsail-crew/mainsail";
      license = lib.licenses.gpl3Plus;
      platforms = lib.platforms.all;
    };
  };

  python = pkgs.python3.withPackages (p: [ p.tornado ]);

  hub = pkgs.stdenvNoCC.mkDerivation {
    pname = "klipper-webui-hub";
    inherit version;
    src = lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions [ ../hub ../configs ];
    };
    nativeBuildInputs = [ pkgs.makeWrapper ];
    installPhase = ''
      runHook preInstall
      share=$out/share/klipper-webui
      mkdir -p $share $out/bin
      cp -r hub/klipper_webui_hub.py hub/camera.py hub/static configs $share/
      makeWrapper ${python}/bin/python $out/bin/klipper-webui-hub \
        --add-flags "$share/klipper_webui_hub.py --mainsail-dir ${mainsail}/share/mainsail" \
        --suffix PATH : ${lib.makeBinPath [ pkgs.systemd pkgs.ffmpeg-headless ]}
      runHook postInstall
    '';
    passthru = { inherit mainsail; };
    meta = {
      description = "Mainsail + Moonraker proxy with a setup hub, USB camera view and restyle";
      license = lib.licenses.gpl3Only;
      mainProgram = "klipper-webui-hub";
      platforms = lib.platforms.linux;
    };
  };

  # `nix run`: runs Klipper, Moonraker and the web UI in the foreground, like the old Electron app.
  launcher = pkgs.writeShellApplication {
    name = "klipper-webui";
    runtimeInputs = [ pkgs.klipper pkgs.moonraker hub pkgs.coreutils pkgs.gnused pkgs.gnugrep pkgs.curl ];
    # stop/on_int are only reached through traps
    excludeShellChecks = [ "SC2317" ];
    text = ''
      DATA="''${KLIPPER_WEBUI_DATA:-$HOME/printer_data}"
      PORT="''${KLIPPER_WEBUI_PORT:-7136}"
      SHARE="${hub}/share/klipper-webui"
      MARKER="# managed-by: klipper-webui"
      OPEN=0
      HUB_ARGS=()
      for a in "$@"; do
        case "$a" in
          --open) OPEN=1 ;;
          -h|--help)
            echo "Usage: klipper-webui [--open] [hub options, e.g. --listen 0.0.0.0]"
            echo "Env: KLIPPER_WEBUI_DATA (default ~/printer_data), KLIPPER_WEBUI_PORT (default 7136)"
            exit 0 ;;
          *) HUB_ARGS+=("$a") ;;
        esac
      done

      # Same rules as the original app: create what is missing, never overwrite your configs.
      mkdir -p "$DATA"/{config,logs,gcodes,comms,database}
      for f in printer.cfg mainsail.cfg; do
        if [ ! -e "$DATA/config/$f" ]; then
          sed "s|~/printer_data|$DATA|g" "$SHARE/configs/$f" > "$DATA/config/$f"
          chmod 644 "$DATA/config/$f"
        fi
      done
      mconf="$DATA/config/moonraker.conf"
      if [ -f "$mconf" ] && [ "$(head -n1 "$mconf")" != "$MARKER" ]; then
        cp -p "$mconf" "$mconf.bak"
        echo "klipper-webui: your moonraker.conf was saved as moonraker.conf.bak"
      fi
      sed "s|~/printer_data|$DATA|g" "$SHARE/configs/moonraker.conf" > "$mconf"
      chmod 644 "$mconf"

      for d in /dev/ttyUSB* /dev/ttyACM*; do
        if [ -e "$d" ] && [ ! -w "$d" ]; then
          echo "klipper-webui: no permission to open $d (the printer's USB port)." >&2
          echo "  Run once, then log out and back in: sudo usermod -aG $(stat -c %G "$d") $USER" >&2
          break
        fi
      done

      pids=()
      print_busy() {
        local st
        st="$(curl -sf --max-time 2 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" || true)"
        grep -Eq '"state": ?"(printing|paused)"' <<<"$st"
      }
      stop() {
        trap - INT TERM
        if [ "''${#pids[@]}" -gt 0 ]; then kill "''${pids[@]}" 2>/dev/null || true; fi
        wait || true
      }
      on_int() {
        if [ "$ATTACH" = 0 ] && print_busy && [ -t 0 ]; then
          printf '\nA print is in progress. Quitting stops Klipper, which stops the print. Quit anyway? [y/N] '
          read -r ans || ans=n
          case "$ans" in [Yy]*) ;; *) echo "Still running."; return ;; esac
        fi
        stop; exit 0
      }
      trap on_int INT
      trap 'stop; exit 0' TERM

      ATTACH=0
      if (exec 3<>/dev/tcp/127.0.0.1/7125) 2>/dev/null; then
        ATTACH=1
        echo "klipper-webui: Moonraker already runs on port 7125 (systemd services?); only starting the web UI."
      else
        klippy "$DATA/config/printer.cfg" -I "$DATA/comms/klippy.serial" \
          -l "$DATA/logs/klippy.log" -a "$DATA/comms/klippy.sock" >"$DATA/logs/app-klippy.out" 2>&1 &
        pids+=("$!")
        moonraker -d "$DATA" >"$DATA/logs/app-moonraker.out" 2>&1 &
        pids+=("$!")
      fi
      klipper-webui-hub --data "$DATA" --port "$PORT" --service-manager none "''${HUB_ARGS[@]}" &
      pids+=("$!")

      echo "klipper-webui: http://localhost:$PORT/  (setup: /hub, logs in $DATA/logs, Ctrl-C to stop)"
      if [ "$OPEN" = 1 ] && command -v xdg-open >/dev/null; then
        for _ in $(seq 50); do curl -sf -o /dev/null "http://127.0.0.1:$PORT/hub" && break; sleep 0.2; done
        xdg-open "http://localhost:$PORT/" >/dev/null 2>&1 || true
      fi
      while true; do
        wait -n || true
        for p in "''${pids[@]}"; do
          if ! kill -0 "$p" 2>/dev/null; then
            echo "klipper-webui: a process stopped; see $DATA/logs/app-*.out" >&2
            stop; exit 1
          fi
        done
      done
    '';
  };
in
{
  inherit mainsail hub launcher;
  default = launcher;
}
