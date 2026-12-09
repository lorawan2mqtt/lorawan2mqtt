"""Command relay of the bridge: policy, framing, and the bridge loop against a
fake console that interleaves @LNS events with the @API answers."""
import argparse
import json
import logging

import pytest

from lorawan2mqtt import relay as rl
from lorawan2mqtt import usb_bridge
from lorawan2mqtt.usb_bridge import Bridge

APPKEY = "00112233445566778899AABBCCDDEEFF"


# ---- policy and framing ---------------------------------------------------------

@pytest.mark.parametrize("method,target", [
    ("GET", "/status"), ("GET", "/config.json"), ("GET", "/fw"),
    ("GET", "/lns/api"), ("GET", "/lns/api?pn=5"),
    ("GET", "/lns/api?action=add_otaa&deveui=AABB&appkey=x"),
    ("GET", "/lns/api?action=downlink&id=s&fport=1&data=01"),
    ("GET", "/lns/api?action=usb&v=on"),
])
def test_lns_mode_lets_through(method, target):
    assert rl.refused_by_mode(method, target, "lns") is None


@pytest.mark.parametrize("method,target,words", [
    ("POST", "/resp", "--relay all"), ("POST", "/reboot", "--relay all"),
    ("GET", "/fw?action=install&v=3.7.0", "--relay all"),
    ("GET", "/fw?action=cfg&auto=0", "--relay all"),
    ("GET", "/wifi_scan", "--relay all"), ("POST", "/identify", "--relay all"),
    ("GET", "/lns/api?action=usb&v=off", "blind the bridge"),
])
def test_lns_mode_refuses_system_routes(method, target, words):
    assert words in rl.refused_by_mode(method, target, "lns")
    assert rl.refused_by_mode(method, target, "all") is None
    assert "off" in rl.refused_by_mode("GET", "/status", "off")


def test_build_encodes_query_and_body():
    m, t, b = rl.build({"path": "/lns/api", "query": {"action": "codec_set", "model": "My T",
                                                      "spec": "t:i16@0+2#°C"}}, "lns")
    assert (m, b) == ("GET", None)
    assert t == "/lns/api?action=codec_set&model=My+T&spec=t:i16@0%2B2%23%C2%B0C"
    m, t, b = rl.build({"method": "POST", "path": "/resp",
                        "body": {"wifi_ssid": "A B"}}, "all")
    assert (m, t, b) == ("POST", "/resp", "wifi_ssid=A+B")


@pytest.mark.parametrize("req,code", [
    ("text", 400), ({"path": "status"}, 400), ({"method": "PUT", "path": "/status"}, 400),
    ({"path": "/lns/api?name=a b"}, 400), ({"path": "/status", "body": "x"}, 400),
    ({"method": "POST", "path": "/reboot"}, 403),
])
def test_build_refuses(req, code):
    with pytest.raises(rl.RelayError) as e:
        rl.build(req, "lns")
    assert e.value.code == code


def test_request_line_limit():
    head = "api abcdef GET /lns/api?x="
    assert rl.request_line("abcdef", "GET", "/lns/api?x=" + "a" * (1023 - len(head)))
    with pytest.raises(rl.RelayError) as e:
        rl.request_line("abcdef", "GET", "/lns/api?x=" + "a" * (1024 - len(head)))
    assert e.value.code == 414


def test_parse_answer():
    assert rl.parse_answer('awaro> @API ab12 200 {"a":1}', "ab12") == (200, {"a": 1})
    assert rl.parse_answer("@API - 400 {\"err\":\"bad id\"}", "ab12") == (400, {"err": "bad id"})
    assert rl.parse_answer("@API ab12 200 ", "ab12") == (200, "")
    assert rl.parse_answer("@API ab123 200 {}", "ab12") is None


def test_summary_never_shows_values():
    out = rl.summary("GET", "/lns/api?action=add_otaa&deveui=AABB&appkey=" + APPKEY)
    assert out == "GET /lns/api action=add_otaa"


# ---- the bridge loop ----------------------------------------------------------------

