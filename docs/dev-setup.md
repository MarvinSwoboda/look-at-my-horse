# Development Setup

How to set up the dev environment for testing the horse trailer camera system.

## Network Topology

In dev mode, your Mac connects to the Pi via USB, and the Pi runs its WiFi AP for the tablet — identical to production:

```
Mac (your dev machine)
├── USB cable to Pi Zero 2W data port
│   Interface: CDC ECM (USB Ethernet)
│   Mac IP: 10.55.0.2 (auto via DHCP) 
│   Pi IP: 10.55.0.1 (usb0)
│
Pi Zero 2W
├── wlan0: WiFi AP "HorseTrailerCam" (10.42.0.1)
│   └── Tablet connects here (10.42.0.x)
└── usb0: USB gadget ethernet (10.55.0.1)
    └── Mac connects here
```

The Pi forwards traffic between usb0 and wlan0, so your Mac can reach the tablet through the Pi.

## Prerequisites

- Raspberry Pi Zero 2W with RPi OS Lite (Bookworm) and camera working
- Dell Venue 8 Pro with Ubuntu 22.04 and Weston
- USB data cable (micro USB to USB-A/C) — NOT a charge-only cable
- Both setup scripts already run (`pi/setup.sh` and `viewer/setup.sh`)

## Step 1: Enable USB Gadget Mode on Pi

```bash
# On the Pi (via existing SSH or direct console)
cd /path/to/look-at-my-horse
sudo bash pi/dev-setup.sh
# Reboot when prompted
```

After reboot, connect the Pi's USB data port to your Mac.

## Step 2: Verify Mac Connection

On macOS, a new network interface appears automatically (CDC ECM / RNDIS Gadget):

```bash
# Check the new interface
ifconfig | grep -A5 "10.55.0"

# You should see 10.55.0.2 assigned via DHCP
```

If no IP is assigned, manually configure:
```bash
# Find the interface name (usually en5 or similar)
networksetup -listallhardwareports | grep -A1 "RNDIS"
# Set static IP
sudo ifconfig enX 10.55.0.2 netmask 255.255.255.0 up
sudo route add -net 10.42.0.0/24 10.55.0.1
```

## Step 3: SSH Into Devices

```bash
# SSH to Pi
ssh pi@10.55.0.1

# SSH to tablet (routed through Pi)
ssh cam@10.42.0.2
```

### Set up SSH keys (optional, recommended)
```bash
# Copy your key to Pi
ssh-copy-id pi@10.55.0.1

# Copy your key to tablet (via Pi routing)
ssh-copy-id cam@10.42.0.2
```

## Step 4: Deploy Code Changes

After editing code on your Mac:

```bash
# Deploy to Pi
scp pi/stream-controller.py pi@10.55.0.1:/usr/local/bin/stream-controller.py
ssh pi@10.55.0.1 'sudo systemctl restart horse-cam-stream'

# Deploy to tablet
scp viewer/horse-cam-viewer.py cam@10.42.0.2:/usr/local/bin/horse-cam-viewer.py  
scp viewer/stream_client.py cam@10.42.0.2:/usr/local/lib/horse-cam/stream_client.py
ssh cam@10.42.0.2 'sudo systemctl restart horse-cam-viewer'
```

## Step 5: Monitor Logs

```bash
# Pi stream controller logs
ssh pi@10.55.0.1 'journalctl -u horse-cam-stream -f'

# Tablet viewer logs  
ssh cam@10.42.0.2 'journalctl -u horse-cam-viewer -f'

# Both in split terminal
# Terminal 1: ssh pi@10.55.0.1 'journalctl -u horse-cam-stream -f'
# Terminal 2: ssh cam@10.42.0.2 'journalctl -u horse-cam-viewer -f'
```

## Copilot Agent SSH Access

MCP SSH servers are configured in `.vscode/mcp.json` for Copilot agents to connect to both devices:

- `pi-ssh` — Connects to Pi at 10.55.0.1
- `tablet-ssh` — Connects to tablet at 10.42.0.2

### Setup
1. Ensure `npx` is available (Node.js installed)
2. SSH keys configured (agents use `~/.ssh/id_ed25519`)
3. Open VS Code in this project
4. MCP servers auto-start when needed

### Usage
Ask any Copilot agent to check device status, view logs, or run commands on the Pi or tablet. The agent will use the appropriate MCP SSH server.

## Troubleshooting

### Mac doesn't see USB interface
- Verify using USB DATA port on Pi (not PWR)
- Verify cable supports data (not charge-only) 
- Check `dmesg` on Pi for USB gadget errors: `dmesg | grep dwc2`
- Verify modules loaded: `lsmod | grep g_ether`

### Can't reach tablet from Mac
- Verify Pi forwarding: `cat /proc/sys/net/ipv4/ip_forward` (should be 1)
- Check iptables: `sudo iptables -t nat -L`
- Check tablet IP: On Pi, run `iw dev wlan0 station dump` or `arp -a`
- Manually add route on Mac: `sudo route add -net 10.42.0.0/24 10.55.0.1`

### DHCP not working on Mac
- Check dnsmasq on Pi: `systemctl status horse-cam-usb-gadget`
- Check usb0 exists: `ip link show usb0` on Pi
- Manually configure Mac IP: `sudo ifconfig enX 10.55.0.2/24 up`
