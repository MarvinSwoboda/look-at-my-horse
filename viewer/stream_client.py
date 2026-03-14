#!/usr/bin/env python3
"""Horse camera stream client.

This module provides a GTK/GLib-friendly client that:
- Connects to the Pi stream controller over TCP
- Starts/stops a GStreamer RTP receive pipeline
- Delivers decoded frames to the UI callback on the GLib main thread
- Handles ping/reader/reconnect background loops
- Supports hybrid zoom/pan (instant client crop + deferred server ROI)
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional

import gi  # pyright: ignore[reportMissingImports]

# GI imports must be version-pinned before loading modules.
gi.require_version("GLib", "2.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")

from gi.repository import Gdk, GdkPixbuf, GLib, Gst, GstApp  # pyright: ignore[reportMissingImports]

Gst.init(None)

LOGGER = logging.getLogger(__name__)


class StreamClient:
    def __init__(
        self,
        pi_host: str,
        stream_port: int,
        control_port: int,
        on_frame: Callable[[Any], None],
        on_status_change: Callable[[Dict[str, Any]], None],
        on_signal_update: Callable[[int], None],
    ):
        """
        pi_host: Pi IP address (10.42.0.1)
        stream_port: UDP port for RTP (5000)
        control_port: TCP port for control (5001)
        on_frame: callback(GdkPixbuf or GdkTexture) called per frame
        on_status_change: callback(status_dict) for connection/quality changes
        on_signal_update: callback(signal_dbm) for signal strength
        """
        self.pi_host = pi_host
        self.stream_port = int(stream_port)
        self.control_port = int(control_port)
        self.on_frame = on_frame
        self.on_status_change = on_status_change
        self.on_signal_update = on_signal_update

        # Runtime/config state
        self.config = self._load_config("/etc/horse-cam/horse-cam.conf")
        self._ping_interval = int(self.config.get("PING_INTERVAL", 5))
        self._ping_timeout = int(self.config.get("PING_TIMEOUT", 15))

        # Connection and lifecycle control
        self._sock: Optional[socket.socket] = None
        self._sock_file = None
        self._sock_lock = threading.Lock()
        self._running = False
        self._connected = False
        self._streaming = False
        self._reconnecting = False

        self._tcp_reader_thread: Optional[threading.Thread] = None
        self._ping_thread: Optional[threading.Thread] = None
        self._reconnect_thread: Optional[threading.Thread] = None

        self._stop_event = threading.Event()
        self._connection_lost_event = threading.Event()
        self._last_rx_ts = 0.0

        # GStreamer objects
        self._pipeline: Optional[Gst.Pipeline] = None
        self._appsink: Optional[GstApp.AppSink] = None
        self._crop_element: Optional[Gst.Element] = None
        self._bus: Optional[Gst.Bus] = None
        self._decoder_name = "vaapih264dec"

        # Video state
        self._video_width = 0
        self._video_height = 0
        self._last_frame_ts = 0.0

        # Shared status payload for UI
        self._status: Dict[str, Any] = {
            "connected": False,
            "streaming": False,
            "quality": "survival",
            "width": 0,
            "height": 0,
            "bitrate": 0,
            "reconnecting": False,
        }

    # -----------------------------
    # Public API
    # -----------------------------

    def connect(self) -> bool:
        """Connect TCP to the Pi, send START, and start receiver pipeline."""
        if self._running:
            LOGGER.debug("connect() called while already running")
            return True

        self._running = True
        self._stop_event.clear()
        self._connection_lost_event.clear()

        if not self._connect_tcp_once():
            self._running = False
            self._emit_status(connected=False, reconnecting=False)
            return False

        # START command includes viewer IP so the Pi can target RTP if needed.
        client_ip = self._get_local_ip(self.pi_host)
        self._send_command(f"START {client_ip} {self.stream_port}")

        if not self.start_pipeline():
            LOGGER.error("Failed to start GStreamer pipeline after TCP connect")
            self._mark_connection_lost("pipeline-start-failed")
            self._ensure_reconnect_thread()
            return False

        self._ensure_reader_thread()
        self._ensure_ping_thread()
        self._ensure_reconnect_thread()

        self._emit_status(connected=True, streaming=True, reconnecting=False)
        return True

    def disconnect(self) -> None:
        """Send STOP, stop all loops, and tear down TCP + pipeline."""
        if not self._running and not self._connected and self._pipeline is None:
            return

        self._running = False
        self._stop_event.set()
        self._connection_lost_event.clear()

        try:
            self._send_command("STOP")
        except Exception:
            LOGGER.debug("STOP command could not be sent", exc_info=True)

        self.stop_pipeline()
        self._close_socket()

        self._join_thread(self._tcp_reader_thread)
        self._join_thread(self._ping_thread)
        self._join_thread(self._reconnect_thread)

        self._tcp_reader_thread = None
        self._ping_thread = None
        self._reconnect_thread = None

        self._emit_status(connected=False, streaming=False, reconnecting=False)

    def start_pipeline(self) -> bool:
        """Build and start GStreamer pipeline with VA-API fallback."""
        self.stop_pipeline()

        for decoder in ("vaapih264dec", "avdec_h264"):
            LOGGER.info("Attempting receiver pipeline with decoder=%s", decoder)
            if self._build_and_start_pipeline(decoder):
                self._decoder_name = decoder
                self._streaming = True
                self._emit_status(streaming=True)
                return True

        self._streaming = False
        self._emit_status(streaming=False)
        return False

    def stop_pipeline(self) -> None:
        """Stop and release the active GStreamer pipeline."""
        self._streaming = False

        if self._appsink is not None:
            try:
                self._appsink.disconnect_by_func(self._on_new_sample)
            except Exception:
                pass
            self._appsink = None

        if self._bus is not None:
            try:
                self._bus.remove_signal_watch()
            except Exception:
                pass
            self._bus = None

        if self._pipeline is not None:
            try:
                self._pipeline.set_state(Gst.State.NULL)
            except Exception:
                LOGGER.debug("Failed to set pipeline to NULL", exc_info=True)

        self._pipeline = None
        self._crop_element = None

        self._video_width = 0
        self._video_height = 0

        self._emit_status(streaming=False, width=0, height=0)

    def set_client_crop(self, zoom_level: float, pan_x: float, pan_y: float) -> None:
        """
        zoom_level: 1.0 = no zoom, 2.0 = 2x zoom, etc.
        pan_x, pan_y: normalized offset from center (-0.5 to 0.5)
        """
        if not self._crop_element or not self._video_width or not self._video_height:
            return

        zoom_level = max(1.0, float(zoom_level))
        pan_x = max(-0.5, min(0.5, float(pan_x)))
        pan_y = max(-0.5, min(0.5, float(pan_y)))

        crop_w = int(self._video_width * (1.0 - 1.0 / zoom_level))
        crop_h = int(self._video_height * (1.0 - 1.0 / zoom_level))

        offset_x = int(pan_x * self._video_width / zoom_level)
        offset_y = int(pan_y * self._video_height / zoom_level)

        left = max(0, crop_w // 2 + offset_x)
        right = max(0, crop_w // 2 - offset_x)
        top = max(0, crop_h // 2 + offset_y)
        bottom = max(0, crop_h // 2 - offset_y)

        # Keep videocrop values valid for current frame size.
        left, right = self._clamp_crop_pair(left, right, self._video_width)
        top, bottom = self._clamp_crop_pair(top, bottom, self._video_height)

        self._crop_element.set_property("left", left)
        self._crop_element.set_property("right", right)
        self._crop_element.set_property("top", top)
        self._crop_element.set_property("bottom", bottom)

    def request_server_roi(self, x: int, y: int, w: int, h: int) -> bool:
        """Send ROI command to Pi stream controller over TCP."""
        x = max(0, int(x))
        y = max(0, int(y))
        w = max(1, int(w))
        h = max(1, int(h))
        return self._send_command(f"ROI {x} {y} {w} {h}")

    # -----------------------------
    # GStreamer callbacks
    # -----------------------------

    def _on_new_sample(self, appsink: GstApp.AppSink) -> Gst.FlowReturn:
        sample = appsink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK

        try:
            buffer = sample.get_buffer()
            caps = sample.get_caps()
            if not buffer or not caps:
                return Gst.FlowReturn.OK

            struct = caps.get_structure(0)
            width = struct.get_value("width")
            height = struct.get_value("height")
            if not width or not height:
                return Gst.FlowReturn.OK

            self._video_width = int(width)
            self._video_height = int(height)
            self._emit_status(width=self._video_width, height=self._video_height)

            ok, map_info = buffer.map(Gst.MapFlags.READ)
            if not ok:
                return Gst.FlowReturn.OK

            try:
                frame_bytes = bytes(map_info.data)
            finally:
                buffer.unmap(map_info)

            stride = self._video_width * 4
            glib_bytes = GLib.Bytes.new(frame_bytes)
            pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
                glib_bytes,
                GdkPixbuf.Colorspace.RGB,
                True,
                8,
                self._video_width,
                self._video_height,
                stride,
            )

            frame_obj: Any = pixbuf
            try:
                frame_obj = Gdk.Texture.new_for_pixbuf(pixbuf)
            except Exception:
                # GdkTexture creation can fail on some runtime combinations.
                pass

            self._last_frame_ts = time.time()
            GLib.idle_add(self._deliver_frame, frame_obj)
        except Exception:
            LOGGER.exception("Failed to process incoming sample")

        return Gst.FlowReturn.OK

    def _on_bus_message(self, _bus: Gst.Bus, message: Gst.Message) -> None:
        msg_type = message.type

        if msg_type == Gst.MessageType.ERROR:
            err, dbg = message.parse_error()
            LOGGER.error("Pipeline error: %s (debug=%s)", err, dbg)
            self._streaming = False
            self._emit_status(streaming=False)
            self._mark_connection_lost("pipeline-error")
            return

        if msg_type == Gst.MessageType.EOS:
            LOGGER.warning("Pipeline EOS received")
            self._streaming = False
            self._emit_status(streaming=False)
            self._mark_connection_lost("pipeline-eos")
            return

        if msg_type == Gst.MessageType.STATE_CHANGED and message.src == self._pipeline:
            old, new, _pending = message.parse_state_changed()
            LOGGER.debug("Pipeline state changed: %s -> %s", old.value_nick, new.value_nick)

    # -----------------------------
    # TCP and background loops
    # -----------------------------

    def _tcp_reader_loop(self) -> None:
        LOGGER.info("TCP reader loop started")
        while not self._stop_event.is_set() and self._running:
            try:
                sock_file = self._sock_file
                if sock_file is None:
                    raise OSError("socket file missing")

                line = sock_file.readline()
                if not line:
                    raise ConnectionError("TCP control socket closed by peer")

                self._last_rx_ts = time.time()
                self._handle_server_message(line.strip())
            except (socket.timeout, TimeoutError):
                continue
            except Exception:
                LOGGER.warning("TCP reader loop lost connection", exc_info=True)
                self._mark_connection_lost("tcp-reader")
                return

    def _ping_loop(self) -> None:
        LOGGER.info("Ping loop started")
        while not self._stop_event.is_set() and self._running:
            now = time.time()

            if self._connected and self._last_rx_ts and (now - self._last_rx_ts) > self._ping_timeout:
                LOGGER.warning("Ping timeout exceeded (%ss)", self._ping_timeout)
                self._mark_connection_lost("ping-timeout")
                return

            if self._connected:
                ok = self._send_command("PING")
                if not ok:
                    self._mark_connection_lost("ping-send")
                    return

            self._stop_event.wait(self._ping_interval)

    def _reconnect_loop(self) -> None:
        LOGGER.info("Reconnect loop started")
        backoff_seconds = 1.0

        while not self._stop_event.is_set() and self._running:
            if not self._connection_lost_event.wait(timeout=0.5):
                continue

            if self._stop_event.is_set() or not self._running:
                break

            self._reconnecting = True
            self._emit_status(reconnecting=True, connected=False, streaming=False)

            # Ensure previous resources are fully down before reconnect attempt.
            self.stop_pipeline()
            self._close_socket()

            while not self._stop_event.is_set() and self._running:
                LOGGER.info("Reconnect attempt to %s:%s", self.pi_host, self.control_port)
                if self._connect_tcp_once():
                    client_ip = self._get_local_ip(self.pi_host)
                    self._send_command(f"START {client_ip} {self.stream_port}")

                    if self.start_pipeline():
                        self._ensure_reader_thread()
                        self._ensure_ping_thread()
                        self._connection_lost_event.clear()
                        self._reconnecting = False
                        self._emit_status(connected=True, streaming=True, reconnecting=False)
                        backoff_seconds = 1.0
                        break

                    LOGGER.error("Reconnect TCP worked, but pipeline failed")
                    self._close_socket()

                sleep_for = min(backoff_seconds, 10.0)
                self._stop_event.wait(sleep_for)
                backoff_seconds = min(backoff_seconds * 2.0, 10.0)

        LOGGER.info("Reconnect loop exited")

    # -----------------------------
    # Internal helpers
    # -----------------------------

    def _build_and_start_pipeline(self, decoder: str) -> bool:
        pipeline_desc = (
            f'udpsrc port={self.stream_port} '
            'caps="application/x-rtp,media=video,encoding-name=H264,clock-rate=90000,payload=96" '
            '! rtph264depay '
            '! h264parse '
            f'! {decoder} '
            '! videoconvert '
            '! videocrop name=crop '
            '! videoscale '
            '! video/x-raw,format=RGBA '
            '! appsink name=sink emit-signals=true max-buffers=2 drop=true sync=false'
        )

        try:
            pipeline = Gst.parse_launch(pipeline_desc)
            if not isinstance(pipeline, Gst.Pipeline):
                LOGGER.error("Parsed object is not a Gst.Pipeline")
                return False

            appsink = pipeline.get_by_name("sink")
            crop = pipeline.get_by_name("crop")
            if appsink is None or crop is None:
                LOGGER.error("Pipeline missing required elements (sink/crop)")
                pipeline.set_state(Gst.State.NULL)
                return False

            self._pipeline = pipeline
            self._appsink = appsink
            self._crop_element = crop

            appsink.set_property("emit-signals", True)
            appsink.connect("new-sample", self._on_new_sample)

            self._bus = pipeline.get_bus()
            if self._bus is not None:
                self._bus.add_signal_watch()
                self._bus.connect("message", self._on_bus_message)

            state_ret = pipeline.set_state(Gst.State.PLAYING)
            if state_ret == Gst.StateChangeReturn.FAILURE:
                LOGGER.error("Pipeline failed to enter PLAYING with decoder=%s", decoder)
                self.stop_pipeline()
                return False

            # Wait briefly to catch startup failures for decoder fallback logic.
            waited_state = pipeline.get_state(2 * Gst.SECOND)
            if waited_state.state == Gst.State.NULL:
                LOGGER.error("Pipeline stayed in NULL state with decoder=%s", decoder)
                self.stop_pipeline()
                return False

            LOGGER.info("Pipeline started with decoder=%s", decoder)
            return True
        except Exception:
            LOGGER.exception("Failed to construct/start pipeline with decoder=%s", decoder)
            self.stop_pipeline()
            return False

    def _connect_tcp_once(self) -> bool:
        try:
            sock = socket.create_connection((self.pi_host, self.control_port), timeout=5.0)
            sock.settimeout(1.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            with self._sock_lock:
                self._sock = sock
                self._sock_file = sock.makefile("r", encoding="utf-8", newline="\n")

            self._connected = True
            self._last_rx_ts = time.time()
            LOGGER.info("Connected to control TCP %s:%s", self.pi_host, self.control_port)
            self._emit_status(connected=True)
            return True
        except Exception:
            LOGGER.warning("Failed to connect TCP to %s:%s", self.pi_host, self.control_port, exc_info=True)
            self._connected = False
            self._emit_status(connected=False)
            return False

    def _send_command(self, command: str) -> bool:
        payload = (command.strip() + "\n").encode("utf-8")

        with self._sock_lock:
            if self._sock is None:
                LOGGER.debug("Cannot send command without TCP socket: %s", command)
                return False

            try:
                self._sock.sendall(payload)
                return True
            except Exception:
                LOGGER.warning("Failed to send command: %s", command, exc_info=True)
                self._connected = False
                self._emit_status(connected=False)
                return False

    def _handle_server_message(self, line: str) -> None:
        if not line:
            return

        LOGGER.debug("TCP <- %s", line)
        tokens = line.split()
        if not tokens:
            return

        cmd = tokens[0].upper()

        if cmd in ("PONG", "OK"):
            return

        if cmd == "SIGNAL" and len(tokens) >= 2:
            try:
                signal_dbm = int(tokens[1])
                GLib.idle_add(self.on_signal_update, signal_dbm)
            except ValueError:
                LOGGER.debug("Invalid SIGNAL value: %s", line)
            return

        if cmd == "STATUS":
            parsed = self._parse_status_tokens(tokens[1:])
            if parsed:
                self._emit_status(**parsed)
            return

        if cmd == "QUALITY" and len(tokens) >= 2:
            self._emit_status(quality=tokens[1].lower())
            return

        if cmd == "RESOLUTION" and len(tokens) >= 2 and "x" in tokens[1].lower():
            try:
                width_s, height_s = tokens[1].lower().split("x", 1)
                self._emit_status(width=int(width_s), height=int(height_s))
            except ValueError:
                LOGGER.debug("Invalid RESOLUTION payload: %s", line)
            return

        if cmd == "BITRATE" and len(tokens) >= 2:
            try:
                self._emit_status(bitrate=int(tokens[1]))
            except ValueError:
                LOGGER.debug("Invalid BITRATE payload: %s", line)
            return

        if cmd == "ROI_APPLIED":
            GLib.idle_add(self.set_client_crop, 1.0, 0.0, 0.0)
            return

        if cmd in ("STARTED", "STREAMING"):
            self._emit_status(streaming=True)
            return

        if cmd in ("STOPPED", "IDLE"):
            self._emit_status(streaming=False)
            return

    def _parse_status_tokens(self, tokens: list[str]) -> Dict[str, Any]:
        """Parse STATUS payload from either key=value pairs or plain tokens."""
        parsed: Dict[str, Any] = {}

        if any("=" in token for token in tokens):
            kv: Dict[str, str] = {}
            for token in tokens:
                if "=" not in token:
                    continue
                key, val = token.split("=", 1)
                kv[key.strip().lower()] = val.strip()

            if "connected" in kv:
                parsed["connected"] = kv["connected"].lower() in ("1", "true", "yes", "on")
            if "streaming" in kv:
                parsed["streaming"] = kv["streaming"].lower() in ("1", "true", "yes", "on")
            if "quality" in kv:
                parsed["quality"] = kv["quality"].lower()
            if "width" in kv:
                try:
                    parsed["width"] = int(kv["width"])
                except ValueError:
                    pass
            if "height" in kv:
                try:
                    parsed["height"] = int(kv["height"])
                except ValueError:
                    pass
            if "bitrate" in kv:
                try:
                    parsed["bitrate"] = int(kv["bitrate"])
                except ValueError:
                    pass
            if "reconnecting" in kv:
                parsed["reconnecting"] = kv["reconnecting"].lower() in ("1", "true", "yes", "on")
            return parsed

        # Minimal positional fallback: STATUS <quality> <width>x<height> <bitrate>
        if len(tokens) >= 1:
            parsed["quality"] = tokens[0].lower()
        if len(tokens) >= 2 and "x" in tokens[1].lower():
            try:
                width_s, height_s = tokens[1].lower().split("x", 1)
                parsed["width"] = int(width_s)
                parsed["height"] = int(height_s)
            except ValueError:
                pass
        if len(tokens) >= 3:
            try:
                parsed["bitrate"] = int(tokens[2])
            except ValueError:
                pass

        return parsed

    def _emit_status(self, **updates: Any) -> None:
        self._status.update(updates)
        if "connected" in updates:
            self._connected = bool(self._status.get("connected", False))
        if "streaming" in updates:
            self._streaming = bool(self._status.get("streaming", False))
        if "reconnecting" in updates:
            self._reconnecting = bool(self._status.get("reconnecting", False))

        status_snapshot = dict(self._status)
        GLib.idle_add(self.on_status_change, status_snapshot)

    def _deliver_frame(self, frame_obj: Any) -> bool:
        try:
            self.on_frame(frame_obj)
        except Exception:
            LOGGER.exception("on_frame callback raised")
        return False

    def _mark_connection_lost(self, reason: str) -> None:
        LOGGER.warning("Connection loss detected (%s)", reason)
        self._connected = False
        self._streaming = False
        self._emit_status(connected=False, streaming=False, reconnecting=True)
        self._connection_lost_event.set()

    def _close_socket(self) -> None:
        with self._sock_lock:
            if self._sock_file is not None:
                try:
                    self._sock_file.close()
                except Exception:
                    pass
                self._sock_file = None

            if self._sock is not None:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None

        self._connected = False

    def _ensure_reader_thread(self) -> None:
        if self._tcp_reader_thread and self._tcp_reader_thread.is_alive():
            return

        self._tcp_reader_thread = threading.Thread(
            target=self._tcp_reader_loop,
            name="stream-client-tcp-reader",
            daemon=True,
        )
        self._tcp_reader_thread.start()

    def _ensure_ping_thread(self) -> None:
        if self._ping_thread and self._ping_thread.is_alive():
            return

        self._ping_thread = threading.Thread(
            target=self._ping_loop,
            name="stream-client-ping",
            daemon=True,
        )
        self._ping_thread.start()

    def _ensure_reconnect_thread(self) -> None:
        if self._reconnect_thread and self._reconnect_thread.is_alive():
            return

        self._reconnect_thread = threading.Thread(
            target=self._reconnect_loop,
            name="stream-client-reconnect",
            daemon=True,
        )
        self._reconnect_thread.start()

    def _join_thread(self, thread: Optional[threading.Thread], timeout: float = 2.0) -> None:
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def _get_local_ip(self, remote_host: str) -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((remote_host, 9))
                ip = s.getsockname()[0]
                if ip:
                    return ip
        except Exception:
            LOGGER.debug("Failed to determine local IP for START command", exc_info=True)
        return "0.0.0.0"

    def _clamp_crop_pair(self, first: int, second: int, full: int) -> tuple[int, int]:
        first = max(0, int(first))
        second = max(0, int(second))
        total = first + second
        max_total = max(0, int(full) - 2)
        if total > max_total and total > 0:
            scale = max_total / float(total)
            first = int(first * scale)
            second = int(second * scale)
        return first, second

    def _load_config(self, path: str) -> Dict[str, str]:
        values: Dict[str, str] = {}

        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue

                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip("\"'")

                    # Expand ${VAR} from previously parsed values.
                    if value.startswith("${") and value.endswith("}"):
                        ref_key = value[2:-1]
                        value = values.get(ref_key, value)

                    values[key] = value
        except FileNotFoundError:
            LOGGER.info("Config file not found: %s", path)
        except Exception:
            LOGGER.warning("Failed to parse config file: %s", path, exc_info=True)

        return values
