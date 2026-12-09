# lorawan2mqtt

**Decode LoRaWAN sensor payloads into clean MQTT / Home Assistant data.**

Like [Zigbee2MQTT](https://www.zigbee2mqtt.io/), but for LoRaWAN sensors — without running a full
network server stack. This project is being built in the open, starting with its
foundation: a **community codec database** that turns raw LoRaWAN payloads into named,
typed values (`temperature = 24.1 °C`), one JSON file per sensor model.

## Status

| Component | Status |
|---|---|
| [Codec database](codecs/) | 🟢 open for contributions |
| Codec validator + CI | 🟢 working (`tools/validate.py`) |
| [USB bridge](src/lorawan2mqtt/usb_bridge.py) (gateway on USB → MQTT + HA Discovery) | 🟡 early preview |
| [Home Assistant add-on](addon/) and [systemd service](service/) | 🟡 early preview |
| MQTT bridge (UDP packet forwarder → decoded MQTT + HA Discovery) | 🔜 planned |

### USB bridge — "the Zigbee dongle of LoRaWAN"

Plug an [Awaro](https://awaro.fr) gateway (firmware 3.4.0+) into any machine
over USB: it streams every decoded sensor frame as JSON lines on the serial
port, and the bridge republishes them as MQTT + Home Assistant discovery
entities — zero cloud, zero WiFi, zero codec configuration on the host:

```bash
pip install pyserial paho-mqtt
python -m lorawan2mqtt.usb_bridge --port /dev/ttyACM0 --mqtt-host 127.0.0.1
# broker password, if any: LORAWAN2MQTT_MQTT_PASS=... (never on the command line)
```

Early preview, bench-tested on Linux against an Awaro LT (firmware 3.6.10): opening
the port does not restart the gateway. Next to Home Assistant, run it as the
[add-on](addon/DOCS.md) (Home Assistant OS) or as a
[systemd service](service/README.md) (Home Assistant Container, no add-ons).

#### MQTT topics

| Topic | Retained | Content |
|---|---|---|
| `lorawan2mqtt/bridge/status` | yes | `online` / `offline` |
| `lorawan2mqtt/bridge/info` | yes | bridge version, relay mode, the gateway: `usbapi`, firmware, sensors |
| `lorawan2mqtt/<id>/state` | yes | last frame: decoded values, `rssi`, `snr`, `sf`, `fcnt`, `raw` |
| `homeassistant/sensor/l2m_<id>_<field>/config` | yes | Home Assistant discovery |
| `lorawan2mqtt/bridge/request/api` | no | a command for the gateway (below) |
| `lorawan2mqtt/bridge/response/api` | no | its answer |

`<id>` is the DevEUI of the sensor, or its DevAddr for an ABP sensor.

Several gateways on one broker: give each bridge its own base topic
(`--base-topic lorawan2mqtt-lt1`); a bridge warns when another one publishes on its
base. Each bridge has its own MQTT client id. From the command line, the base goes at
the end of the address: `awaro lns mqtt://user@broker/lorawan2mqtt-lt1 sensors`.

#### Commands through the bridge

With gateway firmware 3.7.0 or newer (USB API), the bridge relays commands while it
keeps the port, the way Zigbee2MQTT does: declare a sensor, read the last frames,
send a downlink, without stopping the bridge. It keeps reading the frames meanwhile,
none is lost. Publish a request:

```json
{"transaction": "t1", "method": "GET", "path": "/lns/api",
 "query": {"action": "downlink", "id": "cellar", "fport": 1, "data": "0100003C"}}
```

The answer comes on `lorawan2mqtt/bridge/response/api` with the same `transaction`:
`{"transaction": "t1", "status": "ok", "code": 200, "data": {...}}`, `data` being the
gateway's own answer ([Awaro API reference](https://github.com/Di-Ny/awaro/blob/main/docs/en/api-reference.md)).
`path` takes the routes of the Awaro HTTP API; `query` and `body` may be objects.
Errors of the bridge itself: `400` bad request, `403` route not relayed, `429` too many
requests waiting, `501` gateway without USB API, `503` port lost, `504` no answer.

Whoever can publish on the broker acts on the gateway: protect the broker with a
password. `--relay` chooses what goes through:

| `--relay` | Relayed |
|---|---|
| `lns` (default) | the LoRaWAN server (`GET /lns/api`, every action except turning the USB stream off) and reading (`/status`, `/config.json`, `/fw` without action) |
| `all` | also the system routes: settings (`POST /resp`), reboot, firmware update |
| `off` | nothing: the bridge only reads the gateway |

The bridge logs the route and the action of each command, never a value: keys go to
the gateway, which never sends them back. The `awaro` command line uses this path
with `mqtt://broker` as the box address (`pip install awaro`).

## The codec format

A codec is a small JSON file describing how to read a sensor's payload:

```json
{
  "vendor": "acme",
  "model": "TH-1",
  "name": "acme-th1",
  "description": "Temperature & humidity sensor",
  "spec": "temp:i16@0/10#°C hum:u8@2#% bat:u16@3/1000#V",
  "tests": [
    { "fport": 2, "payload": "00F1480BB8",
      "expect": { "temp": 24.1, "hum": 72, "bat": 3.0 } }
  ]
}
```

The `spec` grammar is documented in [codecs/README.md](codecs/README.md).
Every codec ships with test vectors; CI replays them on every pull request.

These files are directly importable into the [Awaro gateway](https://github.com/Di-Ny/awaro)
(Decoders tab → *Import a file*), and will be the decoding engine of the upcoming bridge.
Contributing a codec makes your sensor work everywhere at once.

## Contributing

1. Copy [`codecs/example/example-sensor.json`](codecs/example/example-sensor.json) to `codecs/<vendor>/<model>.json`.
2. Fill in the fields and at least one real test vector (a payload captured from the sensor).
3. Check it locally: `python tools/validate.py`
4. Open a pull request.

No build environment needed — a codec is just a JSON file.

Not comfortable writing it yourself? **[Open a decoder request](https://github.com/lorawan2mqtt/lorawan2mqtt/issues/new?template=decoder-request.yml)** —
a link to the vendor's payload documentation plus a couple of captured frames
with their expected values is all we need.

## Maintained by Awaro

This project is maintained by the team behind **[Awaro](https://awaro.fr)** — a plug-and-play
LoRaWAN gateway (ESP32-S3 + SX1302, 8 channels) with this decoding engine, a local network
server, MQTT / Home Assistant / Domoticz integrations built in, and no server to run.
If you want lorawan2mqtt without maintaining anything: that's the box.

## License

[MIT](LICENSE) — codecs included. Sensor payload layouts are published by their vendors;
each codec file credits its source.
