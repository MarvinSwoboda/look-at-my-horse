#!/bin/bash

set -e

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
STEP=1

log_step() {
    echo
    echo "[$STEP] $1"
    STEP=$((STEP + 1))
}

if [[ "${EUID}" -ne 0 ]]; then
    echo "This script must be run as root."
    echo "Usage: sudo ./setup.sh"
    exit 1
fi

log_step "Updating package lists"
apt update

log_step "Installing required packages"
apt install -y \
    weston \
    python3 \
    python3-gi \
    python3-gst-1.0 \
    gir1.2-gtk-4.0 \
    gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-bad \
    gstreamer1.0-vaapi \
    i965-va-driver \
    gstreamer1.0-libav \
    network-manager \
    libgtk-4-1

log_step "Creating directories"
install -d /etc/horse-cam/
install -d /usr/local/lib/horse-cam/
install -d /usr/local/share/horse-cam/
install -d /etc/xdg/weston/

log_step "Copying shared config"
install -m 0644 "$SCRIPT_DIR/config/horse-cam.conf" /etc/horse-cam/horse-cam.conf

log_step "Copying app files"
install -m 0755 "$SCRIPT_DIR/horse-cam-viewer.py" /usr/local/bin/horse-cam-viewer.py
install -m 0644 "$SCRIPT_DIR/stream_client.py" /usr/local/lib/horse-cam/stream_client.py

log_step "Copying assets"
install -m 0644 "$SCRIPT_DIR/assets/style.css" /usr/local/share/horse-cam/style.css

log_step "Copying network script"
install -m 0755 "$SCRIPT_DIR/config/horse-cam-connect.sh" /usr/local/bin/horse-cam-connect.sh

log_step "Copying Weston config"
install -m 0644 "$SCRIPT_DIR/config/weston.ini" /etc/xdg/weston/weston.ini

log_step "Installing systemd units"
install -m 0644 "$SCRIPT_DIR/config/horse-cam-connect.service" /etc/systemd/system/horse-cam-connect.service
install -m 0644 "$SCRIPT_DIR/config/horse-cam-viewer.service" /etc/systemd/system/horse-cam-viewer.service

log_step "Ensuring 'cam' user and required groups exist"
if ! id -u cam >/dev/null 2>&1; then
    useradd -m -s /bin/bash cam
    echo "Created user: cam"
else
    echo "User 'cam' already exists"
fi

if ! getent group input >/dev/null 2>&1; then
    groupadd input
    echo "Created group: input"
fi

usermod -aG video,input cam

log_step "Reloading systemd daemon"
systemctl daemon-reload

log_step "Enabling services"
systemctl enable horse-cam-connect.service
systemctl enable horse-cam-viewer.service

log_step "Verifying VA-API (vainfo)"
if command -v vainfo >/dev/null 2>&1; then
    if vainfo; then
        echo "VA-API check: OK"
    else
        echo "VA-API check: vainfo ran but reported issues."
        echo "Review output above."
    fi
else
    echo "VA-API check: 'vainfo' is not installed, skipping runtime verification."
fi

log_step "Setup complete"
echo "Horse Cam viewer setup completed successfully."
echo "Next steps:"
echo "  1. Review /etc/horse-cam/horse-cam.conf"
echo "  2. Reboot the tablet: reboot"
echo "  3. Check services after boot: systemctl status horse-cam-connect.service horse-cam-viewer.service"
