#!/usr/bin/env bash
# klipper-webui installer for regular Linux distros (Debian/Ubuntu, Fedora, Arch, openSUSE).
#
# Installs Klipper + Moonraker + Mainsail (restyled) + the setup hub with USB camera view
# for the current user, as systemd *user* services. Nothing runs as root;
# sudo is only used to install distro packages and to add you to the serial group.
#
#   ./install.sh                 install or repair
#   ./install.sh --lan           also reachable from other devices on your network
#   ./install.sh --attach        only the web UI, for an existing Klipper/Moonraker install
#   ./install.sh --update        re-pin Klipper/Moonraker/Mainsail to this script's versions
#   ./install.sh --uninstall     remove everything except ~/printer_data
#
# Run ./install.sh --help for all options.
set -Eeuo pipefail

# ---------- pinned versions (same as the original klipper-desktop AppImage) ----------
KLIPPER_REPO="https://github.com/Klipper3d/klipper.git"
KLIPPER_REF="282db764dc568841837f68af3964762189d2baee"   # v0.13.0-822
MOONRAKER_REPO="https://github.com/Arksine/moonraker.git"
MOONRAKER_REF="b559b9a81161f958a43c2f527b6ad96f73310d5d" # v0.11.0-4
MAINSAIL_VERSION="v2.19.0"
MAINSAIL_URL="https://github.com/mainsail-crew/mainsail/releases/download/${MAINSAIL_VERSION}/mainsail.zip"
MAINSAIL_SHA256="c4d9d96f89851c6ae0709c2f20725447f3fe8c57cf193869b0083441bd93378a"

# ---------- defaults ----------
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/klipper-webui"
DATA="$HOME/printer_data"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
LISTEN="127.0.0.1"
PORT="7136"
MOONRAKER_URL="http://127.0.0.1:7125"
MODE="install"
ATTACH=0
WITH_DEPS=1
WITH_SYSTEMD=1
ASSUME_YES=0
NO_SUDO=0
NO_START=0
MARKER="# managed-by: klipper-webui"

# ---------- output ----------
if [[ -t 1 ]]; then B=$'\e[1m'; R=$'\e[31m'; Y=$'\e[33m'; G=$'\e[32m'; N=$'\e[0m'; else B=; R=; Y=; G=; N=; fi
step() { printf '%s==>%s %s\n' "$B" "$N" "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '%swarning:%s %s\n' "$Y" "$N" "$*" >&2; }
die()  { printf '%serror:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }
trap 'die "failed at line $LINENO: $BASH_COMMAND"' ERR

ask() { # ask "question" -> 0 for yes
  [[ $ASSUME_YES == 1 ]] && return 0
  [[ -t 0 ]] || return 1
  local a; read -r -p "$1 [y/N] " a; [[ $a =~ ^[Yy] ]]
}

usage() {
  cat <<EOF
Usage: $0 [options]

  --lan               listen on all interfaces (private networks only); default is this computer only
  --port N            web UI port (default $PORT)
  --data DIR          printer data directory (default ~/printer_data)
  --prefix DIR        install directory (default ${PREFIX/#$HOME/\~})
  --attach [URL]      install only Mainsail + hub, using an existing Moonraker (default $MOONRAKER_URL)
  --update            re-pin Klipper, Moonraker and Mainsail to the versions in this script
  --uninstall         stop and remove services and code; keeps the data directory
  --no-deps           do not install distro packages
  --no-sudo           never use sudo (implies --no-deps; prints the commands instead)
  --no-systemd        do not write or start systemd units (for containers and testing)
  --no-start          write systemd units but do not enable or start them
  -y, --yes           answer yes to questions
  -h, --help          this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lan) LISTEN="0.0.0.0" ;;
    --port) PORT="${2:?}"; shift ;;
    --data) DATA="$(realpath -m "${2:?}")"; shift ;;
    --prefix) PREFIX="$(realpath -m "${2:?}")"; shift ;;
    --attach) ATTACH=1; if [[ ${2:-} =~ ^https?:// ]]; then MOONRAKER_URL="$2"; shift; fi ;;
    --update) MODE="update" ;;
    --uninstall) MODE="uninstall" ;;
    --no-deps) WITH_DEPS=0 ;;
    --no-sudo) NO_SUDO=1; WITH_DEPS=0 ;;
    --no-systemd) WITH_SYSTEMD=0 ;;
    --no-start) NO_START=1 ;;
    -y|--yes) ASSUME_YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
  shift
