#!/bin/bash

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

step() {
  echo "[setup] $*"
}

fail() {
  echo "[setup][error] $*" >&2
  exit 1
}

step "1/13: Checking for root privileges"
if [[ "$(id -u)" -ne 0 ]]; then
  fail "This script must be run as root (try: sudo ./setup.sh)"
fi

step "2/13: Updating package lists"
apt update

step "3/13: Installing required packages"
apt install -y \
  rpicam-apps \
  gstreamer1.0-tools \
  gstreamer1.0-plugins-good \
  gstreamer1.0-plugins-bad \
  python3 \
  iw \
  network-manager

step "4/13: Creating /etc/horse-cam"
mkdir -p /etc/horse-cam

step "5/13: Installing horse-cam.conf"
cp "$SCRIPT_DIR/config/horse-cam.conf" /etc/horse-cam/horse-cam.conf

step "6/13: Installing stream-controller.py"
cp "$SCRIPT_DIR/stream-controller.py" /usr/local/bin/stream-controller.py
chmod +x /usr/local/bin/stream-controller.py

step "7/13: Installing horse-cam-ap.sh"
cp "$SCRIPT_DIR/config/horse-cam-ap.sh" /usr/local/bin/horse-cam-ap.sh
chmod +x /usr/local/bin/horse-cam-ap.sh

step "8/13: Installing horse-cam-health.sh"
cp "$SCRIPT_DIR/scripts/health-check.sh" /usr/local/bin/horse-cam-health.sh
chmod +x /usr/local/bin/horse-cam-health.sh

step "9/13: Installing systemd service units"
cp "$SCRIPT_DIR/config/horse-cam-ap.service" /etc/systemd/system/horse-cam-ap.service
cp "$SCRIPT_DIR/config/horse-cam-stream.service" /etc/systemd/system/horse-cam-stream.service

step "10/13: Reloading systemd daemon"
systemctl daemon-reload

step "11/13: Enabling services"
systemctl enable horse-cam-ap.service
systemctl enable horse-cam-stream.service

step "12/13: Verifying camera detection"
if command -v rpicam-hello >/dev/null 2>&1; then
  rpicam-hello --list-cameras
elif command -v libcamera-hello >/dev/null 2>&1; then
  libcamera-hello --list-cameras
else
  fail "Neither rpicam-hello nor libcamera-hello is available"
fi

step "13/13: Setup complete"
echo

echo "Horse Cam Pi setup finished successfully."
echo "Next step: reboot the Raspberry Pi to ensure all services start cleanly."
echo "  sudo reboot"
