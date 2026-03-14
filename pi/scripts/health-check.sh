#!/bin/bash

LOG_TAG="horse-cam-health"
WARN_MEM_KB=51200
WARN_TEMP_MILLIC=75000

has_fail=0
has_warn=0

report() {
  local level="$1"
  local check_name="$2"
  local message="$3"

  echo "${level} ${check_name}: ${message}"
  logger -t "$LOG_TAG" "${level} ${check_name}: ${message}"

  if [[ "$level" == "FAIL" ]]; then
    has_fail=1
  elif [[ "$level" == "WARN" ]]; then
    has_warn=1
  fi
}

check_camera() {
  local output=""

  if command -v rpicam-hello >/dev/null 2>&1; then
    output="$(rpicam-hello --list-cameras 2>&1 || true)"
  elif command -v libcamera-hello >/dev/null 2>&1; then
    output="$(libcamera-hello --list-cameras 2>&1 || true)"
  else
    report "FAIL" "camera" "rpicam-hello/libcamera-hello not found"
    return
  fi

  if echo "$output" | grep -Eq '^[[:space:]]*[0-9]+[[:space:]]*:'; then
    report "OK" "camera" "camera detected"
  else
    report "FAIL" "camera" "no camera detected"
  fi
}

check_wifi_ap() {
  if ! command -v nmcli >/dev/null 2>&1; then
    report "FAIL" "wifi-ap" "nmcli not found"
    return
  fi

  local active
  active="$(nmcli -t -f TYPE,STATE connection show --active 2>/dev/null || true)"

  if echo "$active" | grep -Eq '^(wifi|802-11-wireless):activated$'; then
    report "OK" "wifi-ap" "WiFi AP connection is active"
  else
    report "FAIL" "wifi-ap" "no active WiFi AP connection"
  fi
}

check_stream_service() {
  local status
  status="$(systemctl is-active horse-cam-stream.service 2>/dev/null || true)"

  if [[ "$status" == "active" ]]; then
    report "OK" "stream-service" "horse-cam-stream.service is active"
  else
    report "FAIL" "stream-service" "horse-cam-stream.service is ${status:-unknown}"
  fi
}

check_memory() {
  local mem_available_kb
  mem_available_kb="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null)"

  if [[ -z "$mem_available_kb" ]]; then
    report "FAIL" "memory" "unable to read MemAvailable"
    return
  fi

  if (( mem_available_kb < WARN_MEM_KB )); then
    report "WARN" "memory" "low memory: ${mem_available_kb} kB available"
  else
    report "OK" "memory" "${mem_available_kb} kB available"
  fi
}

check_cpu_temp() {
  if [[ ! -r /sys/class/thermal/thermal_zone0/temp ]]; then
    report "FAIL" "cpu-temp" "temperature file not readable"
    return
  fi

  local temp_millic
  temp_millic="$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null)"

  if [[ ! "$temp_millic" =~ ^[0-9]+$ ]]; then
    report "FAIL" "cpu-temp" "invalid temperature value: ${temp_millic}"
    return
  fi

  if (( temp_millic > WARN_TEMP_MILLIC )); then
    report "WARN" "cpu-temp" "high temperature: ${temp_millic} mC"
  else
    report "OK" "cpu-temp" "${temp_millic} mC"
  fi
}

check_camera
check_wifi_ap
check_stream_service
check_memory
check_cpu_temp

if (( has_fail == 1 )); then
  report "FAIL" "summary" "health check failed"
  exit 1
fi

if (( has_warn == 1 )); then
  report "WARN" "summary" "health check passed with warnings"
  exit 2
fi

report "OK" "summary" "all checks passed"
exit 0