done

[[ $EUID -ne 0 ]] || die "run this as your normal user, not root. It asks for sudo when it needs it."
[[ $PORT =~ ^[0-9]+$ ]] || die "--port must be a number"
SUDO="sudo"; command -v sudo >/dev/null || SUDO=""
can_sudo() { [[ $NO_SUDO == 0 ]]; }

systemd_user_ok() { [[ $WITH_SYSTEMD == 1 ]] && command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; }

# ---------- uninstall ----------
if [[ $MODE == uninstall ]]; then
  step "Removing klipper-webui"
  if systemd_user_ok; then
    systemctl --user disable --now klipper-webui.service moonraker.service klipper.service 2>/dev/null || true
  fi
  for u in klipper-webui.service moonraker.service klipper.service; do
    if [[ -f $UNIT_DIR/$u ]] && grep -q "$MARKER" "$UNIT_DIR/$u"; then rm -f "$UNIT_DIR/$u"; info "removed $u"; fi
  done
  systemd_user_ok && systemctl --user daemon-reload || true
  rm -f "$APP_DIR/klipper-webui.desktop"
  [[ -d $PREFIX ]] && rm -rf "$PREFIX" && info "removed $PREFIX"
  info "kept your printer data in $DATA"
  exit 0
fi

# ---------- distro packages ----------
install_deps() {
  local pm pkgs=()
  if command -v apt-get >/dev/null; then
    pm="apt-get"
    pkgs=(git curl python3 python3-venv python3-dev build-essential libffi-dev libsodium-dev zlib1g-dev
          libjpeg-dev libopenjp2-7 liblmdb-dev ca-certificates)
  elif command -v dnf >/dev/null; then
    pm="dnf"
    pkgs=(git curl python3 python3-devel gcc make libffi-devel libsodium zlib-devel libjpeg-turbo-devel
          lmdb-devel ca-certificates)
  elif command -v pacman >/dev/null; then
    pm="pacman"
    pkgs=(git curl python base-devel libffi libsodium zlib libjpeg-turbo lmdb ca-certificates)
  elif command -v zypper >/dev/null; then
    pm="zypper"
    pkgs=(git curl python3 python3-devel gcc make libffi-devel libsodium23 zlib-devel libjpeg8-devel
          lmdb-devel ca-certificates)
  else
    warn "unknown package manager; make sure git, curl, python3 (with venv), gcc and libsodium are installed"
    return
  fi
  step "Installing system packages with $pm"
  info "${pkgs[*]}"
  case "$pm" in
    apt-get) $SUDO apt-get update -qq && $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${pkgs[@]}" ;;
    dnf) $SUDO dnf install -y -q "${pkgs[@]}" ;;
    pacman) $SUDO pacman -S --needed --noconfirm "${pkgs[@]}" ;;
    zypper) $SUDO zypper --non-interactive install --no-recommends "${pkgs[@]}" ;;
  esac
  install_ffmpeg "$pm"
}

# ffmpeg drives the USB camera live view. Optional: the rest works without it,
# so a missing package only warns. Fedora ships it as ffmpeg-free (MJPEG included).
install_ffmpeg() {
  local pm=$1 cand
  command -v ffmpeg >/dev/null && return
  case "$pm" in
    apt-get) cand=(ffmpeg) ;;
    dnf) cand=(ffmpeg-free ffmpeg) ;;
    pacman) cand=(ffmpeg) ;;
    zypper) cand=(ffmpeg ffmpeg-7 ffmpeg-4) ;;
  esac
  for p in "${cand[@]}"; do
    case "$pm" in
      apt-get) $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$p" ;;
      dnf) $SUDO dnf install -y -q "$p" ;;
      pacman) $SUDO pacman -S --needed --noconfirm "$p" ;;
      zypper) $SUDO zypper --non-interactive install --no-recommends "$p" ;;
    esac >/dev/null 2>&1 && command -v ffmpeg >/dev/null && { info "ffmpeg installed ($p) for the camera view"; return; }
  done
  warn "could not install ffmpeg; the USB camera view stays off until you install it"
}

