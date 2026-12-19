"""USB camera support for the klipper-webui hub.

Finds V4L2 capture devices, runs ffmpeg only while someone is watching, splits
its MJPEG output into JPEG frames and fans the newest frame out to every viewer.
No ustreamer or crowsnest needed; ffmpeg is packaged on every distro.
"""
from __future__ import annotations

import asyncio
import glob
import grp
import json
import logging
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional

log = logging.getLogger("klipper-webui.camera")

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"
MAX_FRAME = 8 * 1024 * 1024

DEFAULTS: Dict[str, Any] = {
    "enabled": "auto",      # auto: on whenever a camera is plugged in; off: never
    "device": None,         # None: first camera found
    "resolution": "1280x720",
    "fps": 15,
    "rotate": 0,            # applied by the browser / Mainsail, costs no CPU
    "flip": False,          # mirror horizontally
}
RES_RE = re.compile(r"^(\d{2,4})x(\d{2,4})$")


# --------------------------------------------------------------------------
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------
class FrameSplitter:
    """Turns an MJPEG byte stream into whole JPEG frames."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, chunk: bytes) -> List[bytes]:
        self.buf += chunk
        frames: List[bytes] = []
        while True:
            start = self.buf.find(SOI)
            if start < 0:
                # keep a trailing 0xFF in case SOI is split across chunks
                del self.buf[:max(0, len(self.buf) - 1)]
                break
            end = self.buf.find(EOI, start + 2)
            if end < 0:
                if start:
                    del self.buf[:start]
                if len(self.buf) > MAX_FRAME:  # garbage, start over
                    self.buf.clear()
                break
            frames.append(bytes(self.buf[start:end + 2]))
            del self.buf[:end + 2]
        return frames


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def list_cameras(dev_root: str = "/dev", sys_root: str = "/sys/class/video4linux") -> List[Dict[str, Any]]:
    """Video capture devices, one entry per physical camera.

    Prefers the stable /dev/v4l/by-id/*-video-index0 links. Falls back to
    /dev/videoN nodes whose sysfs index is 0 (index 1+ are metadata nodes).
    """
    cams: List[Dict[str, Any]] = []
    seen = set()
    for link in sorted(glob.glob(os.path.join(dev_root, "v4l", "by-id", "*-video-index0"))):
        target = os.path.realpath(link)
        node = os.path.basename(target)
        seen.add(node)
        cams.append(_cam_entry(link, target, node, sys_root))
    for node_path in sorted(glob.glob(os.path.join(dev_root, "video*")),
                            key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
        node = os.path.basename(node_path)
        if not re.match(r"^video\d+$", node) or node in seen:
            continue
        idx = _read(os.path.join(sys_root, node, "index"))
        if idx not in ("", "0"):
            continue
        cams.append(_cam_entry(node_path, node_path, node, sys_root))
    return cams


def _cam_entry(path: str, target: str, node: str, sys_root: str) -> Dict[str, Any]:
    name = _read(os.path.join(sys_root, node, "name")) or node
    try:
        group = grp.getgrgid(os.stat(target).st_gid).gr_name
    except (OSError, KeyError):
        group = "video"
    return {"path": path, "node": node, "name": name, "group": group,
            "access": os.access(target, os.R_OK | os.W_OK)}


def clean_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Merge raw settings over the defaults, dropping anything invalid."""
    s = dict(DEFAULTS)
    if raw.get("enabled") in ("auto", "off"):
        s["enabled"] = raw["enabled"]
    dev = raw.get("device")
    if dev is None or (isinstance(dev, str) and dev.startswith("/dev/")
                       and ".." not in dev and not re.search(r"[\s\x00-\x1f]", dev)):
        s["device"] = dev
    res = raw.get("resolution")
    if isinstance(res, str):
        m = RES_RE.match(res)
        if m and 16 <= int(m.group(1)) <= 4096 and 16 <= int(m.group(2)) <= 4096:
            s["resolution"] = res
    try:
        fps = int(raw.get("fps", s["fps"]))
        if 1 <= fps <= 60:
            s["fps"] = fps
    except (TypeError, ValueError):
        pass
    try:
        rot = int(raw.get("rotate", 0))
        if rot in (0, 90, 180, 270):
            s["rotate"] = rot
    except (TypeError, ValueError):
        pass
    s["flip"] = bool(raw.get("flip", False))
    return s


def load_settings(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    return clean_settings(raw)


def save_settings(path: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    s = clean_settings(settings)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return s


def pick_device(settings: Dict[str, Any], cams: List[Dict[str, Any]]) -> Optional[str]:
    """The device to stream, or None when off or nothing is plugged in."""
    if settings.get("enabled") == "off" or not cams:
        return None
    want = settings.get("device")
    if want:
        for c in cams:
            if c["path"] == want or os.path.realpath(c["path"]) == os.path.realpath(want):
                return c["path"]
    return cams[0]["path"]


def ffmpeg_cmd(ffmpeg: str, source: str, resolution: str, fps: int, transcode: bool) -> List[str]:
    """ffmpeg argv producing MJPEG on stdout.

    source "lavfi:<graph>" is a synthetic test source (used by tests); anything
    else is a V4L2 device. Without transcode the camera's own MJPEG is passed
    through (near-zero CPU); with it, raw frames are encoded to JPEG.
    """
    base = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if source.startswith("lavfi:"):
        graph = source[6:] or "testsrc"
        if "=" not in graph:
            graph += "=size=%s:rate=%d" % (resolution, fps)
        return base + ["-re", "-f", "lavfi", "-i", graph,
                       "-c:v", "mjpeg", "-q:v", "6", "-f", "mjpeg", "-"]
    inp = ["-f", "v4l2", "-video_size", resolution, "-framerate", str(fps)]
    if transcode:
        return base + inp + ["-i", source, "-c:v", "mjpeg", "-q:v", "6",
                             "-pix_fmt", "yuvj422p", "-f", "mjpeg", "-"]
    return base + inp + ["-input_format", "mjpeg", "-i", source,
                         "-c:v", "copy", "-bsf:v", "mjpeg2jpeg", "-f", "mjpeg", "-"]


# --------------------------------------------------------------------------
# Streaming
# --------------------------------------------------------------------------
class CameraStream:
    """One ffmpeg process shared by all viewers; started on demand."""

    IDLE_STOP = 10.0     # seconds without viewers before ffmpeg stops

    def __init__(self, ffmpeg: Optional[str] = None) -> None:
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg")
        self.source: Optional[str] = None
        self.resolution = DEFAULTS["resolution"]
        self.fps = DEFAULTS["fps"]
        self.viewers = 0
        self.last_use = 0.0
        self.frame: Optional[bytes] = None
        self.frame_time = 0.0
        self.error: Optional[str] = None
        self._new = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._prev_task: Optional[asyncio.Task] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._transcode: Dict[str, bool] = {}

    # ----- configuration
    def configure(self, source: Optional[str], resolution: str, fps: int) -> None:
        changed = (source, resolution, fps) != (self.source, self.resolution, self.fps)
        self.source, self.resolution, self.fps = source, resolution, fps
        if changed:
            self.frame = None
            self.error = None
            self._restart()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    # ----- viewers
    def attach(self) -> None:
        self.viewers += 1
        self.touch()

    def detach(self) -> None:
        self.viewers = max(0, self.viewers - 1)
        self.last_use = time.monotonic()

    def touch(self) -> None:
        self.last_use = time.monotonic()
        if self.source and self.ffmpeg and (self._task is None or self._task.done()):
            self._task = asyncio.ensure_future(self._supervise())

    async def next_frame(self, timeout: float = 5.0) -> Optional[bytes]:
        ev = self._new
        try:
            await asyncio.wait_for(ev.wait(), timeout)
        except asyncio.TimeoutError:
            return None
        return self.frame

    async def snapshot(self, timeout: float = 6.0) -> Optional[bytes]:
        self.touch()
        if self.frame is not None and time.monotonic() - self.frame_time < 2.0:
            return self.frame
        return await self.next_frame(timeout)

    # ----- process control
    def _restart(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            self._prev_task = self._task
        self._task = None
        if self.source and (self.viewers or time.monotonic() - self.last_use < self.IDLE_STOP):
            self.touch()

    def _idle(self) -> bool:
        return self.viewers == 0 and time.monotonic() - self.last_use > self.IDLE_STOP

    async def stop(self) -> None:
        for t in (self._task, self._prev_task):
            if t is not None and not t.done():
                t.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(t), 5)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass

    @staticmethod
    async def _kill(p: Optional[asyncio.subprocess.Process]) -> None:
        if p is not None and p.returncode is None:
            try:
                p.terminate()
                await asyncio.wait_for(p.wait(), 3)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    p.kill()
                except ProcessLookupError:
                    pass

    async def _supervise(self) -> None:
        backoff = 1.0
        prev, self._prev_task = self._prev_task, None
        if prev is not None and not prev.done():
            # the old ffmpeg must release the device before a new one opens it
            await asyncio.wait([prev], timeout=5)
        try:
            while self.source and not self._idle():
                src = self.source
                transcode = self._transcode.get(src, False)
                started = time.monotonic()
                got = await self._run_once(src, transcode)
                if self._idle() or src != self.source:
                    break
                if not got and not transcode and not src.startswith("lavfi:") \
                        and time.monotonic() - started < 5:
                    log.info("camera %s: no MJPEG passthrough, encoding instead", src)
                    self._transcode[src] = True
                    continue
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 15)
        except asyncio.CancelledError:
            pass

    async def _run_once(self, src: str, transcode: bool) -> bool:
        assert self.ffmpeg
        cmd = ffmpeg_cmd(self.ffmpeg, src, self.resolution, self.fps, transcode)
        log.info("camera start: %s", " ".join(cmd))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            self.error = str(e)
            return False
        self._proc = proc
        assert proc.stdout is not None and proc.stderr is not None
        err_task = asyncio.ensure_future(proc.stderr.read(64 * 1024))
        split = FrameSplitter()
        got = False
        try:
            while True:
                if self._idle():
                    break
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(256 * 1024), 3)
                except asyncio.TimeoutError:
                    continue
                if not chunk:
                    break
                for fr in split.feed(chunk):
                    got = True
                    self.error = None
                    self.frame = fr
                    self.frame_time = time.monotonic()
                    ev, self._new = self._new, asyncio.Event()
                    ev.set()
        finally:
            await self._kill(proc)
            if self._proc is proc:
                self._proc = None
            try:
                err = (await asyncio.wait_for(err_task, 2)).decode("utf-8", "replace").strip()
            except (asyncio.TimeoutError, asyncio.CancelledError):
                err = ""
            if err and not got:
                self.error = err.splitlines()[-1][:300]
                log.warning("camera %s: %s", src, err[-500:])
            log.info("camera stop: %s", src)
        return got

    def status(self) -> Dict[str, Any]:
        return {"running": self.running, "viewers": self.viewers, "error": self.error,
                "transcoding": bool(self.source and self._transcode.get(self.source)),
                "has_frame": self.frame is not None}
