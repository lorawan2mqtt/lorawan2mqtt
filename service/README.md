# Running the USB bridge next to Home Assistant

The bridge reads the Awaro gateway on a USB port of the Home Assistant machine and
publishes its sensors to the MQTT broker, with Home Assistant discovery. How to run
it depends on how Home Assistant is installed.

| Installation | Add-ons | How to run the bridge |
|---|---|---|
| Home Assistant OS, Supervised | yes | the add-on: [`addon/`](../addon/DOCS.md) |
| Home Assistant Container (Docker), Core | no | a systemd service on the host: below |

## Home Assistant Container: systemd service

The service runs on the host, next to the Home Assistant container. Home Assistant
itself needs no access to the USB port: it only reads the broker.

1. **Install the bridge** in a virtual environment of its own:

   ```bash
   sudo python3 -m venv /opt/lorawan2mqtt/venv
   sudo /opt/lorawan2mqtt/venv/bin/pip install lorawan2mqtt
   ```

2. **Find the gateway's stable port name**. `/dev/ttyACM0` follows the plug order;
   the `by-id` name stays with the gateway:

   ```bash
   ls -l /dev/serial/by-id/
   # usb-Espressif_USB_JTAG_serial_debug_unit_XX:XX:XX:XX:XX:XX-if00 -> ../../ttyACM0
   ```

   An Awaro Pro or LT shows up as `Espressif_USB_JTAG_serial_debug_unit`, followed
   by its MAC address.

3. **Store the broker password** in a file readable by root only (the password is
   not shown while you type it):

   ```bash
   sudo install -d -m 700 /etc/lorawan2mqtt
   read -rsp "Broker password: " P; echo
   printf '%s' "$P" | sudo sh -c 'umask 077; cat > /etc/lorawan2mqtt/mqtt_pass'; unset P
   ```

   A broker without a password: leave the file empty. The service hands the file to
   the bridge as a systemd credential: the password never appears on a command line,
   in the process list or in the unit file.

4. **Install the service**. Copy [`lorawan2mqtt.service`](lorawan2mqtt.service),
   set its four `Environment=` lines (port, broker host, broker port, broker user),
   then start it:

   ```bash
   sudo cp lorawan2mqtt.service /etc/systemd/system/
   sudo nano /etc/systemd/system/lorawan2mqtt.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now lorawan2mqtt
   ```

5. **Check it**:

   ```bash
   systemctl status lorawan2mqtt
   journalctl -u lorawan2mqtt -f
   ```

   The log shows `MQTT connected` then `serial ... open`, and one `up` line per
   frame of a sensor. The topic `lorawan2mqtt/bridge/status` reads `online`.

`L2M_RELAY` chooses the commands relayed from MQTT to the gateway (firmware 3.7.0+):
`lns` (default: LoRaWAN server and reading), `all` (also settings, reboot, firmware),
`off`. Anyone who can publish on the broker acts on the gateway. Topics and format:
[README](../README.md#commands-through-the-bridge). From the command line:
`AWARO_MQTT_PASS=... awaro lns mqtt://user@127.0.0.1:1883 sensors`.

The service runs under a user of its own (`DynamicUser`), allowed to open serial
ports (`dialout`) and nothing else; it starts at boot and restarts by itself after an
error (gateway unplugged, broker restarted). Opening the port does not restart the
gateway.

In Home Assistant, the MQTT integration must use the same broker, with discovery on
and the prefix `homeassistant` (the defaults). Each sensor then appears as a device
once it sends a frame. A gateway with no sensor, or whose sensors have not sent yet,
creates no device.

### Undo

```bash
sudo systemctl disable --now lorawan2mqtt
sudo rm /etc/systemd/system/lorawan2mqtt.service
sudo systemctl daemon-reload
sudo rm -r /etc/lorawan2mqtt /opt/lorawan2mqtt
```