# ---------- helpers ----------
git_pin() { # git_pin URL DIR REF
  local url=$1 dir=$2 ref=$3
  if [[ ! -d $dir/.git ]]; then
    git clone --quiet --filter=blob:none "$url" "$dir"
  fi
  if ! git -C "$dir" cat-file -e "$ref^{commit}" 2>/dev/null || [[ $MODE == update ]]; then
    git -C "$dir" fetch --quiet origin
  fi
  if [[ -n $(git -C "$dir" status --porcelain --untracked-files=no) ]]; then
    warn "$dir has local changes; leaving them in place"
  fi
  git -C "$dir" -c advice.detachedHead=false checkout --quiet "$ref"
  info "$(basename "$dir") at $(git -C "$dir" describe --tags --always 2>/dev/null)"
}

make_venv() { # make_venv DIR REQUIREMENTS [WORKDIR]
  local venv=$1 req=$2 wd=${3:-.}
  [[ -x $venv/bin/python ]] || python3 -m venv "$venv"
  "$venv/bin/python" -m pip install --quiet --upgrade pip wheel
  (cd "$wd" && "$venv/bin/python" -m pip install --quiet -r "$req")
}

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

serial_group() {
  if getent group dialout >/dev/null; then echo dialout
  elif getent group uucp >/dev/null; then echo uucp
  else echo dialout; fi
}

write_if_changed() { # write_if_changed FILE  (content on stdin)
  local tmp; tmp="$(mktemp)"; cat >"$tmp"
  if [[ -f $1 ]] && cmp -s "$tmp" "$1"; then rm -f "$tmp"; return 1; fi
  mkdir -p "$(dirname "$1")"; mv "$tmp" "$1"; chmod 644 "$1"; return 0
}

