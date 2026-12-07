import argparse
import json

import pytest

from lorawan2mqtt import usb_bridge
from lorawan2mqtt.usb_bridge import Bridge, parse_line, sensor_id


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, json.loads(payload), retain))


@pytest.fixture
def bridge():
    b = Bridge(argparse.Namespace(mqtt_user=None, mqtt_pass=None, port="x",
                                  baud=115200, mqtt_host="h", mqtt_port=1883,
                                  relay="off"))
    b.cli = FakeClient()
    return b


def up(deveui, addr, temp, name=""):
    return "@LNS " + json.dumps({
        "type": "up", "deveui": deveui, "addr": addr, "name": name, "fport": 2,
        "fcnt": 7, "data": "00D7", "rssi": -80, "snr": 9.5, "sf": 7,
        "fields": {"temp": {"v": temp, "u": "°C", "c": "temperature"}}})


def states(b):
    return {t: p for t, p, _ in b.cli.published if t.endswith("/state")}


def test_abp_sensors_no_longer_collide(bridge):
    bridge.handle_line(up("0000000000000000", "01A30001", 20.5))
    bridge.handle_line(up("0000000000000000", "01A30002", 7.25))
    s = states(bridge)
    assert s["lorawan2mqtt/01A30001/state"]["temp"] == 20.5
    assert s["lorawan2mqtt/01A30002/state"]["temp"] == 7.25
    assert "lorawan2mqtt/0000000000000000/state" not in s
    configs = [t for t, _, _ in bridge.cli.published if t.endswith("/config")]
    assert "homeassistant/sensor/l2m_01a30001_temp/config" in configs
    assert "homeassistant/sensor/l2m_01a30002_temp/config" in configs


def test_otaa_sensor_keeps_its_deveui(bridge):
    bridge.handle_line(up("AABBCCDDEEFF0011", "01A30003", 21.0, name="cellar"))
    assert "lorawan2mqtt/AABBCCDDEEFF0011/state" in states(bridge)


def test_marker_anywhere_in_the_line(bridge):
    line = "\x1b[0;32mawaro> \x1b[0m" + up("AABBCCDDEEFF0011", "01A30003", 22.0)
    bridge.handle_line(line)
    assert states(bridge)["lorawan2mqtt/AABBCCDDEEFF0011/state"]["temp"] == 22.0


@pytest.mark.parametrize("line", [
    "I (1234) lns: rx",                       # no marker
    "@LNS {\"type\":\"up\",\"deveui\":",      # cut line
    "@LNS not json",
    "@LNS [1, 2]",                            # JSON but not an event
])
def test_bad_lines_are_skipped(bridge, line):
    bridge.handle_line(line)
    assert bridge.cli.published == []


def test_parse_line_tolerates_trailing_noise():
    assert parse_line('@LNS {"type":"join"}\x1b[0m')["type"] == "join"


def test_sensor_id():
    assert sensor_id({"deveui": "AABBCCDDEEFF0011", "addr": "01"}) == "AABBCCDDEEFF0011"
    assert sensor_id({"deveui": "0000000000000000", "addr": "01A30001"}) == "01A30001"
    assert sensor_id({"addr": "01A30001"}) == "01A30001"
    assert sensor_id({}) == ""


def test_sensor_without_any_id_is_ignored(bridge):
    bridge.handle_line(up("0000000000000000", "", 1.0))
    assert bridge.cli.published == []


def test_prefix_constant_unchanged():
    assert usb_bridge.PREFIX == "@LNS "


# ---- opening the port: RTS low before DTR, never the reset state -------------

class RecordingPort:
    """Records the line changes as a POSIX tty would see them: the kernel
    raises DTR and RTS at open, then pyserial updates DTR unless dsrdtr is
    set, then RTS (serialposix.Serial.open)."""

    def __init__(self):
        self.events = []
        self.lines = {"dtr": False, "rts": False}
        self.is_open = False
        self._dtr = self._rts = True
        self.dsrdtr = False
        self.exclusive = None

    def _set(self, name, value):
        setattr(self, "_" + name, value)
        if self.is_open:
            self.lines[name] = value
            self.events.append(dict(self.lines))

    dtr = property(lambda s: s._dtr, lambda s, v: s._set("dtr", v))
    rts = property(lambda s: s._rts, lambda s, v: s._set("rts", v))

    def open(self):
        self.is_open = True
        self.lines = {"dtr": True, "rts": True}            # raised by the kernel
        self.events.append(dict(self.lines))
        if not self.dsrdtr:
            self.lines["dtr"] = self._dtr
            self.events.append(dict(self.lines))
        self.lines["rts"] = self._rts
        self.events.append(dict(self.lines))


@pytest.mark.parametrize("osname,port,reset_seen", [("posix", "/dev/ttyACM0", False),
                                                    ("nt", "COM7", None)])
