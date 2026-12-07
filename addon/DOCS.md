# lorawan2mqtt USB bridge

Plug an [Awaro](https://awaro.fr) LoRaWAN gateway into your Home Assistant
server with a USB cable. The gateway decodes the sensor frames itself
(firmware 3.4.0+) and streams them as JSON lines over the serial port; this
add-on republishes them as MQTT discovery entities. Zero cloud, zero WiFi,
zero broker configuration on the gateway — the LoRaWAN equivalent of a
Zigbee USB dongle.

## Setup

1. Plug the gateway into a USB port of the Home Assistant machine.
2. Add the repository to Home Assistant: **Settings > Add-ons > Add-on store**,
   menu **⋮ > Repositories**, then `https://github.com/lorawan2mqtt/lorawan2mqtt`.
   Install the **lorawan2mqtt USB bridge** add-on, then set `serial_port` (see
   below). The add-on runs on 64-bit machines (`amd64`, `aarch64`).
3. Make sure the Mosquitto broker add-on is running (MQTT credentials are
   picked up automatically).
4. Start: your sensors appear in Home Assistant within one uplink period,
   with proper units and device classes.

## Which serial port

An Awaro Pro or Awaro LT uses the USB port of its processor: it shows up as
`/dev/ttyACM0` (the default). Older gateways with a USB-serial chip show up as
`/dev/ttyUSB0`.

These names follow the plug order: with a Zigbee or Z-Wave stick on the same
machine, `/dev/ttyACM0` can become another device after a restart. Prefer the
stable name, which stays with the gateway. In Home Assistant, open
**Settings > System > Hardware > All hardware**, find the gateway, and copy its
`/dev/serial/by-id/...` path into `serial_port`. For an Awaro Pro or LT it looks
like:

```
/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_XX:XX:XX:XX:XX:XX-if00
```

The end of the name is the MAC address of the gateway, so each gateway keeps its
own name.

The add-on opens the port with the reset lines (DTR, RTS) released, RTS first,
so that opening it does not restart the gateway. The MQTT password is passed to the bridge
through its environment, not on its command line.

Sensors are decoded **on the gateway** (built-in decoders + your custom decode
tables from the gateway's web page). The bridge itself is codec-agnostic.

Each sensor is one Home Assistant device, identified by its DevEUI, or by its
DevAddr for an ABP sensor.

Status: early preview — developed against firmware 3.4.0.

## Commands through the bridge (`relay`)

With gateway firmware 3.7.0 or newer, the add-on also relays commands published on
`lorawan2mqtt/bridge/request/api` (answers on `lorawan2mqtt/bridge/response/api`):
declare a sensor, read the last frames, send a downlink, while the add-on keeps the
port. Option `relay`: `lns` (default: LoRaWAN server and reading), `all` (also
settings, reboot, firmware update), `off` (nothing). Anyone who can publish on the
broker acts on the gateway: keep the broker protected by a password. Topics and
format: [README](../README.md#commands-through-the-bridge). The state of the bridge
and of the gateway is in `lorawan2mqtt/bridge/info`.

## Home Assistant Container (no add-ons)

Without the Supervisor (Home Assistant in Docker, or Core), add-ons cannot be
installed: run the bridge as a systemd service on the host instead, see
[`service/README.md`](../service/README.md).

## Building it locally

Home Assistant builds the add-on from this folder alone: the image installs the
published `lorawan2mqtt` package. To try a version not published yet, build its
wheel (`python -m build` at the root of the repository) and copy
`lorawan2mqtt-*.whl` into this folder before building the image: the image then
installs that wheel.
