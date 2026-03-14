#!/bin/bash

set -u

CONFIG_FILE="/etc/horse-cam/horse-cam.conf"
LOG_TAG="horse-cam-connect"
BACKOFF=2
MAX_BACKOFF=10

log() {
    logger -t "$LOG_TAG" "$1"
}

if [[ ! -f "$CONFIG_FILE" ]]; then
    log "Config file not found: $CONFIG_FILE"
    exit 1
fi

# shellcheck disable=SC1090
source "$CONFIG_FILE"

if [[ -z "${WIFI_SSID:-}" || -z "${WIFI_PASSWORD:-}" ]]; then
    log "WIFI_SSID or WIFI_PASSWORD is not set in $CONFIG_FILE"
    exit 1
fi

PI_IP="${PI_IP:-10.42.0.1}"

is_active_ssid() {
    nmcli -t -f NAME connection show --active | grep -Fxq "$WIFI_SSID"
}

can_reach_pi() {
    ping -c 1 -W 2 "$PI_IP" >/dev/null 2>&1
}

log "Starting WiFi connection loop for SSID: $WIFI_SSID"

while true; do
    if is_active_ssid; then
        if can_reach_pi; then
            log "Already connected to '$WIFI_SSID' and PI '$PI_IP' is reachable"
            exit 0
        fi

        log "Connected to '$WIFI_SSID' but PI '$PI_IP' is not reachable yet"
    else
        log "Attempting to connect to '$WIFI_SSID'"
        if nmcli device wifi connect "$WIFI_SSID" password "$WIFI_PASSWORD" >/dev/null 2>&1; then
            log "nmcli reports successful connection to '$WIFI_SSID'"
        else
            log "nmcli connection attempt failed for '$WIFI_SSID'"
        fi
    fi

    if can_reach_pi; then
        log "Connection verified: PI '$PI_IP' is reachable"
        exit 0
    fi

    log "PI '$PI_IP' not reachable, retrying in ${BACKOFF}s"
    sleep "$BACKOFF"

    if (( BACKOFF < MAX_BACKOFF )); then
        BACKOFF=$(( BACKOFF * 2 ))
        if (( BACKOFF > MAX_BACKOFF )); then
            BACKOFF=$MAX_BACKOFF
        fi
    fi
done