# ---------- preflight ----------
[[ -f $SRC_DIR/hub/klipper_webui_hub.py ]] || die "run this script from the klipper-webui folder"
if [[ $ATTACH == 0 ]]; then
  existing=()
  for s in klipper moonraker; do
    systemctl is-active --quiet "$s.service" 2>/dev/null && existing+=("$s")
  done
  if (( ${#existing[@]} )); then
    warn "Klipper is already running as a system service (${existing[*]}), for example from KIAUH."
    info "Either keep it and install only the web UI:   $0 --attach"
    info "or stop it so this installer can run Klipper: sudo systemctl disable --now ${existing[*]}"
    exit 1
  fi
  if port_busy 7125 && ! { systemd_user_ok && systemctl --user is-active --quiet moonraker.service; }; then
    warn "something already listens on port 7125 (Moonraker's port)."
    info "If that is Moonraker, install only the web UI with: $0 --attach"
    exit 1
  fi
fi

[[ $WITH_DEPS == 1 ]] && install_deps
for c in git python3 curl; do command -v "$c" >/dev/null || die "$c is required"; done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 3.9 or newer is required"
python3 -c 'import venv, ensurepip' 2>/dev/null || die "python3 venv support is missing (Debian/Ubuntu: python3-venv)"

mkdir -p "$PREFIX"

# ---------- Klipper + Moonraker ----------
if [[ $ATTACH == 0 ]]; then
  step "Klipper"
  git_pin "$KLIPPER_REPO" "$PREFIX/klipper" "$KLIPPER_REF"
  make_venv "$PREFIX/klippy-env" "$PREFIX/klipper/scripts/klippy-requirements.txt"
  info "compiling the C helper"
  (cd "$PREFIX/klipper/klippy" && "$PREFIX/klippy-env/bin/python" -c 'import chelper; chelper.get_ffi()' >/dev/null)

  step "Moonraker"
  git_pin "$MOONRAKER_REPO" "$PREFIX/moonraker" "$MOONRAKER_REF"
  make_venv "$PREFIX/moonraker-env" "$PREFIX/moonraker/scripts/moonraker-requirements.txt" "$PREFIX/moonraker/scripts"
  HUB_PY="$PREFIX/moonraker-env/bin/python"   # Moonraker's venv already has tornado
else
  step "Hub runtime"
  [[ -x $PREFIX/hub-env/bin/python ]] || python3 -m venv "$PREFIX/hub-env"
  "$PREFIX/hub-env/bin/python" -m pip install --quiet "tornado>=6.2,<7"
  HUB_PY="$PREFIX/hub-env/bin/python"
fi

# ---------- Mainsail ----------
step "Mainsail $MAINSAIL_VERSION"
if [[ $MODE == update || ! -f $PREFIX/mainsail/.version ]] || [[ $(cat "$PREFIX/mainsail/.version" 2>/dev/null) != "$MAINSAIL_VERSION" ]]; then
  tmpzip="$(mktemp --suffix=.zip)"
  curl -fsSL "$MAINSAIL_URL" -o "$tmpzip"
  echo "$MAINSAIL_SHA256  $tmpzip" | sha256sum -c --quiet - || die "Mainsail download checksum mismatch"
  rm -rf "$PREFIX/mainsail.new"
  python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$tmpzip" "$PREFIX/mainsail.new"
  rm -f "$tmpzip"
  rm -rf "$PREFIX/mainsail"; mv "$PREFIX/mainsail.new" "$PREFIX/mainsail"
  printf '%s\n' "$MAINSAIL_VERSION" >"$PREFIX/mainsail/.version"
fi
info "checksum verified, files in $PREFIX/mainsail"

# ---------- hub ----------
step "Setup hub"
rm -rf "$PREFIX/hub"
mkdir -p "$PREFIX/hub"
cp -R "$SRC_DIR/hub/klipper_webui_hub.py" "$SRC_DIR/hub/camera.py" "$SRC_DIR/hub/static" "$PREFIX/hub/"
cp -R "$SRC_DIR/configs" "$PREFIX/"
info "installed to $PREFIX/hub"

# ---------- printer data (same rules as the original app: never overwrite your configs) ----------
if [[ $ATTACH == 0 ]]; then
  step "Printer data in $DATA"
  mkdir -p "$DATA"/{config,logs,gcodes,comms,database}
  for f in printer.cfg mainsail.cfg; do
    if [[ ! -e $DATA/config/$f ]]; then
      sed "s|~/printer_data|$DATA|g" "$SRC_DIR/configs/$f" >"$DATA/config/$f"
      info "created config/$f"
    else
      info "kept your config/$f"
    fi
  done
  mconf="$DATA/config/moonraker.conf"
  bundled="$(sed "s|~/printer_data|$DATA|g" "$SRC_DIR/configs/moonraker.conf")"
  if [[ -f $mconf ]] && [[ $(head -n1 "$mconf") != "$MARKER" ]]; then
    cp -p "$mconf" "$mconf.bak"
    info "your moonraker.conf was saved as moonraker.conf.bak"
  fi
  if [[ ! -f $mconf ]] || [[ $(cat "$mconf") != "$bundled" ]]; then
    printf '%s\n' "$bundled" >"$mconf"
    info "wrote config/moonraker.conf"
  fi
fi

# ---------- systemd user services ----------
HUB_ARGS=(--mainsail-dir "$PREFIX/mainsail" --data "$DATA" --listen "$LISTEN" --port "$PORT" --moonraker "$MOONRAKER_URL")
if [[ $ATTACH == 1 ]]; then HUB_ARGS+=(--service-manager none); else HUB_ARGS+=(--service-manager user); fi

q() { # quote arguments for a systemd ExecStart line
  local a out=()
  for a in "$@"; do
    a=${a//\\/\\\\}; a=${a//\"/\\\"}; a=${a//%/%%}; a=${a//\$/\$\$}
    if [[ $a =~ [[:space:]] ]]; then out+=("\"$a\""); else out+=("$a"); fi
  done
  printf '%s' "${out[*]}"
}
if [[ $WITH_SYSTEMD == 1 ]]; then
  step "systemd user services"
  if [[ $ATTACH == 0 ]]; then
    write_if_changed "$UNIT_DIR/klipper.service" <<EOF
$MARKER
[Unit]
Description=Klipper 3D printer host (klipper-webui)
After=network-online.target

[Service]
Type=simple
Environment=PYTHONNOUSERSITE=1
ExecStart=$(q "$PREFIX/klippy-env/bin/python" "$PREFIX/klipper/klippy/klippy.py" "$DATA/config/printer.cfg" -I "$DATA/comms/klippy.serial" -l "$DATA/logs/klippy.log" -a "$DATA/comms/klippy.sock")
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
    write_if_changed "$UNIT_DIR/moonraker.service" <<EOF
$MARKER
[Unit]
Description=Moonraker API for Klipper (klipper-webui)
After=network-online.target klipper.service
Wants=klipper.service

[Service]
Type=simple
Environment=PYTHONNOUSERSITE=1
ExecStart=$(q "$PREFIX/moonraker-env/bin/python" "$PREFIX/moonraker/moonraker/moonraker.py" -d "$DATA")
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
  fi
  write_if_changed "$UNIT_DIR/klipper-webui.service" <<EOF
$MARKER
[Unit]
Description=Mainsail web UI and setup hub (klipper-webui)
After=network-online.target moonraker.service

[Service]
Type=simple
Environment=PYTHONNOUSERSITE=1
ExecStart=$(q "$HUB_PY" "$PREFIX/hub/klipper_webui_hub.py" "${HUB_ARGS[@]}")
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  if [[ $NO_START == 1 ]]; then
    info "units written to $UNIT_DIR (not started)"
  elif systemd_user_ok; then
    systemctl --user daemon-reload
    units=(klipper-webui.service); [[ $ATTACH == 0 ]] && units=(klipper.service moonraker.service klipper-webui.service)
    systemctl --user enable --quiet "${units[@]}"
    systemctl --user restart "${units[@]}"
    info "started ${units[*]}"
    if [[ $(loginctl show-user "$USER" -p Linger --value 2>/dev/null) != yes ]]; then
      loginctl enable-linger "$USER" 2>/dev/null || { can_sudo && $SUDO loginctl enable-linger "$USER"; } || \
        warn "could not enable lingering; the printer stops when you log out"
      info "services keep running when you log out (loginctl linger)"
    fi
  else
    warn "no systemd user session found; units written to $UNIT_DIR but not started"
  fi
fi

# ---------- device permissions (serial ported from the original app's check) ----------
grant_group() { # grant_group GROUP WHY
  local grp=$1 why=$2
  getent group "$grp" >/dev/null || return 0
  [[ " $(id -nG "$USER") " == *" $grp "* ]] && return 0
  step "Permission: $grp"
  info "$why"
  if can_sudo && ask "Add $USER to $grp now (uses sudo)?"; then
    $SUDO usermod -aG "$grp" "$USER" && info "added. Log out and back in (or reboot) once for it to apply."
  else
    info "run later: sudo usermod -aG $grp $USER   then log out and back in"
  fi
}
if [[ $ATTACH == 0 ]]; then
  grant_group "$(serial_group)" "Klipper needs this group to open the printer's USB port."
fi
grant_group video "The camera view needs this group to open a USB camera while you are logged out."
command -v ffmpeg >/dev/null || warn "ffmpeg not found: install it to see a USB camera in the web UI"

# ---------- launcher ----------
host="localhost"; [[ $LISTEN != 127.0.0.1 ]] && host="$(hostname -f 2>/dev/null || hostname)"
write_if_changed "$APP_DIR/klipper-webui.desktop" <<EOF || true
[Desktop Entry]
Type=Application
Name=Klipper
Comment=Klipper + Moonraker + Mainsail in your browser
Exec=xdg-open http://localhost:$PORT/
Icon=$PREFIX/mainsail/img/icons/icon-192.png
Terminal=false
Categories=Utility;
StartupNotify=false
EOF

printf '\n%sDone.%s Open %shttp://localhost:%s/%s\n' "$G" "$N" "$B" "$PORT" "$N"
printf '    setup page: http://localhost:%s/hub\n' "$PORT"
[[ $LISTEN != 127.0.0.1 ]] && printf '    on your network: http://%s:%s/\n' "$host" "$PORT"
printf '    config: %s/config/printer.cfg\n' "$DATA"
[[ $WITH_SYSTEMD == 1 ]] && printf '    logs:   journalctl --user -u klipper -u moonraker -u klipper-webui -f\n'
exit 0
