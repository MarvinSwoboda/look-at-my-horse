#!/bin/bash

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

step() {
  echo "[dev-setup] $*"
}

fail() {
  echo "[dev-setup][error] $*" >&2
  exit 1
}

ensure_line_in_file() {
  local file_path="$1"
  local line="$2"

  touch "$file_path"
  if ! grep -Fxq "$line" "$file_path"; then
    echo "$line" >> "$file_path"
  fi
}

step "1/12: Checking for root privileges"
if [[ "$(id -u)" -ne 0 ]]; then
  fail "This script must be run as root (try: sudo ./dev-setup.sh)"
fi

step "2/12: Enabling dwc2 overlay in /boot/firmware/config.txt"
if [[ ! -f /boot/firmware/config.txt ]]; then
  fail "/boot/firmware/config.txt not found"
fi
ensure_line_in_file /boot/firmware/config.txt "dtoverlay=dwc2"

step "3/12: Ensuring kernel modules are listed in /etc/modules"
ensure_line_in_file /etc/modules "dwc2"
ensure_line_in_file /etc/modules "g_ether"

step "4/12: Creating or updating NetworkManager connection usb-dev (usb0 static IP)"
if nmcli -t -f NAME connection show | grep -Fxq "usb-dev"; then
  nmcli connection modify usb-dev \
    connection.type ethernet \
    connection.interface-name usb0 \
    ipv4.addresses 10.55.0.1/24 \
    ipv4.method manual \
    connection.autoconnect yes \
    ipv6.method ignore
else
  nmcli connection add type ethernet con-name usb-dev ifname usb0 \
    ipv4.addresses 10.55.0.1/24 \
    ipv4.method manual \
    connection.autoconnect yes \
    ipv6.method ignore
fi

step "5/12: Enabling IPv4 forwarding persistently"
cat > /etc/sysctl.d/99-horse-cam-dev.conf <<'EOF'
net.ipv4.ip_forward=1
EOF
sysctl -p /etc/sysctl.d/99-horse-cam-dev.conf

step "6/12: Applying NAT and forwarding rules (usb0 -> wlan0)"
if ! iptables -t nat -C POSTROUTING -o wlan0 -j MASQUERADE 2>/dev/null; then
  iptables -t nat -A POSTROUTING -o wlan0 -j MASQUERADE
fi
if ! iptables -C FORWARD -i usb0 -o wlan0 -j ACCEPT 2>/dev/null; then
  iptables -A FORWARD -i usb0 -o wlan0 -j ACCEPT
fi
if ! iptables -C FORWARD -i wlan0 -o usb0 -m state --state ESTABLISHED,RELATED -j ACCEPT 2>/dev/null; then
  iptables -A FORWARD -i wlan0 -o usb0 -m state --state ESTABLISHED,RELATED -j ACCEPT
fi

step "7/12: Installing iptables-persistent if needed and saving rules"
if ! dpkg -s iptables-persistent >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y iptables-persistent
fi
mkdir -p /etc/iptables
iptables-save > /etc/iptables/rules.v4

step "8/12: Installing dnsmasq for USB DHCP"
if ! dpkg -s dnsmasq >/dev/null 2>&1; then
  apt-get update
  apt-get install -y dnsmasq
fi
mkdir -p /etc/horse-cam
mkdir -p /etc/dnsmasq.d
cp "$SCRIPT_DIR/config/usb-gadget-dhcp.conf" /etc/horse-cam/usb-gadget-dhcp.conf
cp "$SCRIPT_DIR/config/usb-gadget-dhcp.conf" /etc/dnsmasq.d/usb-gadget.conf

step "9/12: Installing and enabling USB gadget DHCP service"
cp "$SCRIPT_DIR/config/horse-cam-usb-gadget.service" /etc/systemd/system/horse-cam-usb-gadget.service
systemctl daemon-reload
systemctl enable horse-cam-usb-gadget.service
systemctl restart horse-cam-usb-gadget.service || true

step "10/12: Bringing up usb-dev connection if usb0 is present"
if ip link show usb0 >/dev/null 2>&1; then
  nmcli connection up usb-dev || true
fi

step "11/12: Setup complete"
echo
echo "USB Gadget mode enabled!"
echo
echo "After reboot:"
echo "- Connect Pi USB data port to Mac with a USB cable"
echo "- Mac will see a new network interface (CDC ECM)"
echo "- Pi will be at: 10.55.0.1"
echo "- Mac will get: 10.55.0.2 (via DHCP)"
echo "- SSH to Pi: ssh pi@10.55.0.1"
echo "- SSH to tablet (through Pi): ssh cam@10.42.0.x"
echo
echo "The WiFi AP is still active on wlan0."
echo "Reboot now to activate USB gadget mode."
echo

step "12/12: Reboot prompt"
read -r -p "Reboot now? [y/N]: " reboot_choice
if [[ "$reboot_choice" =~ ^[Yy]$ ]]; then
  reboot
else
  echo "Reboot skipped. Run 'sudo reboot' when ready."
fi
