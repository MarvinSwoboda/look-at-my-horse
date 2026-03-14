# Horse Trailer Camera System - Copilot Instructions

## Project Overview
Live camera streaming system: Raspberry Pi Zero 2W (camera, in horse trailer) → Dell Venue 8 Pro tablet (viewer, in tow vehicle car cabin).

## Device Access

### Development Network Topology
```
Mac (dev machine)
  │ USB Ethernet (CDC ECM gadget)
  │ IP: 10.55.0.2 (DHCP from Pi)
  │
  ├── Pi Zero 2W (10.55.0.1 on usb0)
  │     │ WiFi AP: "HorseTrailerCam" (wlan0)
  │     │ IP: 10.42.0.1
  │     │
  │     └── Dell Venue 8 Pro (10.42.0.x on wlan0)
  │           User: cam
```

### SSH Access
- **Pi**: `ssh pi@10.55.0.1`
- **Tablet**: `ssh cam@10.42.0.2` (routed through Pi)

### MCP SSH Servers
Two SSH MCP servers are configured in `.vscode/mcp.json`:
- `pi-ssh` — connects to Pi at 10.55.0.1
- `tablet-ssh` — connects to tablet at 10.42.0.2 (via Pi routing)

## Project Structure
- `pi/` — Raspberry Pi files (stream controller, AP setup, config)
- `viewer/` — Tablet viewer app (GTK4, GStreamer, config)
- `docs/` — Documentation

## Key Services
### Pi
- `horse-cam-ap.service` — WiFi Access Point
- `horse-cam-stream.service` — Stream controller daemon
- Logs: `journalctl -u horse-cam-stream -f`

### Tablet  
- `horse-cam-connect.service` — WiFi auto-connect
- `horse-cam-viewer.service` — GTK4 viewer kiosk app
- Logs: `journalctl -u horse-cam-viewer -f`

## Debugging Commands
### Pi
- Camera check: `rpicam-hello --list-cameras`
- Manual stream test: `rpicam-vid -t 10000 -o test.h264 --width 1280 --height 720`
- WiFi clients: `iw dev wlan0 station dump`
- Health check: `horse-cam-health.sh`
- Service logs: `journalctl -u horse-cam-stream -f`

### Tablet
- VA-API check: `vainfo`
- GStreamer test: `gst-launch-1.0 videotestsrc ! autovideosink`
- Test receive pipeline: `gst-launch-1.0 udpsrc port=5000 caps="application/x-rtp,media=video,encoding-name=H264,clock-rate=90000,payload=96" ! rtph264depay ! h264parse ! vaapih264dec ! autovideosink`
- Service logs: `journalctl -u horse-cam-viewer -f`

## Tech Stack
- Python 3, GTK4 (PyGObject), GStreamer, Wayland/Weston
- rpicam-vid for camera capture + HW H.264 encoding
- VA-API for HW H.264 decoding on Intel Atom
- RTP/UDP for video transport, TCP for control
- NetworkManager for WiFi AP and client

## Configuration
All config in `/etc/horse-cam/horse-cam.conf` on both devices.
Source files in `pi/config/horse-cam.conf` and `viewer/config/horse-cam.conf`.
