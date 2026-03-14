#!/usr/bin/env python3
import os
import re
import shlex
import signal
import socket
import subprocess
import threading
import time


DEFAULT_CONFIG = {
    "CONTROL_PORT": "5001",
    "STREAM_PORT": "5000",
    "PING_TIMEOUT": "15",
    "SIGNAL_CHECK_INTERVAL": "3",
    "WIFI_INTERFACE": "wlan0",
    "QUALITY_HIGH": "1280x720 2000000 25",
    "QUALITY_MEDIUM": "854x480 1000000 20",
    "QUALITY_LOW": "640x360 500000 15",
    "QUALITY_SURVIVAL": "320x240 200000 10",
    "SIGNAL_HIGH": "-60",
    "SIGNAL_MEDIUM": "-70",
    "SIGNAL_LOW": "-80",
}

DEFAULT_ROI = (0.0, 0.0, 1.0, 1.0)


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def parse_bash_config(path):
    cfg = dict(DEFAULT_CONFIG)
    if not path or not os.path.exists(path):
        return cfg

    log(f"Loading config from {path}")
    var_re = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            val = var_re.sub(lambda m: cfg.get(m.group(1), ""), val)
            cfg[key] = val

    return cfg


def find_config_path():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.environ.get("HORSE_CAM_CONFIG", ""),
        os.path.join(script_dir, "config", "horse-cam.conf"),
        os.path.join(script_dir, "horse-cam.conf"),
        "/etc/horse-cam.conf",
        "/usr/local/etc/horse-cam.conf",
        "/usr/local/bin/horse-cam.conf",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return ""


def parse_quality(raw):
    parts = raw.split()
    if len(parts) != 3 or "x" not in parts[0]:
        raise ValueError(f"Invalid quality profile: {raw}")
    width_s, height_s = parts[0].split("x", 1)
    return {
        "width": int(width_s),
        "height": int(height_s),
        "bitrate": int(parts[1]),
        "fps": int(parts[2]),
    }