class Console:
    """Serial console of a box: echo, @LNS events around the answers, `api`
    answered (usbapi) or rejected (older firmware), or silent."""

    def __init__(self, usbapi=True, silent=False):
        self.usbapi, self.silent = usbapi, silent
        self.out = bytearray()
        self.inbuf = b""
        self.lines = []
        self.fcnt = 0

    @property
    def in_waiting(self):
        return len(self.out)

    def read(self, n):
        data = bytes(self.out[:n])
        del self.out[:n]
        return data

    def write(self, data):
        self.inbuf += data
        while b"\r" in self.inbuf:
            raw, self.inbuf = self.inbuf.split(b"\r", 1)
            self.command(raw.decode())
        return len(data)

    def event(self):
        self.fcnt += 1
        self.out += ('@LNS {"type":"up","deveui":"AABBCCDDEEFF0011","name":"cellar-probe",'
                     '"addr":"01EC0002","fport":2,"fcnt":%d,"data":"CBF6","rssi":-60,'
                     '"snr":9.0,"sf":7,"fields":{"temp":{"v":21.5,"u":"°C",'
                     '"c":"temperature"}}}\r\n' % self.fcnt).encode()

    def command(self, line):
        if self.silent or not line.strip():
            return
        self.lines.append(line)
        self.out += (line + "\r\n").encode()                       # echo
        self.event()                                                # an uplink meanwhile
        if not line.startswith("api "):
            return
        if not self.usbapi:
            self.out += b"Unrecognized command\n"
            return
        rid, method, target = line.split(" ")[1:4]
        if target == "/status":
            body = {"sys": {"fw": "3.6.99.2", "hw": "awaro_ltmp", "product": "Awaro LT",
                            "usbapi": 1}, "lns": {"devices": 1}}
        else:
            body = {"mode": "local", "target": target}
        self.out += ("\x1b[0;32mawaro> \x1b[0m@API %s 200 %s\r\n"
                     % (rid, json.dumps(body))).encode()
        self.event()


class Client:
    def __init__(self):
        self.published = []
        self.subscribed = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, json.loads(payload) if payload[:1] in "{[" else payload,
                               retain))

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)


class Msg:
    def __init__(self, obj):
        self.payload = (obj if isinstance(obj, str) else json.dumps(obj)).encode()


def make_bridge(mode="lns"):
    b = Bridge(argparse.Namespace(mqtt_user=None, mqtt_pass=None, port="/dev/ttyACM0",
                                  baud=115200, mqtt_host="h", mqtt_port=1883, relay=mode))
    b.cli = Client()
    return b


def run_until(bridge, console, cond, steps=200):
    buf = b""
    for _ in range(steps):
        buf = bridge.pump(console, buf)
        if cond():
            return
    raise AssertionError("condition not reached")


def responses(b):
    return [p for t, p, r in b.cli.published if t == "lorawan2mqtt/bridge/response/api"]


def states(b):
    return [p for t, p, r in b.cli.published if t.endswith("/state")]


def test_probe_publishes_box_info():
    b, c = make_bridge(), Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    info = [p for t, p, r in b.cli.published if t == "lorawan2mqtt/bridge/info" and r]
    assert info[-1]["box"] == {"usbapi": True, "fw": "3.6.99.2", "hw": "awaro_ltmp",
                               "product": "Awaro LT", "sensors": 1}
    assert info[-1]["relay"] == "lns"


def test_request_relayed_and_no_event_lost():
    b, c = make_bridge(), Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    for i in range(5):
        b._on_message(None, None, Msg({"transaction": "t%d" % i, "path": "/lns/api",
                                       "query": {"pn": i + 1}}))
    run_until(b, c, lambda: len(responses(b)) == 5)
    assert [r["transaction"] for r in responses(b)] == ["t0", "t1", "t2", "t3", "t4"]
    assert all(r["status"] == "ok" and r["code"] == 200 for r in responses(b))
    assert responses(b)[2]["data"]["target"] == "/lns/api?pn=3"
    # every uplink the console printed around the answers reached MQTT
    assert [s["fcnt"] for s in states(b)] == list(range(1, c.fcnt + 1))


def test_system_route_refused_without_touching_the_box():
    b, c = make_bridge(), Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    sent = len(c.lines)
    b._on_message(None, None, Msg({"transaction": "x", "method": "POST", "path": "/reboot"}))
    for _ in range(20):
        b.pump(c, b"")
    assert len(c.lines) == sent
    assert responses(b)[-1]["code"] == 403 and "--relay all" in responses(b)[-1]["error"]


def test_relay_all_lets_reboot_through():
    b, c = make_bridge("all"), Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    b._on_message(None, None, Msg({"transaction": "r", "method": "POST", "path": "/reboot"}))
    run_until(b, c, lambda: responses(b))
    assert c.lines[-1].endswith(" POST /reboot")


def test_older_firmware_answers_501():
    b, c = make_bridge(), Console(usbapi=False)
    run_until(b, c, lambda: b.box.get("usbapi") is False)
    b._on_message(None, None, Msg({"transaction": "t", "path": "/status"}))
    assert responses(b)[-1]["code"] == 501 and "USB API" in responses(b)[-1]["error"]
    assert states(b)                                  # the stream still flows


def test_silent_box_times_out(monkeypatch):
    b, c = make_bridge(), Console(silent=True)
    monkeypatch.setattr(rl, "TIMEOUT", 0.0)
    b.box["usbapi"] = True
    b.next_info = 1e18                                # no probe
    b._on_message(None, None, Msg({"transaction": "t", "path": "/status"}))
    b.pump(c, b"")                                    # sent
    b.pump(c, b"")                                    # deadline passed
    assert responses(b)[-1]["code"] == 504


