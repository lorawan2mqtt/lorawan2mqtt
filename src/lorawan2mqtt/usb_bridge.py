"""USB bridge: Awaro gateway serial firehose -> MQTT + Home Assistant discovery.

The gateway streams every LoRaWAN event on its USB serial port as JSON lines
prefixed with "@LNS " (firmware 3.4.0+ includes the decoded fields with unit
and Home Assistant device class). This bridge needs ZERO codec knowledge:
plug the gateway into the Home Assistant server over USB, run the bridge,
and the sensors appear - no cloud, no WiFi, no LoRaWAN server to install.
"The Zigbee dongle of LoRaWAN."

Usage:
    LORAWAN2MQTT_MQTT_PASS=p python -m lorawan2mqtt.usb_bridge
        --port /dev/ttyACM0 --mqtt-host 127.0.0.1 --mqtt-port 1883 [--mqtt-user u]

The MQTT password comes from the environment (LORAWAN2MQTT_MQTT_PASS) or a
file (--mqtt-pass-file): on the command line it would show in the process
list. Awaro Pro and LT appear as /dev/ttyACM0; a /dev/serial/by-id/... path
keeps the same name whatever the plug order.

MQTT layout (retained):
    lorawan2mqtt/bridge/status                  online|offline (LWT)
    lorawan2mqtt/bridge/info                    bridge version, relay mode, the box
    lorawan2mqtt/<id>/state                     {"temp": 21.4, ..., "rssi": -87}
    homeassistant/sensor/l2m_<id>_<field>/config   HA discovery

Command relay (gateway firmware 3.7.0+, USB API), not retained:
    lorawan2mqtt/bridge/request/api             {"transaction", "method", "path", ...}
    lorawan2mqtt/bridge/response/api            {"transaction", "status", "code", "data"}
See relay.py. --relay lns (default): LoRaWAN server and reading; --relay all:
also settings, reboot, firmware; --relay off: nothing relayed.

<id> is the DevEUI of the sensor, or its DevAddr for an ABP sensor (the gateway
sends DevEUI 0000000000000000 for every ABP sensor).
"""
import argparse
import hashlib
import json
import logging
import os
import queue
import signal
import socket
import time

import serial  # pyserial
import paho.mqtt.client as mqtt

from . import __version__
from . import relay as rl

log = logging.getLogger("lorawan2mqtt.usb")

PREFIX = "@LNS "
DISCOVERY_ROOT = "homeassistant"
BASE = "lorawan2mqtt"

PASS_ENV = "LORAWAN2MQTT_MQTT_PASS"

INFO_PERIOD = 300          # seconds between two readings of the box's /status
NO_API = ("the gateway has no USB API (its console does not know `api`): a firmware "
          "with the USB API is needed (Awaro 3.7.0 or newer)")

# Fields published as diagnostic entities on every sensor.
DIAG = {"rssi": ("dBm", "signal_strength"), "snr": ("dB", None), "sf": (None, None)}


def parse_line(line):
    """The event dict carried by a serial line, or None. The "@LNS " marker
    may sit anywhere in the line (the first line after the console prompt is
    glued to it); a line whose JSON does not parse is skipped."""
    i = line.find(PREFIX)
    if i < 0:
        return None
    try:
        ev, _ = json.JSONDecoder().raw_decode(line[i + len(PREFIX):].strip())
    except ValueError:
        log.debug("bad JSON skipped: %.80s", line)
        return None
    return ev if isinstance(ev, dict) else None


def sensor_id(ev):
    """Identity of the sensor: its DevEUI, or its DevAddr when the DevEUI is
    all zeros (ABP: every ABP sensor shares DevEUI 0000000000000000)."""
    deveui = str(ev.get("deveui") or "")
    if deveui.strip("0"):
        return deveui
    return str(ev.get("addr") or "")


def _discovery_payload(deveui, name, field, unit, dev_class, diagnostic=False,
                       base=BASE):
    uid = f"l2m_{deveui.lower()}_{field}"
    payload = {
        "name": field.replace("_", " "),
        "unique_id": uid,
        "state_topic": f"{base}/{deveui}/state",
        "value_template": "{{ value_json.%s }}" % field,
        "availability_topic": f"{base}/bridge/status",
        "device": {
            "identifiers": [f"l2m_{deveui.lower()}"],
            "name": name or deveui,
            "manufacturer": "Awaro (lorawan2mqtt)",
            "model": "LoRaWAN sensor via USB gateway",
        },
    }
    if unit:
        payload["unit_of_measurement"] = unit
        payload["state_class"] = "measurement"
    if dev_class:
        payload["device_class"] = dev_class
    if diagnostic:
        payload["entity_category"] = "diagnostic"
    return uid, payload


