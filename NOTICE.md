# Notices

klipper-webui is GPL-3.0 (see LICENSE). It includes or builds on:

- **Klipper** (GPL-3.0), **Moonraker** (GPL-3.0), **Mainsail** (GPL-3.0). They are fetched at install time, not vendored. `configs/mainsail.cfg` is from mainsail-config, by Alex Zellner, GPL-3.0.
- **haj** (https://www.haj.trading/): the visual style (black surfaces, sharp hairline boxes, outline buttons, type scale) is modelled on its site. No code, images or ASCII art from it are included.
- **unslop** by Damir Sokolovsky (@heydamir), https://github.com/heydamir/unslop, CC BY 4.0. The process rules in `hub/static/tokens.css`, `hub.css` and `mainsail-theme.css` (sentence case, 4px grid, motion, quiet chrome) follow it.
- **Manrope** (`hub/static/fonts/manrope-var-latin.woff2`), SIL Open Font License 1.1. See `hub/static/fonts/OFL-Manrope.txt`.
- **Geist Mono** (`hub/static/fonts/geist-mono-var-latin.woff2`), SIL Open Font License 1.1. See `hub/static/fonts/OFL-GeistMono.txt`.
- **ffmpeg** (LGPL/GPL) is used as an external program for the camera stream; it is installed from your distribution or nixpkgs, not bundled.
- **Lucide** icons (inline in `hub.html` and `mainsail-bridge.js`), ISC license, https://lucide.dev.