def test_relay_off_writes_nothing():
    b, c = make_bridge("off"), Console()
    for _ in range(10):
        b.pump(c, b"")
    assert c.lines == []
    b._on_connect(b.cli, None, None, None)
    assert b.cli.subscribed == ["lorawan2mqtt/bridge/info"]       # no request topic


def test_subscribes_to_requests():
    b = make_bridge()
    b._on_connect(b.cli, None, None, None)
    assert b.cli.subscribed == ["lorawan2mqtt/bridge/info",
                                "lorawan2mqtt/bridge/request/api"]


def test_bad_requests_answered(capsys):
    b = make_bridge()
    b._on_message(None, None, Msg("not json"))
    b._on_message(None, None, Msg({"transaction": "q", "path": "/lns/api?x=a b"}))
    assert [r["code"] for r in responses(b)] == [400, 400]
    assert responses(b)[1]["transaction"] == "q"


def test_queue_full_answered_429():
    b = make_bridge()
    for i in range(rl.QUEUE_MAX + 1):
        b._on_message(None, None, Msg({"transaction": "t%d" % i, "path": "/status"}))
    assert responses(b)[-1]["code"] == 429


def test_logs_never_show_a_key(caplog):
    caplog.set_level(logging.DEBUG, logger="lorawan2mqtt.usb")
    b, c = make_bridge(), Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    b._on_message(None, None, Msg({"transaction": "k", "path": "/lns/api", "query": {
        "action": "add_otaa", "deveui": "AABBCCDDEEFF0011", "appkey": APPKEY}}))
    run_until(b, c, lambda: responses(b))
    assert "action=add_otaa" in caplog.text and APPKEY not in caplog.text


def test_lost_port_answers_the_request_in_flight():
    b = make_bridge()
    b.inflight = {"transaction": "z", "rid": "aa", "method": "GET", "target": "/status"}
    b.drop_inflight("the gateway's serial port was lost")
    assert responses(b)[-1]["code"] == 503


# ---- several bridges on one broker ---------------------------------------------

def test_client_id_unique_per_machine_and_port(monkeypatch):
    a = usb_bridge.client_id("COM15")
    assert a == usb_bridge.client_id("COM15") and a.startswith("lorawan2mqtt-")
    assert a != usb_bridge.client_id("/dev/ttyACM0")
    monkeypatch.setattr(usb_bridge.socket, "gethostname", lambda: "other-host")
    assert a != usb_bridge.client_id("COM15")


def test_online_at_every_connection():
    b = make_bridge()
    b._on_connect(b.cli, None, None, None)
    b._on_connect(b.cli, None, None, None)               # automatic reconnection
    online = [(t, p, r) for t, p, r in b.cli.published if t.endswith("/bridge/status")]
    assert online == [("lorawan2mqtt/bridge/status", "online", True)] * 2


def test_base_topic_everywhere():
    b = Bridge(argparse.Namespace(mqtt_user=None, mqtt_pass=None, port="COM15", baud=115200,
                                  mqtt_host="h", mqtt_port=1883, relay="lns",
                                  base_topic="l2m-lt"))
    b.cli = Client()
    b._on_connect(b.cli, None, None, None)
    c = Console()
    run_until(b, c, lambda: b.box.get("usbapi") is True)
    b._on_message(None, None, Msg({"transaction": "t", "path": "/status"}))
    run_until(b, c, lambda: [p for t, p, r in b.cli.published if t.endswith("response/api")])
    topics = {t for t, p, r in b.cli.published}
    states = [t for t in topics if t.endswith("/state")]
    assert len(states) == 1 and states[0].startswith("l2m-lt/")
    assert topics >= {"l2m-lt/bridge/status", "l2m-lt/bridge/info", "l2m-lt/bridge/response/api"}
    assert not [t for t in topics if t.startswith("lorawan2mqtt/")]
    conf = [p for t, p, r in b.cli.published if t.endswith("/config")][0]
    assert conf["state_topic"] == states[0]
    assert conf["availability_topic"] == "l2m-lt/bridge/status"
    assert b.cli.subscribed == ["l2m-lt/bridge/info", "l2m-lt/bridge/request/api"]


class TopicMsg(Msg):
    def __init__(self, topic, obj):
        super().__init__(obj)
        self.topic = topic


def test_another_bridge_on_the_same_base_is_reported(caplog):
    b = make_bridge()
    topic = "lorawan2mqtt/bridge/info"
    now = int(__import__("time").time())
    b._on_message(None, None, TopicMsg(topic, {"instance": b.client_id, "updated": now}))
    b._on_message(None, None, TopicMsg(topic, {"instance": "lorawan2mqtt-old",
                                               "updated": now - 3600, "port": "COM9"}))
    assert "another bridge" not in caplog.text            # itself, or a stale one
    for _ in range(2):
        b._on_message(None, None, TopicMsg(topic, {"instance": "lorawan2mqtt-x",
                                                   "updated": now, "port": "/dev/ttyACM0"}))
    assert caplog.text.count("another bridge (port /dev/ttyACM0)") == 1
    assert responses(b) == []                              # not taken for a request