class Bridge:
    def __init__(self, args):
        self.args = args
        self.announced = set()          # unique_ids already discovered
        # Several bridges may share a broker (one per gateway, per machine):
        # each needs its own client id (the broker drops the older connection
        # of a duplicate id, and the two then knock each other off) and its
        # own base topic.
        self.base = getattr(args, "base_topic", None) or BASE
        self.client_id = client_id(args.port)
        self.foreign_warned = False
        try:    # paho-mqtt >= 2.0 (no callback is used: version 2, not deprecated)
            self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                   client_id=self.client_id, clean_session=True)
        except AttributeError:   # paho-mqtt 1.x
            self.cli = mqtt.Client(client_id=self.client_id, clean_session=True)
        if args.mqtt_user:
            self.cli.username_pw_set(args.mqtt_user, args.mqtt_pass or None)
        self.cli.will_set(f"{self.base}/bridge/status", "offline", retain=True)
        # Command relay: requests wait here, one at a time goes to the box.
        self.mode = getattr(args, "relay", "lns")
        self.pending = queue.Queue(maxsize=rl.QUEUE_MAX)
        self.inflight = None
        self.box = {"usbapi": None}
        self.next_info = 0.0
        self.cli.on_connect = self._on_connect
        self.cli.on_message = self._on_message

    # ---- MQTT ----------------------------------------------------------
    def connect_mqtt(self):
        while True:
            try:
                self.cli.connect(self.args.mqtt_host, self.args.mqtt_port,
                                 keepalive=60)
                self.cli.loop_start()
                log.info("MQTT connected to %s:%d",
                         self.args.mqtt_host, self.args.mqtt_port)
                return
            except OSError as e:
                log.warning("MQTT connect failed (%s), retry in 5 s", e)
                time.sleep(5)

    def _on_connect(self, client, userdata, *rest):
        # At EVERY connection, the automatic reconnections included: after a
        # lost connection the broker published the will ("offline"), so say
        # online again; subscriptions are lost too (clean session).
        client.publish(f"{self.base}/bridge/status", "online", qos=1, retain=True)
        client.subscribe(f"{self.base}/{rl.INFO}", qos=1)
        if self.mode != "off":
            client.subscribe(f"{self.base}/{rl.REQUEST}", qos=1)

    def check_foreign_info(self, payload):
        """Another bridge publishing on the same base topic: say it once."""
        try:
            info = json.loads(payload)
        except ValueError:
            return
        other = info.get("instance") if isinstance(info, dict) else None
        recent = isinstance(info, dict) and time.time() - (info.get("updated") or 0) < 900
        if other and other != self.client_id and recent and not self.foreign_warned:
            self.foreign_warned = True
            log.warning("another bridge (port %s) publishes on %s/: give each bridge its "
                        "own --base-topic, or the two answer the same requests",
                        info.get("port"), self.base)

    def _on_message(self, client, userdata, msg):
        """A relay request (MQTT thread): checked here, queued for the box."""
        if getattr(msg, "topic", None) == f"{self.base}/{rl.INFO}":
            self.check_foreign_info(msg.payload)
            return
        try:
            req = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.respond(None, 400, error="the request is not JSON")
            return
        transaction = req.get("transaction") if isinstance(req, dict) else None
        try:
            method, target, body = rl.build(req, self.mode)
        except rl.RelayError as e:
            self.respond(transaction, e.code, error=str(e))
            return
        if self.box.get("usbapi") is False:
            self.respond(transaction, 501, error=NO_API)
            return
        try:
            self.pending.put_nowait({"transaction": transaction, "method": method,
                                     "target": target, "body": body})
        except queue.Full:
            self.respond(transaction, 429, error="too many requests waiting")

    def respond(self, transaction, code, data=None, error=None):
        payload = rl.response(transaction, code, data, error)
        self.cli.publish(f"{self.base}/{rl.RESPONSE}", json.dumps(payload, ensure_ascii=False),
                         qos=1)

    def publish_info(self):
        info = {"version": __version__, "relay": self.mode, "port": self.args.port,
                "instance": self.client_id, "box": dict(self.box),
                "updated": int(time.time())}
        self.cli.publish(f"{self.base}/{rl.INFO}", json.dumps(info), qos=1, retain=True)

    def set_box(self, status=None, usbapi=None):
        if status is not None:
            sysd = status.get("sys") or {}
            self.box = {"usbapi": True, "fw": sysd.get("fw"), "hw": sysd.get("hw"),
                        "product": sysd.get("product"),
                        "sensors": (status.get("lns") or {}).get("devices")}
        elif usbapi is not None:
            self.box = {"usbapi": usbapi}
        self.publish_info()

    def announce(self, deveui, name, field, unit, dev_class, diagnostic=False):
        uid, payload = _discovery_payload(deveui, name, field, unit, dev_class,
                                          diagnostic, base=self.base)
        if uid in self.announced:
            return
        topic = f"{DISCOVERY_ROOT}/sensor/{uid}/config"
        self.cli.publish(topic, json.dumps(payload), retain=True)
        self.announced.add(uid)
        log.info("discovery: %s (%s%s)", uid, unit or "-",
                 f", {dev_class}" if dev_class else "")

    # ---- events --------------------------------------------------------
    def handle_line(self, line):
        ev = parse_line(line)
        if ev is None:
            return
        sid = sensor_id(ev)
        if ev.get("type") != "up":
            log.info("event %s %s", ev.get("type"), sid)
            return

        if not sid:
            return
        name = ev.get("name") or sid
        state = {}
        for field, fv in (ev.get("fields") or {}).items():
            state[field] = fv.get("v")
            self.announce(sid, name, field, fv.get("u") or None,
                          fv.get("c") or None)
        for field, (unit, cls) in DIAG.items():
            if field in ev:
                state[field] = ev[field]
                self.announce(sid, name, field, unit, cls, diagnostic=True)
        state["fport"] = ev.get("fport")
        state["fcnt"] = ev.get("fcnt")
        state["raw"] = ev.get("data")
        self.cli.publish(f"{self.base}/{sid}/state", json.dumps(state),
                         retain=True)
        log.info("up %s (%s): %d field(s)", name, sid,
                 len(ev.get("fields") or {}))

    def stop(self):
        """Clean exit: say offline (the will only covers a lost connection)."""
        try:
            self.cli.publish(f"{self.base}/bridge/status", "offline",
                             retain=True).wait_for_publish(2)
            self.cli.disconnect()
            self.cli.loop_stop()
        except Exception:      # leaving anyway
            pass

    # ---- relay, on the serial side (main thread) ----------------------
    def send_next(self, s):
        """Write the next request to the box, when none is in flight. The
        box's /status is read now and then (bridge/info)."""
        if self.inflight is not None or self.mode == "off":
            return
        now = time.monotonic()
        if self.box.get("usbapi") is not False and now >= self.next_info:
            self.next_info = now + INFO_PERIOD
            job = {"transaction": None, "method": "GET", "target": "/status",
                   "body": None, "internal": True}
        else:
            try:
                job = self.pending.get_nowait()
            except queue.Empty:
                return
        rid = rl.new_id()
        try:
            line = rl.request_line(rid, job["method"], job["target"], job["body"])
        except rl.RelayError as e:
            self.respond(job["transaction"], e.code, error=str(e))
            return
        s.write((line + "\r").encode("ascii"))
        job.update(rid=rid, t0=now, deadline=now + rl.TIMEOUT)
        self.inflight = job

    def handle_serial_line(self, line):
        """One console line: the answer to the request in flight, or an event."""
        job = self.inflight
        if job is not None:
            ans = rl.parse_answer(line, job["rid"])
            if ans is not None:
                self.inflight = None
                self.finish(job, *ans)
                return
            if "Unrecognized command" in line:
                self.inflight = None
                self.set_box(usbapi=False)
                if not job.get("internal"):
                    self.respond(job["transaction"], 501, error=NO_API)
                return
        self.handle_line(line)

    def finish(self, job, code, body):
        if job.get("internal"):
            if code == 200 and isinstance(body, dict):
                self.set_box(status=body)
            return
        log.info("relay %s -> %d (%.2f s)", rl.summary(job["method"], job["target"]),
                 code, time.monotonic() - job["t0"])
        self.respond(job["transaction"], code, body)

    def check_timeout(self):
        job = self.inflight
        if job is not None and time.monotonic() > job["deadline"]:
            self.inflight = None
            if not job.get("internal"):
                self.respond(job["transaction"], 504, error="no answer from the gateway")

    def drop_inflight(self, reason):
        """The serial link is gone: answer the request in flight."""
        job, self.inflight = self.inflight, None
        if job is not None and not job.get("internal"):
            self.respond(job["transaction"], 503, error=reason)

    def pump(self, s, buf):
        """One read of the serial port: events and answers, then the relay."""
        try:
            n = max(1, int(s.in_waiting))
        except (AttributeError, TypeError, ValueError):
            n = 4096
        chunk = s.read(n)
        if chunk:
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                self.handle_serial_line(raw.decode("utf-8", errors="replace").strip())
            if len(buf) > 4 * 1024 * 1024:   # runaway line safety (answers reach 512 KB)
                buf = b""
        self.check_timeout()
        self.send_next(s)
        return buf

    # ---- serial --------------------------------------------------------
    def run(self):
        self.connect_mqtt()
        self.publish_info()
        try:
            while True:
                s = None
                try:
                    s = open_port(self.args.port, self.args.baud, timeout=0.1)
                    log.info("serial %s open", self.args.port)
                    # The box may have changed (new firmware): read it again.
                    self.box, self.next_info = {"usbapi": None}, 0.0
                    if self.mode != "off":
                        s.write(b"\r")              # end any half-typed line
                    buf = b""
                    while True:
                        buf = self.pump(s, buf)
                except (serial.SerialException, OSError) as e:
                    log.warning("serial error (%s), reopen in 5 s", e)
                    self.drop_inflight("the gateway's serial port was lost")
                    if s is not None:
                        s.close()
                    time.sleep(5)
        finally:
            self.stop()


