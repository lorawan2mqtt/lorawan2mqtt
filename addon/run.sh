#!/usr/bin/with-contenv bashio
# Launch the lorawan2mqtt USB bridge with the add-on options and the MQTT
# credentials Home Assistant provides through the service discovery.
# The MQTT password goes through the environment, never the command line
# (where any process of the host could read it).
set -e

SERIAL_PORT=$(bashio::config 'serial_port')
BAUD=$(bashio::config 'baudrate')
RELAY=$(bashio::config 'relay')
BASE_TOPIC=$(bashio::config 'base_topic')

MQTT_HOST=$(bashio::services mqtt "host")
MQTT_PORT=$(bashio::services mqtt "port")
MQTT_USER=$(bashio::services mqtt "username")
LORAWAN2MQTT_MQTT_PASS=$(bashio::services mqtt "password")
export LORAWAN2MQTT_MQTT_PASS

bashio::log.info "lorawan2mqtt: ${SERIAL_PORT} @ ${BAUD} -> mqtt://${MQTT_HOST}:${MQTT_PORT}"

exec python3 -m lorawan2mqtt.usb_bridge \
    --port "${SERIAL_PORT}" --baud "${BAUD}" --relay "${RELAY}"     --base-topic "${BASE_TOPIC}" \
    --mqtt-host "${MQTT_HOST}" --mqtt-port "${MQTT_PORT}" \
    --mqtt-user "${MQTT_USER}"
