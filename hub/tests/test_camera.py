import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import camera as cam  # noqa: E402
import klipper_webui_hub as hub  # noqa: E402


def jpeg(tag: bytes) -> bytes:
    return cam.SOI + b"\xff\xe0" + tag + cam.EOI


# ---------- frame splitter ----------
def test_split_whole_frames():
    a, b = jpeg(b"one"), jpeg(b"two")
    assert cam.FrameSplitter().feed(a + b) == [a, b]


def test_split_across_chunks_and_garbage():
    a, b = jpeg(b"alpha" * 50), jpeg(b"beta")
    stream = b"junk" + a + b"\x00\x01" + b
    sp = cam.FrameSplitter()
    out = []
    for i in range(0, len(stream), 7):  # 7-byte chunks split markers too
        out += sp.feed(stream[i:i + 7])
    assert out == [a, b]


def test_split_marker_split_at_chunk_edge():
    a = jpeg(b"x")
    sp = cam.FrameSplitter()
    assert sp.feed(b"zz\xff") == []
    assert sp.feed(a[1:]) == [a]


def test_split_drops_oversized_garbage(monkeypatch):
    monkeypatch.setattr(cam, "MAX_FRAME", 100)
    sp = cam.FrameSplitter()
    sp.feed(cam.SOI + b"a" * 200)
    assert len(sp.buf) == 0
    f = jpeg(b"ok")
    assert sp.feed(f) == [f]


# ---------- device discovery ----------
def _fake_tree(tmp_path, nodes, byid=None):
    dev, sysd = tmp_path / "dev", tmp_path / "sys"
    (dev / "v4l" / "by-id").mkdir(parents=True)
    for node, (name, index) in nodes.items():
        (dev / node).write_text("")
        (sysd / node).mkdir(parents=True)
        (sysd / node / "name").write_text(name + "\n")
        (sysd / node / "index").write_text(str(index) + "\n")
    for link, node in (byid or {}).items():
        os.symlink(dev / node, dev / "v4l" / "by-id" / link)
    return str(dev), str(sysd)


def test_list_cameras_skips_metadata_nodes(tmp_path):
    dev, sysd = _fake_tree(tmp_path, {
        "video0": ("HD Webcam", 0), "video1": ("HD Webcam", 1),
        "video2": ("Logitech C920", 0), "video10": ("Other", 0),
    })
    cams = cam.list_cameras(dev, sysd)
    assert [c["node"] for c in cams] == ["video0", "video2", "video10"]
    assert cams[1]["name"] == "Logitech C920"


def test_list_cameras_prefers_by_id(tmp_path):
    dev, sysd = _fake_tree(tmp_path, {"video0": ("C920", 0), "video1": ("C920", 1)},
                           byid={"usb-046d_C920-video-index0": "video0"})
    cams = cam.list_cameras(dev, sysd)
    assert len(cams) == 1
    assert cams[0]["path"].endswith("usb-046d_C920-video-index0")
    assert cams[0]["node"] == "video0"


def test_list_cameras_none(tmp_path):
    dev, sysd = _fake_tree(tmp_path, {})
    assert cam.list_cameras(dev, sysd) == []


# ---------- settings ----------
def test_settings_defaults_and_validation(tmp_path):
    p = str(tmp_path / "c.json")
    assert cam.load_settings(p) == cam.DEFAULTS
    s = cam.save_settings(p, {"enabled": "off", "resolution": "640x480", "fps": 10,
                              "rotate": 90, "flip": True, "device": "/dev/video2"})
    assert cam.load_settings(p) == s
    assert s["rotate"] == 90 and s["enabled"] == "off"
    bad = cam.clean_settings({"enabled": "maybe", "resolution": "big; rm -rf",
                              "fps": 999, "rotate": 45, "device": "/etc/passwd"})
    assert bad == cam.DEFAULTS
    assert cam.clean_settings({"device": "/dev/../etc/x"})["device"] is None
    assert cam.clean_settings({"device": "/dev/video0 -f"})["device"] is None


def test_settings_corrupt_file(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("[1, 2")
    assert cam.load_settings(str(p)) == cam.DEFAULTS


def test_pick_device():
    cams = [{"path": "/dev/a"}, {"path": "/dev/b"}]
    assert cam.pick_device(dict(cam.DEFAULTS), cams) == "/dev/a"
    assert cam.pick_device(dict(cam.DEFAULTS, device="/dev/b"), cams) == "/dev/b"
    assert cam.pick_device(dict(cam.DEFAULTS, device="/dev/gone"), cams) == "/dev/a"
    assert cam.pick_device(dict(cam.DEFAULTS, enabled="off"), cams) is None
    assert cam.pick_device(dict(cam.DEFAULTS), []) is None


def test_ffmpeg_cmd():
    c = cam.ffmpeg_cmd("ffmpeg", "/dev/video0", "1280x720", 15, False)
    assert c[c.index("-input_format") + 1] == "mjpeg" and "copy" in c
    assert c[c.index("-i") + 1] == "/dev/video0"
    t = cam.ffmpeg_cmd("ffmpeg", "/dev/video0", "640x480", 10, True)
    assert "-input_format" not in t and "mjpeg" in t
    lav = cam.ffmpeg_cmd("ffmpeg", "lavfi:testsrc", "320x240", 5, False)
    assert lav[lav.index("-i") + 1] == "testsrc=size=320x240:rate=5"


# ---------- routing ----------
def test_webcam_routes_before_mainsail(tmp_path):
    args = argparse.Namespace(
        data=str(tmp_path), mainsail_dir=str(tmp_path), moonraker="http://127.0.0.1:1",
        services="", listen="127.0.0.1", allow="", service_manager="none",
        camera_source=None)
    app = hub.make_app(hub.Hub(args))
    names = {}
    for path in ("/webcam/stream", "/webcam/snapshot", "/webcam/", "/hub/api/camera", "/webcams"):
        for rule in app.default_router.rules[0].target.rules:
            m = rule.matcher.match(type("R", (), {"path": path})())
            if m is not None:
                names[path] = rule.target.__name__
                break
    assert names["/webcam/stream"] == "WebcamStream"
    assert names["/webcam/snapshot"] == "WebcamSnapshot"
    assert names["/webcam/"] == "WebcamCompat"
    assert names["/hub/api/camera"] == "CameraApi"
    assert names["/webcams"] == "MainsailHandler"


def test_only_proxy_streams_request_bodies():
    # a misplaced @stream_request_body breaks JSON POSTs with NotImplementedError
    assert hub.ProxyHandler._stream_request_body
    for h in (hub.CameraApi, hub.SerialApi, hub.ActionApi):
        assert not getattr(h, "_stream_request_body", False)
