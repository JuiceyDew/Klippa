#!/usr/bin/env python3
"""klipper-webui hub.

Serves Mainsail, proxies the Moonraker API (HTTP and WebSocket) on one port,
and adds a small setup page at /hub: service status, serial port picker,
permission check, USB camera live view, logs and config backup. While a print
runs it holds a systemd sleep inhibitor.

Port of the original klipper-desktop Electron main.js, without Electron.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import grp
import io
import ipaddress
import json
import logging
import mimetypes
import os
import pwd
import re
import shutil
import socket
import tarfile
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import tornado.httpclient
import tornado.ioloop
import tornado.web
import tornado.websocket
import tornado.iostream
from tornado.httputil import HTTPHeaders

try:
    from . import camera as cam  # type: ignore[no-redef]
except ImportError:  # run as a script: camera.py sits next to this file
    import camera as cam  # type: ignore[no-redef]

__version__ = "1.1.0"
log = logging.getLogger("klipper-webui")

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.environ.get("KLIPPER_WEBUI_STATIC", os.path.join(HERE, "static"))

# Same routing rule as the Electron app: these prefixes go to Moonraker.
API_RE = re.compile(r"^/(websocket|printer|api|access|machine|server)(/|$|\?)")
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
}
LOOPBACK_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128")]
PRIVATE_NETS = LOOPBACK_NETS + [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10", "fc00::/7", "fe80::/10",
)]
LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "[::1]", "::1"}
BUSY_STATES = {"printing", "paused"}
INJECT_HEAD = '<link rel="stylesheet" href="/hub/static/mainsail-theme.css">'
INJECT_BODY = '<script src="/hub/static/mainsail-bridge.js" defer></script>'
SAVE_CONFIG_MARK = "#*# <---------------------- SAVE_CONFIG ---------------------->"


# --------------------------------------------------------------------------
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------
def is_api_path(path: str) -> bool:
    return bool(API_RE.match(path))


def inject_index(html: str) -> str:
    """Add the theme stylesheet and the hub bridge script to Mainsail's index.html."""
    if INJECT_HEAD in html:
        return html
    html = html.replace("</head>", INJECT_HEAD + "\n</head>", 1)
    html = html.replace("</body>", INJECT_BODY + "\n</body>", 1)
    return html


def safe_join(root: str, url_path: str) -> Optional[str]:
    """Resolve url_path under root; None if it escapes root."""
    root = os.path.realpath(root)
    rel = url_path.split("?", 1)[0].lstrip("/")
    full = os.path.realpath(os.path.join(root, rel))
    if full != root and not full.startswith(root + os.sep):
        return None
    return full


_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]")
_SERIAL_RE = re.compile(r"^(\s*serial\s*[:=]\s*)(\S.*?)(\s*(?:[#;].*)?)$")


def _mcu_section_bounds(lines: List[str]):
    """Return (header_index, end_index) of the top-level [mcu] section, or None.

    The SAVE_CONFIG block is never touched.
    """
    start = None
    for i, line in enumerate(lines):
        if line.startswith("#*#"):
            break
        m = _SECTION_RE.match(line)
        if m:
            if start is not None:
                return start, i
            if m.group(1).strip() == "mcu":
                start = i
    if start is None:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("#*#"):
            end = i
            break
    return start, end


def read_mcu_serial(cfg_text: str) -> Optional[str]:
    lines = cfg_text.splitlines()
    bounds = _mcu_section_bounds(lines)
    if bounds is None:
        return None
    for line in lines[bounds[0] + 1:bounds[1]]:
        m = _SERIAL_RE.match(line)
        if m:
            return m.group(2).strip()
    return None


def set_mcu_serial(cfg_text: str, new_path: str) -> str:
    """Return cfg_text with [mcu] serial set to new_path. Only that line changes."""
    if not new_path.startswith("/dev/") or any(c in new_path for c in "\r\n#;"):
        raise ValueError("serial path must be a /dev path")
    keep_nl = cfg_text.endswith("\n")
    lines = cfg_text.splitlines()
    bounds = _mcu_section_bounds(lines)
    if bounds is None:
        # Add a [mcu] section before SAVE_CONFIG (or at the end).
        insert_at = next((i for i, l in enumerate(lines) if l.startswith("#*#")), len(lines))
        block = ["[mcu]", "serial: " + new_path, ""]
        lines[insert_at:insert_at] = block
    else:
        start, end = bounds
        for i in range(start + 1, end):
            m = _SERIAL_RE.match(lines[i])
            if m:
                lines[i] = m.group(1) + new_path + m.group(3)
                break
        else:
            lines.insert(start + 1, "serial: " + new_path)
    out = "\n".join(lines)
    return out + "\n" if keep_nl else out