def client_id(port):
    """MQTT client id of a bridge: stable for one machine and one port, and
    different from the bridge of another gateway or of another machine."""
    seed = "%s|%s" % (socket.gethostname(), port)
    return "lorawan2mqtt-" + hashlib.sha1(seed.encode()).hexdigest()[:10]


def open_port(port, baud, timeout=1):
    """Open the serial port WITHOUT resetting the gateway.

    DTR and RTS are de-asserted before open(). On Linux and macOS the kernel
    raises both lines when the device opens, and pyserial then lowers DTR
    first: for a moment DTR is low while RTS is high, the reset state of the
    ESP32 (auto-reset circuit, and USB-Serial-JTAG port of Awaro Pro and LT).
    So DTR is left alone during open (on POSIX pyserial uses dsrdtr only to
    skip that DTR update), RTS goes low first, then DTR."""
    s = serial.serial_for_url(port, do_not_open=True)
    s.baudrate = baud
    s.timeout = timeout
    s.dtr = False
    s.rts = False
    posix_tty = os.name == "posix" and str(port).startswith("/dev/")
    if posix_tty:
        s.dsrdtr = True
        # A Linux tty can be opened by several programs at once, which then
        # steal each other's lines: take the lock (awaro takes it too).
        s.exclusive = True
    s.open()
    if posix_tty:
        s.dsrdtr = False
        s.dtr = False
    return s


