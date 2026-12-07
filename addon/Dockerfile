# Multi-architecture base image (amd64, aarch64), fixed: build.yaml is deprecated,
# and since Supervisor 2026.04 no BUILD_FROM is passed by default.
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24

# Home Assistant builds an add-on with this folder as the build context: the
# sources one level up are out of reach. The add-on installs the published
# package; a wheel dropped in this folder (lorawan2mqtt-*.whl, not committed)
# is installed instead, to test a version before it is published.
ARG LORAWAN2MQTT_SPEC="lorawan2mqtt==0.0.3"
COPY . /tmp/addon/
RUN set -e; \
    if ls /tmp/addon/lorawan2mqtt-*.whl >/dev/null 2>&1; then \
        pip3 install --no-cache-dir /tmp/addon/lorawan2mqtt-*.whl; \
    else \
        pip3 install --no-cache-dir "${LORAWAN2MQTT_SPEC}"; \
    fi; \
    install -m 0755 /tmp/addon/run.sh /run.sh; \
    rm -rf /tmp/addon

CMD ["/run.sh"]
