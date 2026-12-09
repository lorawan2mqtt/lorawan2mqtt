# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) —
versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added
- Community codec database: one JSON file per sensor model, `spec` decode-table
  grammar compatible with the Awaro gateway (import/export in the Decoders tab).
- Reference validator (`tools/validate.py`) replaying every codec's test vectors.
- CI: codec validation on every push and pull request.

## [0.0.4] - 2026-12-09

### Fixed
- USB bridge: its MQTT client id is now its own (machine and port): two bridges
  on one broker had the same id and knocked each other off (seen on the bench, a
  Windows bridge and a Linux one). After an automatic reconnection the bridge
  says `online` again: the broker had published its will (`offline`), and Home
  Assistant showed its entities unavailable while it ran.

### Added
- `--base-topic` (option `base_topic` of the add-on, `L2M_BASE` of the service):
  several bridges on one broker, one base topic each; a bridge warns when another
  one publishes on its base.

## [0.0.3] - 2026-12-07

### Fixed
- USB bridge: ABP sensors no longer collide. The gateway sends DevEUI
  `0000000000000000` for every ABP sensor, so they all landed on one MQTT topic and
  one Home Assistant device. A sensor is now identified by its DevAddr when its
  DevEUI is all zeros: `lorawan2mqtt/<DevAddr>/state`, entities `l2m_<devaddr>_*`.
  The old shared device `l2m_0000000000000000` can be deleted in Home Assistant.
- USB bridge: the `@LNS ` marker is found anywhere in a line, so the first frame
  after the console prompt is no longer lost. Lines whose JSON does not parse are
  still skipped.
- USB bridge: opening the serial port lowers RTS before DTR, so that on Linux the
  gateway is not restarted (DTR low with RTS high is the ESP32 reset state; the
  former order restarted an Awaro LT at each opening on the bench).
- USB bridge: the MQTT password can come from `LORAWAN2MQTT_MQTT_PASS` or
  `--mqtt-pass-file` instead of the command line, where every process can read
  it; the Home Assistant add-on uses the environment.
- Home Assistant add-on 0.1.1: the image builds from the add-on folder alone (it
  installs the published package, or a wheel dropped in the folder; the former
  `COPY ../src` was outside the build context); default port `/dev/ttyACM0`
  (Awaro Pro and LT), with the stable `/dev/serial/by-id/...` name explained in
  its documentation. The image starts from the multi-architecture base
  `ghcr.io/home-assistant/base-python:3.13-alpine3.24` (the former default
  `amd64-base-python:3.12` does not exist), for `aarch64` and `amd64` (armv7 is
  deprecated by Home Assistant).
- Home Assistant add-on repository: `repository.yaml` at the root, so that the
  repository can be added to the add-on store.
- `python -m lorawan2mqtt` runs the USB bridge.
- USB bridge: stops cleanly on SIGTERM (systemd, `docker stop`), says `offline`
  before leaving, and closes the port before reopening it after an error; MQTT
  client on the version 2 callback API (no deprecation warning); a password file
  saved with a BOM is read correctly.

### Added
- Command relay (gateway firmware 3.7.0+, USB API): requests published on
  `lorawan2mqtt/bridge/request/api` go to the gateway, answers come back on
  `lorawan2mqtt/bridge/response/api` (same `transaction`), while the bridge keeps
  reading the frames without losing one. `--relay lns|all|off` (default `lns`:
  LoRaWAN server and reading; `all` adds settings, reboot, firmware); also an
  option of the add-on and of the service. Retained `lorawan2mqtt/bridge/info`:
  bridge version, relay mode, gateway (`usbapi`, firmware, sensors).
- `service/`: systemd service for Home Assistant Container (no add-ons), with the
  broker password handed as a credential.
