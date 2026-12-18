import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import klipper_webui_hub as hub  # noqa: E402

CFG = os.path.join(os.path.dirname(__file__), "..", "..", "configs", "printer.cfg")


@pytest.mark.parametrize("path,expected", [
    ("/websocket", True), ("/websocket?token=x", True), ("/printer/info", True),
    ("/server/files/upload", True), ("/machine/system_info", True), ("/access/oneshot_token", True),
    ("/api/version", True), ("/server", True),
    ("/", False), ("/printers", False), ("/serverless", False), ("/hub", False),
    ("/assets/index.js", False), ("/dashboard", False),
])
def test_api_routing(path, expected):
    assert hub.is_api_path(path) is expected


def test_safe_join(tmp_path):
    root = str(tmp_path)
    assert hub.safe_join(root, "/index.html") == os.path.join(root, "index.html")
    assert hub.safe_join(root, "/../etc/passwd") is None
    assert hub.safe_join(root, "/a/../../x") is None
    assert hub.safe_join(root, "/") == os.path.realpath(root)


def test_inject_index_once():
    html = "<html><head><title>x</title></head><body><div id=app></div></body></html>"
    out = hub.inject_index(html)
    assert hub.INJECT_HEAD in out and hub.INJECT_BODY in out
    assert out.index(hub.INJECT_HEAD) < out.index("</head>")
    assert hub.inject_index(out) == out


def test_read_serial_from_real_config():
    with open(CFG) as f:
        assert hub.read_mcu_serial(f.read()) == "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"


def test_set_serial_changes_only_that_line():
    with open(CFG) as f:
        old = f.read()
    new = hub.set_mcu_serial(old, "/dev/ttyACM0")
    a, b = old.splitlines(), new.splitlines()
    assert len(a) == len(b)
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    assert diff == [("serial: /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "serial: /dev/ttyACM0")]
    # SAVE_CONFIG block (PID values) untouched
    assert old.split(hub.SAVE_CONFIG_MARK)[1] == new.split(hub.SAVE_CONFIG_MARK)[1]
    assert new.endswith("\n") == old.endswith("\n")


def test_set_serial_ignores_other_sections_and_save_config():
    cfg = ("[mcu extra]\nserial: /dev/other\n\n[mcu]\nbaud: 250000\n\n[printer]\nkinematics: none\n"
           "#*# <---------------------- SAVE_CONFIG ---------------------->\n#*# [mcu]\n#*# serial = /dev/x\n")
    new = hub.set_mcu_serial(cfg, "/dev/ttyUSB0")
    assert "[mcu]\nserial: /dev/ttyUSB0\nbaud: 250000" in new
    assert "serial: /dev/other" in new
    assert "#*# serial = /dev/x" in new


def test_set_serial_keeps_inline_comment_and_equals():
    cfg = "[mcu]\nserial = /dev/old   # front port\n"
    assert hub.set_mcu_serial(cfg, "/dev/new") == "[mcu]\nserial = /dev/new   # front port\n"


def test_set_serial_adds_missing_section():
    cfg = "[printer]\nkinematics: none\n"
    new = hub.set_mcu_serial(cfg, "/dev/ttyUSB0")
    assert hub.read_mcu_serial(new) == "/dev/ttyUSB0"


@pytest.mark.parametrize("bad", ["", "ttyUSB0", "/etc/passwd", "/dev/x\n[evil]", "/dev/x # y"])
def test_set_serial_rejects_bad_paths(bad):
    with pytest.raises(ValueError):
        hub.set_mcu_serial("[mcu]\nserial: /dev/a\n", bad)


@pytest.mark.parametrize("host,lan,ok", [
    ("localhost:7136", False, True), ("127.0.0.1:7136", False, True), ("[::1]:7136", False, True),
    ("evil.example:7136", False, False), ("evil.example", True, True),
])
def test_host_guard(host, lan, ok):
    assert hub.host_allowed(host, lan) is ok


def test_client_guard():
    assert hub.client_allowed("127.0.0.1", hub.LOOPBACK_NETS)
    assert hub.client_allowed("::ffff:127.0.0.1", hub.LOOPBACK_NETS)
    assert not hub.client_allowed("192.168.1.5", hub.LOOPBACK_NETS)
    assert hub.client_allowed("192.168.1.5", hub.PRIVATE_NETS)
    assert not hub.client_allowed("8.8.8.8", hub.PRIVATE_NETS)


def test_tail_file(tmp_path):
    p = tmp_path / "x.log"
    p.write_text("\n".join(str(i) for i in range(1000)))
    assert hub.tail_file(str(p), 3) == "997\n998\n999"
    assert hub.tail_file(str(tmp_path / "missing")) == ""
