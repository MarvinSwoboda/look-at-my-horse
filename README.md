# Horse Trailer Camera System

Live video streaming from a Raspberry Pi camera in a horse trailer to a tablet in the tow vehicle.

## Hardware
- Raspberry Pi Zero 2W (with external antenna mod)
- Raspberry Pi Camera Module 3 Wide NoIR
- Dell Venue 8 Pro 3845 (Intel Atom Z3735G, 1GB RAM)

## How It Works
- Pi acts as WiFi AP ("HorseTrailerCam"), tablet auto-connects
- Pi captures video with hardware H.264 encoding, streams via RTP/UDP
- Tablet receives and decodes with VA-API hardware acceleration
- Python GTK4 kiosk app on Wayland/Weston
- Adaptive bitrate: automatically adjusts resolution based on signal strength
- Hybrid zoom/pan: instant client-side preview, server-side crop after 5s idle

## Quick Start

### Pi Setup
1. Flash Raspberry Pi OS Lite (Bookworm) to SD card
2. Enable camera interface in raspi-config
3. Clone this repo
4. Run `sudo bash pi/setup.sh`
5. Edit WiFi credentials in `/etc/horse-cam/horse-cam.conf` if desired
6. Reboot

### Tablet Setup
1. Install Ubuntu 22.04 Server on Dell Venue 8 Pro
2. Install Weston: `sudo apt install weston`
3. Clone this repo
4. Run `sudo bash viewer/setup.sh`
5. Edit WiFi credentials to match Pi's config
6. Reboot

### Usage
- Power on the Pi first (it creates the WiFi AP)
- Power on the tablet (it auto-connects and launches viewer)
- Tap "Start Stream" on the Home page
- Use +/- buttons to zoom, arrow buttons to pan
- Tap Back to return to Home page
- Tap Shutdown to power off the tablet

## Configuration
All settings in `/etc/horse-cam/horse-cam.conf`:
- WiFi SSID and password
- Quality profiles (resolution, bitrate, framerate)
- Signal thresholds for adaptive switching
- Zoom/pan step sizes and debounce delay

## Quality Profiles
| Profile | Signal | Resolution | Bitrate | FPS |
|---------|--------|------------|---------|-----|
| High | > -60 dBm | 1280x720 | 2 Mbps | 25 |
| Medium | -60 to -70 | 854x480 | 1 Mbps | 20 |
| Low | -70 to -80 | 640x360 | 500 Kbps | 15 |
| Survival | < -80 dBm | 320x240 | 200 Kbps | 10 |

## Architecture
The system is split across two devices:
- Pi AP + control stack: NetworkManager brings up the WiFi AP and keeps the camera network available in the trailer.
- Stream controller: A Python controller on the Pi manages camera settings, starts/stops streaming, monitors link quality, and switches quality profiles.
- TCP control protocol: The viewer sends control commands (start/stop stream, zoom, pan, reset, profile-related requests) over a lightweight TCP channel to the Pi.
- RTP video transport: H.264 video is encoded on the Pi and sent over UDP/RTP for low-latency delivery.
- GStreamer pipelines: The Pi side builds an H.264 RTP sender pipeline; the tablet side builds a low-latency receiver/decoder pipeline using VA-API when available.
- GTK4 viewer: A fullscreen Wayland/Weston kiosk app provides touch controls, status, and keyboard shortcuts.

## Keyboard Shortcuts
| Key | Action |
|-----|--------|
| + | Zoom in |
| - | Zoom out |
| <- -> ^ v | Pan |
| 0 | Reset zoom/pan |
| Escape/q | Back to home |

## Development Setup

For development, connect the Pi to your Mac via USB (data port). The Pi runs as a USB Ethernet gadget, giving you SSH access while the WiFi AP stays active for the tablet.

```
Mac (10.55.0.2) ──USB──> Pi (10.55.0.1) ──WiFi AP──> Tablet (10.42.0.x)
```

1. Run `sudo bash pi/dev-setup.sh` on the Pi, reboot
2. Connect Pi USB data port to Mac
3. SSH to Pi: `ssh pi@10.55.0.1`
4. SSH to tablet (via Pi): `ssh cam@10.42.0.2`

Full instructions: [docs/dev-setup.md](docs/dev-setup.md)

### Copilot SSH Access
MCP SSH servers are configured in `.vscode/mcp.json` for agent-assisted debugging on both devices.

## Troubleshooting
See [docs/troubleshooting.md](docs/troubleshooting.md)

## License
MIT