def mqtt_password(args):
    """--mqtt-pass-file, else LORAWAN2MQTT_MQTT_PASS, else --mqtt-pass."""
    if args.mqtt_pass_file:
        # utf-8-sig: a file saved on Windows may start with a BOM, which is not
        # part of the password (the broker then answers "not authorized").
        with open(args.mqtt_pass_file, encoding="utf-8-sig") as f:
            return f.read().strip() or None
    return os.environ.get(PASS_ENV) or args.mqtt_pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True,
                    help="serial port of the gateway (/dev/ttyACM0 for Awaro Pro and "
                         "LT, or its stable /dev/serial/by-id/... name)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--mqtt-host", default="127.0.0.1")
    ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--mqtt-user", default=None)
    ap.add_argument("--mqtt-pass-file", default=None,
                    help="file holding the MQTT password")
    ap.add_argument("--mqtt-pass", default=None,
                    help="MQTT password; visible in the process list, prefer "
                         "%s or --mqtt-pass-file" % PASS_ENV)
    ap.add_argument("--base-topic", default=BASE,
                    help="MQTT base topic (default %s): give each bridge its own when "
                         "several gateways share a broker" % BASE)
    ap.add_argument("--relay", choices=rl.MODES, default="lns",
                    help="relay MQTT requests to the gateway (bridge/request/api, "
                         "firmware 3.7.0+): lns = LoRaWAN server and reading (default), "
                         "all = also settings, reboot and firmware, off = nothing. "
                         "Whoever can publish on the broker can act on the gateway")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    args.mqtt_pass = mqtt_password(args)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    # Stop cleanly on SIGTERM (systemd, docker stop): as PID 1 in a container
    # Python would otherwise ignore it and be killed after the grace period.
    signal.signal(signal.SIGTERM, _on_sigterm)
    Bridge(args).run()


def _on_sigterm(signum, frame):
    raise SystemExit(0)


if __name__ == "__main__":
    main()