def test_open_port_never_goes_through_the_reset_state(monkeypatch, osname, port, reset_seen):
    rec = RecordingPort()
    monkeypatch.setattr(usb_bridge.serial, "serial_for_url", lambda p, do_not_open: rec)
    monkeypatch.setattr(usb_bridge.os, "name", osname)
    s = usb_bridge.open_port(port, 115200)
    assert s is rec and rec.is_open and rec.lines == {"dtr": False, "rts": False}
    if osname == "posix":
        # DTR low while RTS high = ESP32 reset: must never happen.
        assert {"dtr": False, "rts": True} not in rec.events
        assert rec.dsrdtr is False
        assert rec.exclusive is True        # a second program cannot open it
    else:
        assert rec.exclusive is None        # Windows ports are exclusive anyway


# ---- MQTT password: environment or file, not the command line ----------------

def parse(argv, monkeypatch, env=None):
    captured = {}

    def fake_bridge(args):
        captured["args"] = args
        return _NoRun()
    monkeypatch.setattr(usb_bridge, "Bridge", fake_bridge)
    monkeypatch.delenv(usb_bridge.PASS_ENV, raising=False)
    if env:
        monkeypatch.setenv(usb_bridge.PASS_ENV, env)
    usb_bridge.main(argv)
    return captured["args"]


class _NoRun:
    def run(self):
        pass


def test_password_from_environment(monkeypatch):
    args = parse(["--port", "/dev/ttyACM0", "--mqtt-user", "ha"], monkeypatch, env="s3cret")
    assert args.mqtt_pass == "s3cret" and args.mqtt_user == "ha"


def test_password_from_file(monkeypatch, tmp_path):
    f = tmp_path / "pw"
    f.write_text("fromfile\n", encoding="utf-8")
    args = parse(["--port", "x", "--mqtt-pass-file", str(f)], monkeypatch, env="ignored")
    assert args.mqtt_pass == "fromfile"


def test_password_on_command_line_still_accepted(monkeypatch):
    assert parse(["--port", "x", "--mqtt-pass", "cli"], monkeypatch).mqtt_pass == "cli"
    assert parse(["--port", "x"], monkeypatch).mqtt_pass is None


def test_addon_passes_no_password_on_the_command_line():
    import pathlib
    run_sh = (pathlib.Path(__file__).parent.parent / "addon" / "run.sh").read_text()
    assert "--mqtt-pass" not in run_sh and "export LORAWAN2MQTT_MQTT_PASS" in run_sh
    docker = (pathlib.Path(__file__).parent.parent / "addon" / "Dockerfile").read_text()
    assert "../" not in docker.split("COPY", 1)[1]           # stays in the build context


def test_password_file_with_bom(monkeypatch, tmp_path):
    f = tmp_path / "pw"
    f.write_bytes(bytes([0xEF, 0xBB, 0xBF]) + b"s3cret" + bytes([13, 10]))   # saved on Windows
    assert parse(["--port", "x", "--mqtt-pass-file", str(f)], monkeypatch).mqtt_pass == "s3cret"


# ---- clean stop ---------------------------------------------------------------

class _Info:
    def wait_for_publish(self, timeout=None):
        return True


class StopClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.calls = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))
        return _Info()

    def disconnect(self):
        self.calls.append("disconnect")

    def loop_stop(self):
        self.calls.append("loop_stop")


def test_stop_says_offline_and_disconnects(bridge):
    bridge.cli = StopClient()
    bridge.stop()
    assert bridge.cli.published == [("lorawan2mqtt/bridge/status", "offline", True)]
    assert bridge.cli.calls == ["disconnect", "loop_stop"]


def test_sigterm_ends_the_run_cleanly(bridge, monkeypatch):
    """SIGTERM raises SystemExit inside the read loop; the port is closed and
    the bridge says offline before leaving."""
    bridge.cli = StopClient()
    monkeypatch.setattr(bridge, "connect_mqtt", lambda: None)

    class Port:
        closed = False

        def read(self, n):
            usb_bridge._on_sigterm(15, None)

        def close(self):
            Port.closed = True
    monkeypatch.setattr(usb_bridge, "open_port", lambda port, baud, **k: Port())
    with pytest.raises(SystemExit):
        bridge.run()
    assert ("lorawan2mqtt/bridge/status", "offline", True) in bridge.cli.published


def test_main_installs_the_sigterm_handler(monkeypatch):
    import signal
    parse(["--port", "x"], monkeypatch)
    assert signal.getsignal(signal.SIGTERM) is usb_bridge._on_sigterm
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


def test_serial_error_closes_the_port_before_reopening(bridge, monkeypatch):
    monkeypatch.setattr(bridge, "connect_mqtt", lambda: None)
    monkeypatch.setattr(usb_bridge.time, "sleep", lambda s: usb_bridge._on_sigterm(15, None))
    bridge.cli = StopClient()
    closed = []

    class Port:
        def read(self, n):
            raise usb_bridge.serial.SerialException("device disconnected")

        def close(self):
            closed.append(True)
    monkeypatch.setattr(usb_bridge, "open_port", lambda port, baud, **k: Port())
    with pytest.raises(SystemExit):
        bridge.run()
    assert closed == [True]
