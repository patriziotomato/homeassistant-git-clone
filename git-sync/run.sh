#!/usr/bin/with-contenv bashio

bashio::log.info "Starting Git Sync..."

export CONFIG_DIR="${CONFIG_DIR:-/homeassistant}"

cd /app || bashio::exit.nok "App directory missing"
# --no-proxy-headers: the API decides by the address of the connecting peer
# that a request comes from ingress — a forwarded-for header must never be
# able to speak for it.
exec python3 -m uvicorn server:app --host 0.0.0.0 --port 8099 --no-proxy-headers
