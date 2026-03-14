# Troubleshooting

## No video / black screen
- Check camera detected: `rpicam-hello --list-cameras`
- Check Pi services: `systemctl status horse-cam-stream`
- Check UDP port: `ss -lnup | grep 5000`
- Check GStreamer on tablet: test with `gst-launch-1.0 videotestsrc ! autovideosink`

## High latency (> 1 second)
- Check signal strength (shown in viewer status)
- Move devices closer if possible
- System may be using software decode: check `vainfo` for VA-API support
- Check CPU usage: `top` - if `avdec_h264` is using high CPU, VA-API isn't working

## Connection keeps dropping
- Check signal: `iw dev wlan0 station dump` on Pi
- External antenna properly connected?
- Too many WiFi networks on same channel? Try changing `WIFI_CHANNEL` in config
- Check for interference from trailer metal

## Touch not working
- Verify in Weston: `weston-info` should show touch device
- Check user is in `input` group: `groups cam`
- Try `weston-touch-calibrator` for calibration

## VA-API decode not working
- Check: `vainfo` should show H264 decode profiles
- Install driver: `sudo apt install i965-va-driver`
- Viewer falls back to software decode automatically (check logs: `journalctl -u horse-cam-viewer`)

## Pi overheating
- Check temp: `cat /sys/class/thermal/thermal_zone0/temp` (divide by 1000 for degrees C)
- System auto-throttles at 80 degrees C
- Consider adding a small heatsink
- Health check warns at 75 degrees C

## WiFi AP won't start
- Check NM: `nmcli device status`
- Check wlan0 exists: `ip link show wlan0`
- Restart: `sudo systemctl restart horse-cam-ap`
- Logs: `journalctl -u horse-cam-ap`

## Stream controller won't start
- Logs: `journalctl -u horse-cam-stream -f`
- Manual test: `python3 /usr/local/bin/stream-controller.py`
- Check port not in use: `ss -tlnp | grep 5001`

## Viewer won't launch on Weston
- Check Weston running: `systemctl status weston` or `ps aux | grep weston`
- Check `WAYLAND_DISPLAY`: `echo $WAYLAND_DISPLAY` (should be `wayland-0`)
- Check `XDG_RUNTIME_DIR`: should be `/run/user/1000`
- Manual test: `WAYLAND_DISPLAY=wayland-0 python3 /usr/local/bin/horse-cam-viewer.py`
