# klipper-webui

Klipper, Moonraker and Mainsail for one 3D printer, opened in any browser at `http://localhost:7136`.

This replaces the `Klipper-x86_64.AppImage` (the "klipper-desktop" Electron app, 200 MB) from the 2026-12-11 backup. It runs the same stack, minus Electron:

| | AppImage | klipper-webui |
|---|---|---|
| Klipper | `282db76` + one patch | `282db76` unmodified (script) / nixpkgs (Nix) |
| Moonraker | `v0.11.0-4-gb559b9a` | same (script) / nixpkgs (Nix) |
| Mainsail | v2.19.0, stock look | v2.19.0, restyled: black, sharp, monochrome (look after [haj](https://www.haj.trading/)) |
| Camera | none | plug in a USB camera and the live view appears (hub, Mainsail, timelapse) |
| Window | Electron | any browser, phone too with `--lan` |
| Runs when | the window is open | always (systemd), or in the foreground with `nix run` |
| Setup help | two dialogs | `/hub`: status, USB port picker, permissions, logs, backup |

The bundled Klipper had one local change. It skipped rebuilding the C helper inside the read-only AppImage, so it isn't needed here. Your `printer.cfg` (Ender 3 Pro, Creality 4.2.7, with saved PID values) is the default config. It is only copied when you don't already have one.

## Install

### Debian, Ubuntu, Fedora, Arch, openSUSE

```sh
git clone https://github.com/JuiceyDew/Klippa.git && cd Klippa
./install.sh            # this computer only
./install.sh --lan      # also from phones and laptops on your home network
```

The installer:
- installs the build packages (it asks for sudo for this step)
- clones Klipper and Moonraker at the pinned commits into `~/.local/share/klipper-webui`
- downloads Mainsail and verifies its checksum
- creates `~/printer_data`
- starts three systemd **user** services: `klipper`, `moonraker` and `klipper-webui`

These keep running after you log out. It also offers to add you to the `dialout` group (`uucp` on Arch) so Klipper can open the USB port, and to the `video` group for a USB camera. It installs `ffmpeg` for the camera view (`ffmpeg-free` on Fedora); if that fails, everything else still works.

| Command | What it does |
|---|---|
| `./install.sh --attach` | Only the web UI, for a Klipper you already run (for example from KIAUH) |
| `./install.sh --update` | Re-pin to the versions in the script |
| `./install.sh --uninstall` | Remove everything except `~/printer_data` |
| `./install.sh --help` | All options |

Logs: `journalctl --user -u klipper -u moonraker -u klipper-webui -f`

### Nix, any distro

```sh
nix run github:JuiceyDew/Klippa            # foreground, Ctrl-C stops it
nix run github:JuiceyDew/Klippa -- --open  # and open the browser
```

This works like the old app: it starts Klipper and Moonraker, serves the UI, and asks before quitting during a print. If Moonraker already runs on port 7125, it only starts the UI. Use `KLIPPER_WEBUI_DATA` to set the data folder (default `~/printer_data`).

### NixOS

```nix
{
  inputs.klipper-webui.url = "github:JuiceyDew/Klippa";
  outputs = { nixpkgs, klipper-webui, ... }: {
    nixosConfigurations.printer = nixpkgs.lib.nixosSystem {
      modules = [
        klipper-webui.nixosModules.default
        {
          services.klipper-webui = {
            enable = true;
            # listenAddress = "0.0.0.0"; openFirewall = true;   # reach it from the LAN
            # printerConfig = ./printer.cfg;                     # your own starting config
          };
        }
      ];
    };
  };
}
```

The module turns on nixpkgs' own `services.klipper` (with `mutableConfig`, so SAVE_CONFIG works) and `services.moonraker`. It adds the hub as `klipper-webui.service`, so no nginx is needed. Data lives in `/var/lib/klipper-webui`.

Options:
- `user`, `group`, `dataDir`
- `listenAddress`, `port`, `allowedNetworks`, `openFirewall`
- `printerConfig`
- `allowSystemControl`, which lets the restart buttons restart services through polkit

## What changed in the UI

**Mainsail** keeps all its features. The hub injects one stylesheet into Mainsail's `index.html` and leaves Mainsail's files untouched. The look follows [haj](https://www.haj.trading/) (without its ASCII sharks), with unslop's process rules:
- pure black surfaces, sharp corners, 1px white hairlines instead of shadows
- monochrome: the primary action is solid white with black text, outline buttons fill on hover
- colour only where it means something: peach for heat, mint for ok, rose for faults
- Manrope (ExtraLight headings, Light body) and Geist Mono for numbers and logs
- sentence case instead of uppercase tracked labels
- the sidebar's polygon texture removed, the logo in white
- visible focus rings

A **Setup** button in the top bar leads to the hub.

**The hub** (`/hub`) holds the things that used to need a terminal:
- **USB camera live view.** Plug in a camera and it shows up within a few seconds, in the hub and in Mainsail's webcam panel (it is registered with Moonraker, so timelapse plugins see it too). Pick the device, resolution and frame rate; rotate and mirror. ffmpeg only runs while someone is watching, and passes the camera's own MJPEG through when it can, so it costs almost no CPU. The stream is also at `/webcam/stream`, `/webcam/snapshot` and `/webcam/?action=stream` for other apps. Settings are kept in `printer_data/config/klippa-camera.json`.
- Live state in plain words ("Printer not connected", "Printing"), with nozzle and bed temperature, progress and Klipper's own error text
- A USB port picker. It lists `/dev/serial/by-id`, flags a configured port that isn't plugged in, and writes only the `[mcu] serial` line of `printer.cfg`. It keeps a timestamped backup and restarts Klipper.
- A permission check that shows the exact `usermod` command for the device's group
- Service status and restart buttons. They warn first when a print is running.
- `klippy.log` and `moonraker.log`, followed live
- A one-click `.tar.gz` backup of the config folder
- Sleep blocking (`systemd-inhibit`) while a print runs, which replaces Electron's power blocker

## Security

- By default the UI listens on 127.0.0.1 only. `--lan` and `listenAddress` allow private networks (10/8, 172.16/12, 192.168/16, link-local, ULA). Add more with `--allow` or `allowedNetworks`.
- Anyone who can reach the port controls the printer. This matches Mainsail's usual trusted-LAN setup.
- Cross-site writes are refused: requests whose `Origin` doesn't match the host get a 403.
- In local mode, unknown `Host` headers are refused, which blocks DNS rebinding.

## Layout

```
hub/klipper_webui_hub.py   web server: Mainsail, Moonraker proxy (HTTP + WebSocket), /hub API
hub/camera.py              USB camera discovery and the shared ffmpeg MJPEG stream
hub/static/                hub page, design tokens, Mainsail restyle, fonts
configs/                   printer.cfg (yours), moonraker.conf, mainsail.cfg
install.sh                 installer for non-Nix distros
flake.nix, nix/            packages, launcher, NixOS module, VM test
```

Tests: `python -m pytest hub/tests`. With Nix: `nix flake check`, which runs the tests, shellcheck, the builds, and a NixOS VM test.
