#!/bin/bash

set -euo pipefail

LOG_TAG="horse-cam-ap"
CONFIG_FILE="/etc/horse-cam/horse-cam.conf"
DEFAULT_IFACE="wlan0"
DEFAULT_STATIC_IP="10.42.0.1/24"
MAX_ATTEMPTS=3
RETRY_SLEEP_SECONDS=5
ACTIVE_WAIT_SECONDS=30
AP_CONNECTION_NAME="horse-cam-hotspot"

log() {
  logger -t "$LOG_TAG" "$*"
}

die() {
  log "ERROR: $*"
  exit 1
}

if [[ ! -f "$CONFIG_FILE" ]]; then
  die "Config file not found: $CONFIG_FILE"
fi

# shellcheck disable=SC1090
source "$CONFIG_FILE"

WIFI_INTERFACE="${WIFI_INTERFACE:-$DEFAULT_IFACE}"
WIFI_SSID="${WIFI_SSID:-HorseTrailerCam}"
WIFI_PASSWORD="${WIFI_PASSWORD:-HorseCam2026!}"
WIFI_CHANNEL="${WIFI_CHANNEL:-6}"
WIFI_BAND="${WIFI_BAND:-bg}"

if ! command -v nmcli >/dev/null 2>&1; then
  die "nmcli is not installed"
fi

find_existing_hotspot() {
  local connection_name
  while IFS= read -r connection_name; do
    if nmcli -g 802-11-wireless.mode connection show "$connection_name" 2>/dev/null | grep -qx "ap"; then
      echo "$connection_name"
      return 0
    fi
  done < <(nmcli -t -f NAME,TYPE connection show | awk -F: '$2 == "802-11-wireless" {print $1}')

  return 1
}

activate_hotspot() {
  local connection_name="$1"
  log "Activating hotspot connection '$connection_name' on '$WIFI_INTERFACE'"
  nmcli connection up "$connection_name" ifname "$WIFI_INTERFACE" >/dev/null
}

create_hotspot() {
  local attempt

  for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
    log "Creating hotspot (attempt ${attempt}/${MAX_ATTEMPTS})"

    if nmcli device wifi hotspot \
      ifname "$WIFI_INTERFACE" \
      con-name "$AP_CONNECTION_NAME" \
      ssid "$WIFI_SSID" \
      band "$WIFI_BAND" \
      channel "$WIFI_CHANNEL" \
      password "$WIFI_PASSWORD" >/dev/null 2>&1; then
      log "Hotspot created successfully"
      return 0
    fi

    log "Hotspot creation failed (attempt ${attempt}/${MAX_ATTEMPTS})"
    if [[ "$attempt" -lt "$MAX_ATTEMPTS" ]]; then
      sleep "$RETRY_SLEEP_SECONDS"
    fi
  done

  return 1
}

set_static_ip() {
  local connection_name="$1"

  log "Applying static AP IP 10.42.0.1 to '$WIFI_INTERFACE'"
  nmcli connection modify "$connection_name" \
    ipv4.method shared \
    ipv4.addresses "$DEFAULT_STATIC_IP" \
    connection.interface-name "$WIFI_INTERFACE"
}

wait_for_active_ap() {
  local connection_name="$1"
  local second

  for second in $(seq 1 "$ACTIVE_WAIT_SECONDS"); do
    if nmcli -t -f NAME,DEVICE connection show --active | grep -qx "${connection_name}:${WIFI_INTERFACE}"; then
      log "Hotspot is active on '$WIFI_INTERFACE'"
      return 0
    fi
    sleep 1
  done

  return 1
}

main() {
  local connection_name

  log "Starting AP setup"

  if connection_name="$(find_existing_hotspot)"; then
    log "Found existing hotspot profile '$connection_name'"
    if ! activate_hotspot "$connection_name"; then
      log "Existing hotspot activation failed; creating hotspot profile"
      if ! create_hotspot; then
        die "Unable to create hotspot after ${MAX_ATTEMPTS} attempts"
      fi
      connection_name="$AP_CONNECTION_NAME"
    fi
  else
    log "No existing hotspot profile found; creating one"
    if ! create_hotspot; then
      die "Unable to create hotspot after ${MAX_ATTEMPTS} attempts"
    fi
    connection_name="$AP_CONNECTION_NAME"
  fi

  set_static_ip "$connection_name"
  activate_hotspot "$connection_name"

  if ! wait_for_active_ap "$connection_name"; then
    die "Timed out waiting for AP activation"
  fi

  log "AP setup completed successfully"
}

main "$@"