class StreamController:
    def __init__(self, cfg):
        self.cfg = cfg
        self.control_port = int(cfg.get("CONTROL_PORT", "5001"))
        self.default_stream_port = int(cfg.get("STREAM_PORT", "5000"))
        self.ping_timeout = int(cfg.get("PING_TIMEOUT", "15"))
        self.signal_interval = int(cfg.get("SIGNAL_CHECK_INTERVAL", "3"))
        self.wifi_interface = cfg.get("WIFI_INTERFACE", "wlan0")

        self.signal_high = int(cfg.get("SIGNAL_HIGH", "-60"))
        self.signal_medium = int(cfg.get("SIGNAL_MEDIUM", "-70"))
        self.signal_low = int(cfg.get("SIGNAL_LOW", "-80"))

        self.quality_profiles = {
            "HIGH": parse_quality(cfg.get("QUALITY_HIGH", DEFAULT_CONFIG["QUALITY_HIGH"])),
            "MEDIUM": parse_quality(cfg.get("QUALITY_MEDIUM", DEFAULT_CONFIG["QUALITY_MEDIUM"])),
            "LOW": parse_quality(cfg.get("QUALITY_LOW", DEFAULT_CONFIG["QUALITY_LOW"])),
            "SURVIVAL": parse_quality(cfg.get("QUALITY_SURVIVAL", DEFAULT_CONFIG["QUALITY_SURVIVAL"])),
        }

        self.shutdown_event = threading.Event()
        self.state_lock = threading.Lock()
        self.send_lock = threading.Lock()
        self.proc_lock = threading.Lock()

        self.server_sock = None
        self.client_sock = None
        self.client_addr = None

        self.viewer_ip = None
        self.viewer_port = self.default_stream_port
        self.last_ping_ts = 0.0

        self.streaming = False
        self.current_quality = "HIGH"
        self.current_roi = DEFAULT_ROI
        self.last_signal_dbm = None

        self.pending_quality = None
        self.pending_quality_hits = 0

        self.rpicam_proc = None
        self.gst_proc = None

    def run(self):
        self._install_signal_handlers()
        self._start_server_socket()

        signal_thread = threading.Thread(target=self._signal_loop, name="signal-loop", daemon=True)
        monitor_thread = threading.Thread(target=self._monitor_loop, name="monitor-loop", daemon=True)
        signal_thread.start()
        monitor_thread.start()

        try:
            self._accept_loop()
        finally:
            self.shutdown()

    def _install_signal_handlers(self):
        def _handler(signum, _frame):
            log(f"Received signal {signum}, shutting down")
            self.shutdown_event.set()
            self._close_server_socket()

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)

    def _start_server_socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.control_port))
        sock.listen(1)
        sock.settimeout(1.0)
        self.server_sock = sock
        log(f"TCP control server listening on 0.0.0.0:{self.control_port}")

    def _close_server_socket(self):
        sock = self.server_sock
        self.server_sock = None
        if sock:
            try:
                sock.close()
            except Exception:
                pass

    def _accept_loop(self):
        while not self.shutdown_event.is_set():
            sock = self.server_sock
            if not sock:
                break
            try:
                conn, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            with self.state_lock:
                has_client = self.client_sock is not None

            if has_client:
                log(f"Rejecting extra client from {addr[0]}:{addr[1]} (single-client mode)")
                try:
                    conn.close()
                except Exception:
                    pass
                continue

            log(f"Viewer connected from {addr[0]}:{addr[1]}")
            conn.settimeout(1.0)
            with self.state_lock:
                self.client_sock = conn
                self.client_addr = addr
                self.last_ping_ts = time.time()

            self._client_loop(conn, addr)

    def _client_loop(self, conn, addr):
        buf = ""
        try:
            while not self.shutdown_event.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
                    continue
                except (ConnectionResetError, OSError):
                    break

                if not data:
                    break

                buf += data.decode("utf-8", errors="ignore")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if line:
                        self._handle_command(line)
        finally:
            self._on_client_disconnect(conn, addr)

    def _on_client_disconnect(self, conn, addr):
        with self.state_lock:
            current = self.client_sock
        if current is conn:
            log(f"Viewer disconnected from {addr[0]}:{addr[1]}")
            self.stop_streaming(notify=False)
            with self.state_lock:
                self.client_sock = None
                self.client_addr = None
                self.viewer_ip = None
        try:
            conn.close()
        except Exception:
            pass

    def _send_line(self, line):
        msg = (line + "\n").encode("utf-8")
        with self.state_lock:
            conn = self.client_sock
        if not conn:
            return False

        with self.send_lock:
            try:
                conn.sendall(msg)
                return True
            except OSError:
                return False

    def _handle_command(self, line):
        parts = line.split()
        cmd = parts[0].upper()

        if cmd == "PING":
            with self.state_lock:
                self.last_ping_ts = time.time()
            self._send_line("PONG")
            return

        if cmd == "STOP":
            self.stop_streaming(notify=True)
            return

        if cmd == "START":
            if len(parts) != 3:
                self._send_line("ERROR INVALID_START")
                return
            viewer_ip = parts[1]
            try:
                viewer_port = int(parts[2])
            except ValueError:
                self._send_line("ERROR INVALID_PORT")
                return

            with self.state_lock:
                self.viewer_ip = viewer_ip
                self.viewer_port = viewer_port
                self.last_ping_ts = time.time()

            if not self.start_streaming():
                self._send_line("ERROR STREAM_START_FAILED")
            return

        if cmd == "ROI":
            if len(parts) != 5:
                self._send_line("ERROR INVALID_ROI")
                return
            try:
                roi = tuple(float(p) for p in parts[1:5])
            except ValueError:
                self._send_line("ERROR INVALID_ROI")
                return
            if not self._is_valid_roi(roi):
                self._send_line("ERROR INVALID_ROI")
                return

            self.apply_roi(roi)
            return

        self._send_line("ERROR UNKNOWN_COMMAND")

    def _is_valid_roi(self, roi):
        x, y, w, h = roi
        if w <= 0.0 or h <= 0.0:
            return False
        if x < 0.0 or y < 0.0 or w > 1.0 or h > 1.0:
            return False
        if x + w > 1.0 or y + h > 1.0:
            return False
        return True

    def _pick_quality(self, signal_dbm):
        if signal_dbm is None:
            return self.current_quality
        if signal_dbm > self.signal_high:
            return "HIGH"
        if signal_dbm > self.signal_medium:
            return "MEDIUM"
        if signal_dbm > self.signal_low:
            return "LOW"
        return "SURVIVAL"

    def _signal_loop(self):
        while not self.shutdown_event.is_set():
            dbm = self._read_signal_dbm()
            if dbm is not None:
                with self.state_lock:
                    self.last_signal_dbm = dbm
                self._send_line(f"SIGNAL {dbm}")

                with self.state_lock:
                    is_streaming = self.streaming
                    current_quality = self.current_quality

                if is_streaming:
                    target = self._pick_quality(dbm)
                    if target != current_quality:
                        if self.pending_quality == target:
                            self.pending_quality_hits += 1
                        else:
                            self.pending_quality = target
                            self.pending_quality_hits = 1

                        if self.pending_quality_hits >= 2:
                            log(f"Switching quality from {current_quality} to {target} (signal={dbm} dBm)")
                            ok = self._restart_pipeline(new_quality=target)
                            if ok:
                                self.current_quality = target
                                self._announce_streaming()
                            self.pending_quality = None
                            self.pending_quality_hits = 0
                    else:
                        self.pending_quality = None
                        self.pending_quality_hits = 0

            self.shutdown_event.wait(self.signal_interval)

    def _monitor_loop(self):
        while not self.shutdown_event.is_set():
            now = time.time()
            should_timeout = False
            with self.state_lock:
                if self.client_sock is not None and self.last_ping_ts > 0:
                    if (now - self.last_ping_ts) > self.ping_timeout:
                        should_timeout = True

            if should_timeout:
                log("PING timeout reached; stopping stream")
                self.stop_streaming(notify=True)

            if self.is_streaming():
                rp, gp = self._get_procs()
                if rp is None or gp is None or rp.poll() is not None or gp.poll() is not None:
                    log("Detected pipeline failure; restarting")
                    self._restart_pipeline()

            self.shutdown_event.wait(1.0)

    def _read_signal_dbm(self):
        cmd = ["iw", "dev", self.wifi_interface, "station", "dump"]
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
                check=False,
            )
        except Exception:
            return None

        match = re.search(r"signal:\s*(-?\d+)\s*dBm", result.stdout or "")
        if not match:
            return None
        try:
            return int(match.group(1))
        except ValueError:
            return None

    def _announce_streaming(self):
        profile = self.quality_profiles[self.current_quality]
        self._send_line(
            f"STREAMING {self.current_quality} {profile['width']} {profile['height']} {profile['bitrate']}"
        )

    def _build_rpicam_cmd(self, profile, roi):
        x, y, w, h = roi
        return [
            "rpicam-vid",
            "-t",
            "0",
            "-n",
            "--inline",
            "--width",
            str(profile["width"]),
            "--height",
            str(profile["height"]),
            "--bitrate",
            str(profile["bitrate"]),
            "--framerate",
            str(profile["fps"]),
            "--profile",
            "baseline",
            "--level",
            "4",
            "--denoise",
            "cdn_off",
            "--roi",
            f"{x:.4f},{y:.4f},{w:.4f},{h:.4f}",
            "-o",
            "-",
        ]

    def _build_gst_cmd(self, viewer_ip, viewer_port):
        return [
            "gst-launch-1.0",
            "-q",
            "fdsrc",
            "blocksize=65536",
            "!",
            "h264parse",
            "!",
            "rtph264pay",
            "config-interval=1",
            "pt=96",
            "mtu=1400",
            "!",
            "udpsink",
            f"host={viewer_ip}",
            f"port={viewer_port}",
            "sync=false",
        ]

    def _start_pipeline(self, quality_name, roi):
        with self.state_lock:
            viewer_ip = self.viewer_ip
            viewer_port = self.viewer_port

        if not viewer_ip:
            log("Cannot start pipeline: viewer IP is not set")
            return False

        profile = self.quality_profiles[quality_name]
        rpicam_cmd = self._build_rpicam_cmd(profile, roi)
        gst_cmd = self._build_gst_cmd(viewer_ip, viewer_port)

        log(f"Starting rpicam-vid: {shlex.join(rpicam_cmd)}")
        log(f"Starting gst-launch-1.0: {shlex.join(gst_cmd)}")

        try:
            rp = subprocess.Popen(
                rpicam_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                shell=False,
            )
            gp = subprocess.Popen(
                gst_cmd,
                stdin=rp.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            if rp.stdout is not None:
                rp.stdout.close()
        except Exception as exc:
            log(f"Failed to spawn pipeline: {exc}")
            try:
                rp.terminate()  # type: ignore[name-defined]
            except Exception:
                pass
            return False

        time.sleep(0.35)
        if rp.poll() is not None or gp.poll() is not None:
            log(f"Pipeline died after start (rpicam={rp.poll()}, gst={gp.poll()})")
            self._stop_pipeline_processes(rp, gp)
            return False

        self.rpicam_proc = rp
        self.gst_proc = gp
        return True

    def _stop_pipeline_processes(self, rp, gp):
        for proc in (gp, rp):
            if proc is None:
                continue
            try:
                proc.terminate()
            except Exception:
                pass

        deadline = time.time() + 1.5
        for proc in (gp, rp):
            if proc is None:
                continue
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass

    def _stop_pipeline(self):
        with self.proc_lock:
            rp = self.rpicam_proc
            gp = self.gst_proc
            self.rpicam_proc = None
            self.gst_proc = None
        self._stop_pipeline_processes(rp, gp)

    def _restart_pipeline(self, new_quality=None):
        with self.proc_lock:
            quality = new_quality if new_quality else self.current_quality
            roi = self.current_roi
            self._stop_pipeline_processes(self.rpicam_proc, self.gst_proc)
            self.rpicam_proc = None
            self.gst_proc = None
            ok = self._start_pipeline(quality, roi)
            if ok:
                self.current_quality = quality
                self.streaming = True
            else:
                self.streaming = False
            return ok

    def is_streaming(self):
        with self.state_lock:
            return self.streaming

    def _get_procs(self):
        with self.proc_lock:
            return self.rpicam_proc, self.gst_proc

    def start_streaming(self):
        with self.state_lock:
            if self.streaming:
                self._announce_streaming()
                return True

        signal_dbm = self._read_signal_dbm()
        if signal_dbm is not None:
            with self.state_lock:
                self.last_signal_dbm = signal_dbm

        desired_quality = self._pick_quality(signal_dbm)
        self.current_quality = desired_quality

        ok = self._restart_pipeline(new_quality=desired_quality)
        if ok:
            with self.state_lock:
                self.last_ping_ts = time.time()
            self._announce_streaming()
            log("Streaming started")
            return True

        log("Failed to start streaming pipeline")
        return False

    def stop_streaming(self, notify=True):
        with self.state_lock:
            was_streaming = self.streaming
            self.streaming = False
        self._stop_pipeline()
        if was_streaming:
            log("Streaming stopped")
        if notify:
            self._send_line("STOPPED")

    def apply_roi(self, roi):
        with self.state_lock:
            self.current_roi = roi
            is_streaming = self.streaming

        if is_streaming:
            log(f"Applying ROI {roi}")
            if self._restart_pipeline():
                x, y, w, h = roi
                self._send_line(f"ROI_APPLIED {x:.4f} {y:.4f} {w:.4f} {h:.4f}")
            else:
                self._send_line("ERROR ROI_RESTART_FAILED")
        else:
            x, y, w, h = roi
            self._send_line(f"ROI_APPLIED {x:.4f} {y:.4f} {w:.4f} {h:.4f}")

    def shutdown(self):
        if self.shutdown_event.is_set():
            pass
        else:
            self.shutdown_event.set()

        self._close_server_socket()
        self.stop_streaming(notify=False)

        with self.state_lock:
            conn = self.client_sock
            self.client_sock = None
            self.client_addr = None

        if conn:
            try:
                conn.close()
            except Exception:
                pass

        log("Controller shutdown complete")


def main():
    cfg_path = find_config_path()
    cfg = parse_bash_config(cfg_path)
    controller = StreamController(cfg)

    try:
        controller.run()
    except Exception as exc:
        log(f"Fatal error: {exc}")
        controller.shutdown()
        raise


if __name__ == "__main__":
    main()