def host_allowed(host_header: str, lan: bool) -> bool:
    """DNS-rebinding guard: in local mode only loopback host names are accepted."""
    if lan:
        return True
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        host = host[: host.find("]") + 1]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host in LOCAL_HOSTNAMES or host == socket.gethostname().lower()


def client_allowed(remote_ip: str, nets) -> bool:
    try:
        ip = ipaddress.ip_address(remote_ip.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in nets)


def tail_file(path: str, lines: int = 200, max_bytes: int = 512 * 1024) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(data.splitlines()[-lines:])


# --------------------------------------------------------------------------
# App state
# --------------------------------------------------------------------------
class Hub:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.data = os.path.abspath(os.path.expanduser(args.data))
        self.mainsail = os.path.abspath(args.mainsail_dir)
        self.moonraker = args.moonraker.rstrip("/")
        self.services = [s for s in args.services.split(",") if s]
        self.lan = args.listen not in ("127.0.0.1", "::1", "localhost")
        nets = list(LOOPBACK_NETS)
        if self.lan:
            nets = list(PRIVATE_NETS)
        for extra in filter(None, (args.allow or "").split(",")):
            nets.append(ipaddress.ip_network(extra.strip(), strict=False))
        self.allowed_nets = nets
        self.http = tornado.httpclient.AsyncHTTPClient(max_clients=64)
        self.inhibitor: Optional[asyncio.subprocess.Process] = None
        self.last_print_state = "unknown"
        self._index_cache: Optional[tuple] = None
        # camera
        self.camera = cam.CameraStream()
        self.camera_source_override: Optional[str] = getattr(args, "camera_source", None)
        self.cameras: List[Dict[str, Any]] = []
        self.cam_settings = cam.load_settings(self.camera_cfg)
        self.cam_active: Optional[str] = None
        self._cam_registered: Optional[Dict[str, Any]] = None
        self._cam_wake = asyncio.Event()

    # ----- paths
    @property
    def printer_cfg(self) -> str:
        return os.path.join(self.data, "config", "printer.cfg")

    @property
    def camera_cfg(self) -> str:
        return os.path.join(self.data, "config", "klippa-camera.json")

    # ----- moonraker access
    async def mr_get(self, path: str, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
        try:
            r = await self.http.fetch(self.moonraker + path, request_timeout=timeout, raise_error=False)
        except Exception:  # connection refused etc.
            return None
        if r.code != 200:
            try:
                return {"error": json.loads(r.body or b"{}").get("error"), "code": r.code}
            except Exception:
                return {"error": {"message": "HTTP %d" % r.code}, "code": r.code}
        try:
            return json.loads(r.body)
        except Exception:
            return None

    async def mr_post(self, path: str, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
        try:
            r = await self.http.fetch(self.moonraker + path, method="POST", body=b"",
                                      request_timeout=timeout, raise_error=False)
        except Exception:
            return None
        try:
            return json.loads(r.body or b"{}")
        except Exception:
            return {"code": r.code}

    async def mr_json(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                      timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        try:
            r = await self.http.fetch(
                self.moonraker + path, method=method, request_timeout=timeout, raise_error=False,
                body=json.dumps(body) if body is not None else None,
                headers={"Content-Type": "application/json"} if body is not None else None)
        except Exception:
            return None
        try:
            out = json.loads(r.body or b"{}")
        except Exception:
            out = {}
        out["_code"] = r.code
        return out

    async def print_state(self) -> str:
        r = await self.mr_get("/printer/objects/query?print_stats=state", 2.0)
        try:
            return r["result"]["status"]["print_stats"]["state"]
        except Exception:
            return "unknown"

    # ----- systemd
    async def _run(self, *cmd: str, timeout: float = 10.0) -> tuple:
        try:
            p = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
            return p.returncode, out.decode("utf-8", "replace").strip()
        except (OSError, asyncio.TimeoutError) as e:
            return 127, str(e)

    def _systemctl(self) -> List[str]:
        return ["systemctl", "--user"] if self.args.service_manager == "user" else ["systemctl"]

    async def service_states(self) -> Dict[str, str]:
        if self.args.service_manager == "none" or not shutil.which("systemctl"):
            return {}
        out = {}
        for s in self.services:
            _, txt = await self._run(*self._systemctl(), "is-active", s + ".service", timeout=3)
            out[s] = txt.splitlines()[-1] if txt else "unknown"
        return out

    async def restart_service(self, name: str) -> tuple:
        if name not in self.services:
            return False, "unknown service"
        if self.args.service_manager == "user":
            code, txt = await self._run("systemctl", "--user", "restart", name + ".service", timeout=30)
            return code == 0, txt
        if self.args.service_manager == "system":
            r = await self.mr_post("/machine/services/restart?" + urlencode({"service": name}), 30)
            if r and "result" in r:
                return True, ""
            msg = (r or {}).get("error", {}).get("message") if isinstance((r or {}).get("error"), dict) else None
            return False, msg or "Moonraker could not restart the service (enable allowSystemControl)"
        return False, "service control is off"

    # ----- sleep inhibitor
    async def inhibit_loop(self) -> None:
        if not shutil.which("systemd-inhibit"):
            log.info("systemd-inhibit not found; sleep blocking during prints is off")
            return
        while True:
            st = await self.print_state()
            self.last_print_state = st
            busy = st in BUSY_STATES
            if busy and self.inhibitor is None:
                try:
                    self.inhibitor = await asyncio.create_subprocess_exec(
                        "systemd-inhibit", "--what=sleep:idle", "--who=klipper-webui",
                        "--why=3D print in progress", "--mode=block", "sleep", "infinity",
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    log.info("print running: holding sleep inhibitor")
                except OSError as e:
                    log.warning("could not start systemd-inhibit: %s", e)
            elif self.inhibitor is not None and (not busy or self.inhibitor.returncode is not None):
                if self.inhibitor.returncode is None:
                    self.inhibitor.terminate()
                    await self.inhibitor.wait()
                self.inhibitor = None
                log.info("print finished: released sleep inhibitor")
            await asyncio.sleep(10)

    # ----- camera
    def camera_webcam_item(self) -> Dict[str, Any]:
        s = self.cam_settings
        w, h = (int(x) for x in s["resolution"].split("x"))
        return {
            "name": "usb", "location": "printer", "service": "mjpegstreamer-adaptive",
            "enabled": True, "icon": "mdiWebcam",
            "stream_url": "/webcam/stream", "snapshot_url": "/webcam/snapshot",
            "target_fps": s["fps"], "target_fps_idle": 2,
            "aspect_ratio": "16:9" if abs(w / h - 16 / 9) < 0.05 else "4:3",
            "rotation": s["rotate"], "flip_horizontal": s["flip"], "flip_vertical": False,
        }

    def camera_refresh(self) -> None:
        """Rescan devices and point the stream at the chosen one."""
        if self.camera_source_override:
            self.cameras = [{"path": self.camera_source_override, "node": "test",
                             "name": "Test source", "group": "video", "access": True}]
        else:
            self.cameras = cam.list_cameras()
        active = cam.pick_device(self.cam_settings, self.cameras)
        if active != self.cam_active:
            log.info("camera: %s", active or "none")
        self.cam_active = active
        self.camera.configure(active, self.cam_settings["resolution"], self.cam_settings["fps"])

    async def camera_sync_moonraker(self) -> None:
        """Register the stream as Moonraker webcam "usb" so Mainsail and timelapse see it."""
        want = self.camera_webcam_item() if self.cam_active else None
        if want == self._cam_registered:
            return
        if want:
            r = await self.mr_json("POST", "/server/webcams/item", want)
            if r and r.get("_code") == 200:
                self._cam_registered = want
                log.info("camera: registered with Moonraker as webcam 'usb'")
        else:
            r = await self.mr_json("DELETE", "/server/webcams/item?name=usb")
            if r and r.get("_code") in (200, 404):
                self._cam_registered = None

    async def camera_loop(self) -> None:
        n = 0
        while True:
            try:
                self.camera_refresh()
                if n % 10 == 0:
                    # Moonraker restarted or its database was reset: check the entry still exists
                    r = await self.mr_json("GET", "/server/webcams/item?name=usb")
                    if r is not None and r.get("_code") == 404:
                        self._cam_registered = None
                await self.camera_sync_moonraker()
            except Exception:
                log.exception("camera loop")
            n += 1
            self._cam_wake.clear()
            try:
                await asyncio.wait_for(self._cam_wake.wait(), 3)
            except asyncio.TimeoutError:
                pass

    def camera_info(self) -> Dict[str, Any]:
        user = pwd.getpwuid(os.getuid()).pw_name
        blocked = [c for c in self.cameras if not c["access"]]
        group = blocked[0]["group"] if blocked else "video"
        return {
            "ffmpeg": bool(self.camera.ffmpeg),
            "cameras": self.cameras,
            "settings": self.cam_settings,
            "active": self.cam_active,
            "registered": self._cam_registered is not None,
            "access_ok": not blocked,
            "fix": None if not blocked else
                   "sudo usermod -aG %s %s   # then log out and back in" % (group, user),
            **self.camera.status(),
        }

    # ----- serial
    def serial_info(self) -> Dict[str, Any]:
        devices = []
        seen = set()
        byid = "/dev/serial/by-id"
        if os.path.isdir(byid):
            for n in sorted(os.listdir(byid)):
                p = os.path.join(byid, n)
                tgt = os.path.realpath(p)
                seen.add(tgt)
                devices.append(self._dev_entry(p, tgt, n))
        try:
            raw = sorted(d for d in os.listdir("/dev") if re.match(r"^tty(USB|ACM)\d+$", d))
        except OSError:
            raw = []
        for d in raw:
            p = "/dev/" + d
            if p not in seen:
                devices.append(self._dev_entry(p, p, d))
        try:
            with open(self.printer_cfg, encoding="utf-8") as f:
                current = read_mcu_serial(f.read())
        except OSError:
            current = None
        user = pwd.getpwuid(os.getuid()).pw_name
        blocked = [d for d in devices if not d["access"]]
        group = blocked[0]["group"] if blocked else _serial_group()
        in_group = group in _user_groups()
        return {
            "devices": devices,
            "current": current,
            "current_present": bool(current and os.path.exists(current)),
            "user": user,
            "group": group,
            "access_ok": not blocked,
            "in_group": in_group,
            "fix": None if not blocked else
                   "sudo usermod -aG %s %s   # then log out and back in" % (group, user),
        }

    @staticmethod
    def _dev_entry(path: str, target: str, label: str) -> Dict[str, Any]:
        try:
            gid = os.stat(target).st_gid
            group = grp.getgrgid(gid).gr_name
        except (OSError, KeyError):
            group = _serial_group()
        return {"path": path, "target": target, "label": label, "group": group,
                "access": os.access(target, os.R_OK | os.W_OK)}


def _serial_group() -> str:
    for g in ("dialout", "uucp"):
        try:
            grp.getgrnam(g)
            return g
        except KeyError:
            pass
    return "dialout"


def _user_groups() -> set:
    names = set()
    for gid in os.getgroups():
        try:
            names.add(grp.getgrgid(gid).gr_name)
        except KeyError:
            pass
    return names


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
class Base(tornado.web.RequestHandler):
    hub: Hub

    def initialize(self, hub: Hub) -> None:
        self.hub = hub

    def prepare(self):
        if not client_allowed(self.request.remote_ip or "", self.hub.allowed_nets):
            raise tornado.web.HTTPError(403, "client not allowed")
        if not host_allowed(self.request.headers.get("Host", ""), self.hub.lan):
            raise tornado.web.HTTPError(403, "host not allowed")

    def set_default_headers(self) -> None:
        self.set_header("X-Content-Type-Options", "nosniff")

    def check_same_origin(self) -> None:
        """Block cross-site writes (CSRF): Origin, when sent, must match Host."""
        origin = self.request.headers.get("Origin")
        if origin and origin != "null":
            host = origin.split("://", 1)[-1]
            if host.lower() != self.request.headers.get("Host", "").lower():
                raise tornado.web.HTTPError(403, "cross-origin request refused")

    def json(self, obj: Any, status: int = 200) -> None:
        self.set_status(status)
        self.set_header("Content-Type", "application/json")
        self.set_header("Cache-Control", "no-store")
        self.finish(json.dumps(obj))

    def body_json(self) -> Dict[str, Any]:
        try:
            return json.loads(self.request.body or b"{}")
        except ValueError:
            raise tornado.web.HTTPError(400, "invalid JSON")


class HubPage(Base):
    def get(self):
        self.set_header("Cache-Control", "no-store")
        with open(os.path.join(STATIC_DIR, "hub.html"), "rb") as f:
            self.finish(f.read())


class HubStatic(tornado.web.StaticFileHandler):
    def initialize(self, path: str, hub: Hub) -> None:  # type: ignore[override]
        super().initialize(path)
        self.hub = hub

    def prepare(self):
        Base.prepare(self)  # type: ignore[arg-type]

    def set_extra_headers(self, path):
        self.set_header("Cache-Control", "no-cache")


class StatusApi(Base):
    async def get(self):
        h = self.hub
        info, pinfo, objs, services = await asyncio.gather(
            h.mr_get("/server/info"),
            h.mr_get("/printer/info"),
            h.mr_get("/printer/objects/query?print_stats=state,filename,print_duration,message"
                     "&virtual_sdcard=progress&extruder=temperature,target"
                     "&heater_bed=temperature,target&webhooks=state,state_message"),
            h.service_states(),
        )
        moonraker_ok = bool(info and "result" in info)
        res: Dict[str, Any] = {
            "version": __version__,
            "moonraker": moonraker_ok,
            "klippy_state": info["result"].get("klippy_state") if moonraker_ok else "unknown",
            "klippy_message": "",
            "services": services,
            "service_manager": h.args.service_manager,
            "sleep_blocked": h.inhibitor is not None,
            "data_dir": h.data,
            "lan": h.lan,
            "print": None, "temps": {},
        }
        if pinfo and "result" in pinfo:
            res["klippy_message"] = pinfo["result"].get("state_message", "")
            res["klipper_version"] = pinfo["result"].get("software_version")
        elif pinfo and pinfo.get("error"):
            res["klippy_message"] = (pinfo["error"] or {}).get("message", "")
        if moonraker_ok:
            res["moonraker_version"] = info["result"].get("moonraker_version")
        try:
            st = objs["result"]["status"]
            res["print"] = {
                "state": st["print_stats"].get("state"),
                "filename": st["print_stats"].get("filename"),
                "duration": st["print_stats"].get("print_duration"),
                "message": st["print_stats"].get("message"),
                "progress": st.get("virtual_sdcard", {}).get("progress"),
            }
            for k in ("extruder", "heater_bed"):
                if k in st:
                    res["temps"][k] = st[k]
        except Exception:
            pass
        self.json(res)


class SerialApi(Base):
    def get(self):
        self.json(self.hub.serial_info())

    async def post(self):
        self.check_same_origin()
        path = str(self.body_json().get("path", ""))
        if await self.hub.print_state() in BUSY_STATES:
            return self.json({"error": "A print is running. Change the port after it ends."}, 409)
        cfg = self.hub.printer_cfg
        try:
            with open(cfg, encoding="utf-8") as f:
                old = f.read()
            new = set_mcu_serial(old, path)
        except ValueError as e:
            return self.json({"error": str(e)}, 400)
        except OSError as e:
            return self.json({"error": "cannot read printer.cfg: %s" % e}, 500)
        if new != old:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(cfg, "%s.bak-%s" % (cfg, stamp))
            tmp = cfg + ".tmp-webui"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(new)
            os.replace(tmp, cfg)
        self.json({"ok": True, "changed": new != old, "current": path})


class ActionApi(Base):
    async def post(self):
        self.check_same_origin()
        body = self.body_json()
        action = body.get("action")
        force = bool(body.get("force"))
        h = self.hub
        if action in ("restart", "firmware_restart", "restart_service") and not force:
            if await h.print_state() in BUSY_STATES:
                return self.json({"error": "A print is running. Restarting stops it.",
                                  "needs_force": True}, 409)
        if action == "restart":
            r = await h.mr_post("/printer/restart")
        elif action == "firmware_restart":
            r = await h.mr_post("/printer/firmware_restart")
        elif action == "restart_service":
            ok, msg = await h.restart_service(str(body.get("service", "")))
            return self.json({"ok": ok, "message": msg}, 200 if ok else 500)
        else:
            return self.json({"error": "unknown action"}, 400)
        if r is None:
            return self.json({"error": "Moonraker is not reachable"}, 502)
        if "error" in r:
            return self.json({"error": (r["error"] or {}).get("message", "failed")}, 500)
        self.json({"ok": True})


class LogsApi(Base):
    NAMES = {"klippy": "klippy.log", "moonraker": "moonraker.log"}

    def get(self):
        name = self.get_query_argument("name", "klippy")
        try:
            lines = max(10, min(2000, int(self.get_query_argument("lines", "300"))))
        except ValueError:
            lines = 300
        fn = self.NAMES.get(name)
        if not fn:
            raise tornado.web.HTTPError(404)
        path = os.path.join(self.hub.data, "logs", fn)
        self.json({"name": name, "path": path, "text": tail_file(path, lines)})


class BackupApi(Base):
    def get(self):
        src = os.path.join(self.hub.data, "config")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            if os.path.isdir(src):
                tar.add(src, arcname="config")
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
        self.set_header("Content-Type", "application/gzip")
        self.set_header("Content-Disposition",
                        'attachment; filename="klipper-config-%s.tar.gz"' % stamp)
        self.set_header("Cache-Control", "no-store")
        self.finish(buf.getvalue())


class CameraApi(Base):
    def get(self):
        self.json(self.hub.camera_info())

    def post(self):
        self.check_same_origin()
        body = self.body_json()
        merged = dict(self.hub.cam_settings)
        merged.update({k: v for k, v in body.items() if k in cam.DEFAULTS})
        try:
            self.hub.cam_settings = cam.save_settings(self.hub.camera_cfg, merged)
        except OSError as e:
            return self.json({"ok": False, "error": "could not save: %s" % e}, 500)
        self.hub.camera_refresh()
        self.hub._cam_wake.set()
        self.json({"ok": True, **self.hub.camera_info()})


BOUNDARY = "klippaframe"


class WebcamStream(Base):
    """MJPEG stream (multipart/x-mixed-replace), shared by all viewers."""

    async def get(self):
        camera = self.hub.camera
        if not self.hub.cam_active or not camera.ffmpeg:
            raise tornado.web.HTTPError(503, "no camera")
        self.set_header("Content-Type", "multipart/x-mixed-replace; boundary=" + BOUNDARY)
        self.set_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.set_header("Pragma", "no-cache")
        self.set_header("X-Accel-Buffering", "no")
        camera.attach()
        self._closed = False
        misses = 0
        try:
            frame = camera.frame
            while not self._closed:
                if frame is None:
                    frame = await camera.next_frame(5.0)
                    if frame is None:
                        misses += 1
                        if misses >= 3 or not self.hub.cam_active:
                            break
                        continue
                misses = 0
                self.write(b"--" + BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\n"
                           b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n")
                self.write(frame)
                self.write(b"\r\n")
                await self.flush()
                frame = None
        except tornado.iostream.StreamClosedError:
            pass
        finally:
            camera.detach()
        if not self._closed:
            try:
                self.finish()
            except Exception:
                pass

    def on_connection_close(self):
        self._closed = True


class WebcamSnapshot(Base):
    async def get(self):
        if not self.hub.cam_active or not self.hub.camera.ffmpeg:
            raise tornado.web.HTTPError(503, "no camera")
        frame = await self.hub.camera.snapshot()
        if frame is None:
            raise tornado.web.HTTPError(503, self.hub.camera.error or "camera gave no picture")
        self.set_header("Content-Type", "image/jpeg")
        self.set_header("Cache-Control", "no-store")
        self.finish(frame)


class WebcamCompat(Base):
    """mjpg-streamer / crowsnest style URL: /webcam/?action=stream|snapshot."""

    async def get(self):
        action = self.get_query_argument("action", "stream")
        cls = WebcamSnapshot if action == "snapshot" else WebcamStream
        await cls.get(self)  # type: ignore[arg-type]

    def on_connection_close(self):
        self._closed = True


@tornado.web.stream_request_body
class ProxyHandler(Base):
    """Streams any HTTP request under the API prefixes to Moonraker."""
    SUPPORTED_METHODS = ("GET", "HEAD", "POST", "DELETE", "PATCH", "PUT", "OPTIONS")

    def prepare(self):
        super().prepare()
        self.request.connection.set_max_body_size(self.hub.args.max_upload)
        self._queue: asyncio.Queue = asyncio.Queue()
        self._headers_sent = False
        self._resp_headers = HTTPHeaders()
        self._status = 502
        self._reason = None
        has_body = self.request.method in ("POST", "PUT", "PATCH")
        if has_body:
            self.check_same_origin()
        headers = HTTPHeaders()
        for k, v in self.request.headers.get_all():
            if k.lower() not in HOP_BY_HOP:
                headers.add(k, v)
        if has_body and "Content-Length" not in headers:
            headers["Transfer-Encoding"] = "chunked"

        async def producer(write):
            while True:
                chunk = await self._queue.get()
                if chunk is None:
                    return
                await write(chunk)

        req = tornado.httpclient.HTTPRequest(
            self.hub.moonraker + self.request.uri,
            method=self.request.method,
            headers=headers,
            body_producer=producer if has_body else None,
            allow_nonstandard_methods=True,
            follow_redirects=False,
            decompress_response=False,
            request_timeout=3600,
            connect_timeout=5,
            header_callback=self._on_header,
            streaming_callback=self._on_chunk,
        )
        self._fetch = asyncio.ensure_future(self.hub.http.fetch(req, raise_error=False))

    async def data_received(self, chunk: bytes):
        await self._queue.put(chunk)

    def _on_header(self, line: str) -> None:
        if line.startswith("HTTP/"):
            parts = line.split(" ", 2)
            self._resp_headers = HTTPHeaders()
            self._status = int(parts[1])
            self._reason = parts[2].strip() if len(parts) > 2 else None
        elif line.strip():
            self._resp_headers.parse_line(line)

    def _send_headers(self) -> None:
        if self._headers_sent:
            return
        self._headers_sent = True
        self.set_status(self._status, self._reason)
        self.clear_header("Content-Type")
        for k, v in self._resp_headers.get_all():
            if k.lower() not in HOP_BY_HOP:
                self.add_header(k, v)

    def _on_chunk(self, chunk: bytes) -> None:
        self._send_headers()
        self.write(chunk)
        self.flush()

    async def _finish_proxy(self):
        await self._queue.put(None)
        resp = await self._fetch
        if resp.code == 599 and not self._headers_sent:
            self.set_status(502)
            self.set_header("Content-Type", "text/plain")
            return self.finish("Moonraker unavailable")
        self._send_headers()
        self.finish()

    get = head = post = delete = patch = put = options = _finish_proxy  # type: ignore

    def on_connection_close(self):
        self._queue.put_nowait(None)


class WebSocketProxy(tornado.websocket.WebSocketHandler):
    def initialize(self, hub: Hub) -> None:
        self.hub = hub
        self.upstream = None
        self.pending: List[Any] = []

    def prepare(self):
        Base.prepare(self)  # type: ignore[arg-type]

    async def open(self, *args):
        url = "ws" + self.hub.moonraker[4:] + self.request.uri
        try:
            self.upstream = await tornado.websocket.websocket_connect(
                url, on_message_callback=self._from_upstream, max_message_size=64 * 1024 * 1024,
                connect_timeout=10)
        except Exception as e:
            log.warning("websocket upstream failed: %s", e)
            self.close(1011, "Moonraker unavailable")
            return
        for msg, binary in self.pending:
            await self.upstream.write_message(msg, binary=binary)
        self.pending.clear()

    def _from_upstream(self, msg):
        if msg is None:
            if self.ws_connection is not None:
                self.close()
            return
        try:
            self.write_message(msg, binary=isinstance(msg, bytes))
        except tornado.websocket.WebSocketClosedError:
            pass

    async def on_message(self, message):
        binary = isinstance(message, bytes)
        if self.upstream is None:
            self.pending.append((message, binary))
            return
        try:
            await self.upstream.write_message(message, binary=binary)
        except tornado.websocket.WebSocketClosedError:
            self.close()

    def on_close(self):
        if self.upstream is not None:
            self.upstream.close()


class MainsailHandler(Base):
    """Static Mainsail with SPA fallback; index.html gets the unslop theme injected."""

    def get(self, path: str):
        if is_api_path(self.request.path):  # e.g. /server without a trailing segment
            raise tornado.web.HTTPError(404)
        full = safe_join(self.hub.mainsail, self.request.path)
        if full is None:
            raise tornado.web.HTTPError(403)
        if not os.path.isfile(full) or os.path.basename(full) == "index.html":
            return self._index()
        ctype, _ = mimetypes.guess_type(full)
        ext = os.path.splitext(full)[1]
        ctype = {".webmanifest": "application/manifest+json", ".js": "text/javascript",
                 ".woff2": "font/woff2", ".map": "application/json"}.get(ext, ctype)
        self.set_header("Content-Type", ctype or "application/octet-stream")
        # Hashed asset names are immutable; sw.js and the manifest are not.
        immutable = "/assets/" in self.request.path
        self.set_header("Cache-Control", "public, max-age=31536000, immutable" if immutable
                        else "max-age=3600" if not full.endswith("sw.js") else "no-cache")
        with open(full, "rb") as f:
            self.finish(f.read())

    def _index(self):
        path = os.path.join(self.hub.mainsail, "index.html")
        st = os.stat(path)
        cache = self.hub._index_cache
        if not cache or cache[0] != st.st_mtime:
            with open(path, encoding="utf-8") as f:
                cache = (st.st_mtime, inject_index(f.read()).encode())
            self.hub._index_cache = cache
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.finish(cache[1])


def make_app(hub: Hub) -> tornado.web.Application:
    a = dict(hub=hub)
    return tornado.web.Application([
        (r"/hub/?", HubPage, a),
        (r"/hub/static/(.*)", HubStatic, dict(path=STATIC_DIR, hub=hub)),
        (r"/hub/api/status", StatusApi, a),
        (r"/hub/api/serial", SerialApi, a),
        (r"/hub/api/action", ActionApi, a),
        (r"/hub/api/logs", LogsApi, a),
        (r"/hub/api/backup", BackupApi, a),
        (r"/hub/api/camera", CameraApi, a),
        (r"/webcam/stream", WebcamStream, a),
        (r"/webcam/snapshot", WebcamSnapshot, a),
        (r"/webcam/?", WebcamCompat, a),
        (r"/websocket", WebSocketProxy, a),
        (r"/(?:printer|api|access|machine|server)(?:/.*)?", ProxyHandler, a),
        (r"/(.*)", MainsailHandler, a),
    ], compress_response=False, websocket_max_message_size=64 * 1024 * 1024)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Mainsail + Moonraker proxy with a setup hub")
    p.add_argument("--listen", default=os.environ.get("KLIPPER_WEBUI_LISTEN", "127.0.0.1"),
                   help="address to bind; anything but loopback enables LAN mode")
    p.add_argument("--port", type=int, default=int(os.environ.get("KLIPPER_WEBUI_PORT", "7136")))
    p.add_argument("--allow", default=os.environ.get("KLIPPER_WEBUI_ALLOW", ""),
                   help="extra client networks, comma separated CIDRs")
    p.add_argument("--moonraker", default="http://127.0.0.1:7125")
    p.add_argument("--mainsail-dir", required=True)
    p.add_argument("--data", default="~/printer_data")
    p.add_argument("--services", default="klipper,moonraker")
    p.add_argument("--service-manager", choices=("user", "system", "none"), default="user",
                   help="user: systemctl --user; system: restart through Moonraker's machine API")
    p.add_argument("--max-upload", type=int, default=2 * 1024 ** 3, help="bytes")
    p.add_argument("--no-inhibit", action="store_true", help="do not block sleep while printing")
    p.add_argument("--no-camera", action="store_true", help="do not look for USB cameras")
    p.add_argument("--camera-source", default=None, help=argparse.SUPPRESS)  # tests: lavfi:testsrc
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    args = parse_args(argv)
    hub = Hub(args)
    if not os.path.isfile(os.path.join(hub.mainsail, "index.html")):
        raise SystemExit("Mainsail not found in %s" % hub.mainsail)
    app = make_app(hub)
    app.listen(args.port, args.listen, max_body_size=args.max_upload, xheaders=False)
    log.info("klipper-webui %s on http://%s:%d/ (hub at /hub)", __version__,
             "localhost" if not hub.lan else args.listen, args.port)
    loop = asyncio.get_event_loop()
    if not args.no_inhibit:
        loop.create_task(hub.inhibit_loop())
    if not args.no_camera:
        loop.create_task(hub.camera_loop())
    try:
        loop.run_forever()
    finally:
        loop.run_until_complete(hub.camera.stop())
        if hub.inhibitor and hub.inhibitor.returncode is None:
            hub.inhibitor.terminate()


if __name__ == "__main__":
    main()
