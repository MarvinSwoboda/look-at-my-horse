#!/usr/bin/env python3
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, '/usr/local/lib/horse-cam')

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
gi.require_version('Gst', '1.0')

try:
    gi.require_foreign('cairo')
except ImportError:
    pass

import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gst, Gtk

from stream_client import StreamClient


CSS_PATH = '/usr/local/share/horse-cam/style.css'
CONFIG_PATH = '/etc/horse-cam/horse-cam.conf'

DEFAULTS = {
    'ZOOM_STEP': 0.1,
    'PAN_STEP': 0.05,
    'ZOOM_DEBOUNCE_SECONDS': 5,
}


class HorseCamApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id='com.horsecam.viewer')
        self._window = None
        self._stack = None
        self._drawing_area = None
        self._status_label = None
        self._reconnecting_label = None

        self._current_texture = None
        self._stream_client = None

        self._zoom_level = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._zoom_pan_timer = None

        self._config = self._load_config(CONFIG_PATH)
        self._zoom_step = self._get_float('ZOOM_STEP', DEFAULTS['ZOOM_STEP'])
        self._pan_step = self._get_float('PAN_STEP', DEFAULTS['PAN_STEP'])
        self._zoom_debounce_seconds = int(
            self._get_float('ZOOM_DEBOUNCE_SECONDS', DEFAULTS['ZOOM_DEBOUNCE_SECONDS'])
        )

        self._last_status = {
            'connected': False,
            'reconnecting': False,
            'quality': '720p',
            'signal_dbm': '-55dBm',
        }

        Gst.init(None)
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        )
        self._log = logging.getLogger('horse-cam-viewer')
        self._log.info('Initialized with GStreamer %s', Gst.version_string())

    def do_activate(self):
        if self._window is None:
            self._build_ui()
            self._load_css(CSS_PATH)
            self._init_stream_client()

        self._window.present()

    def do_shutdown(self):
        self._stop_stream_client()
        if self._zoom_pan_timer:
            GLib.source_remove(self._zoom_pan_timer)
            self._zoom_pan_timer = None
        super().do_shutdown()

    def _load_config(self, path):
        config = {}
        if not Path(path).exists():
            return config

        variable_pattern = re.compile(r'\$\{([^}]+)\}')

        with open(path, 'r', encoding='utf-8') as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue

                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()

                if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                    value = value[1:-1]
                elif len(value) >= 2 and value[0] == "'" and value[-1] == "'":
                    value = value[1:-1]

                def replace_var(match):
                    var_name = match.group(1)
                    return config.get(var_name, os.environ.get(var_name, ''))

                value = variable_pattern.sub(replace_var, value)
                config[key] = value

        return config

    def _get_float(self, key, default):
        try:
            return float(self._config.get(key, default))
        except (TypeError, ValueError):
            return float(default)

    def _build_ui(self):
        self._window = Gtk.ApplicationWindow(application=self)
        self._window.set_title('Horse Cam')
        self._window.set_default_size(1280, 800)
        self._window.fullscreen()

        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self._on_key_pressed)
        self._window.add_controller(key_controller)

        self._stack = Gtk.Stack(hexpand=True, vexpand=True)
        self._stack.add_named(self._build_home_page(), 'home')
        self._stack.add_named(self._build_stream_page(), 'stream')
        self._stack.set_visible_child_name('home')

        self._window.set_child(self._stack)

    def _build_home_page(self):
        root = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=24,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        root.add_css_class('home-page')

        title = Gtk.Label(label='Horse Cam')
        title.add_css_class('title-1')

        start_button = Gtk.Button(label='Start Stream')
        start_button.add_css_class('btn-start')
        start_button.connect('clicked', self._on_start_stream)

        shutdown_button = Gtk.Button(label='Shutdown')
        shutdown_button.add_css_class('btn-shutdown')
        shutdown_button.connect('clicked', self._on_shutdown_clicked)

        root.append(title)
        root.append(start_button)
        root.append(shutdown_button)
        return root

    def _build_stream_page(self):
        overlay = Gtk.Overlay(hexpand=True, vexpand=True)
        overlay.add_css_class('stream-page')

        self._drawing_area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self._drawing_area.add_css_class('video-area')
        self._drawing_area.set_draw_func(self._draw_video)
        overlay.set_child(self._drawing_area)

        self._reconnecting_label = Gtk.Label(label='Reconnecting...')
        self._reconnecting_label.set_halign(Gtk.Align.CENTER)
        self._reconnecting_label.set_valign(Gtk.Align.CENTER)
        self._reconnecting_label.set_visible(False)
        self._reconnecting_label.add_css_class('reconnecting-overlay')
        overlay.add_overlay(self._reconnecting_label)

        controls = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.END,
            margin_bottom=24,
            margin_start=24,
            margin_end=24,
        )
        controls.add_css_class('control-overlay')

        back_button = Gtk.Button(label='Back')
        back_button.add_css_class('btn-back')
        back_button.connect('clicked', self._on_back)

        zoom_out_button = Gtk.Button(label='-')
        zoom_out_button.add_css_class('btn-control')
        zoom_out_button.connect('clicked', self._on_zoom_out)

        zoom_in_button = Gtk.Button(label='+')
        zoom_in_button.add_css_class('btn-control')
        zoom_in_button.connect('clicked', self._on_zoom_in)

        left_button = Gtk.Button(label='\u2190')
        left_button.add_css_class('btn-control')
        left_button.connect('clicked', lambda _btn: self._on_pan('left'))

        right_button = Gtk.Button(label='\u2192')
        right_button.add_css_class('btn-control')
        right_button.connect('clicked', lambda _btn: self._on_pan('right'))

        up_button = Gtk.Button(label='\u2191')
        up_button.add_css_class('btn-control')
        up_button.connect('clicked', lambda _btn: self._on_pan('up'))

        down_button = Gtk.Button(label='\u2193')
        down_button.add_css_class('btn-control')
        down_button.connect('clicked', lambda _btn: self._on_pan('down'))

        self._status_label = Gtk.Label()
        self._status_label.set_use_markup(True)
        self._status_label.add_css_class('status-bar')
        self._status_label.add_css_class('status-text')

        controls.append(back_button)
        controls.append(zoom_out_button)
        controls.append(zoom_in_button)
        controls.append(left_button)
        controls.append(right_button)
        controls.append(up_button)
        controls.append(down_button)
        controls.append(self._status_label)

        overlay.add_overlay(controls)
        self._refresh_status()
        return overlay

    def _load_css(self, css_path):
        provider = Gtk.CssProvider()
        if not Path(css_path).exists():
            self._log.warning('CSS file not found: %s', css_path)
            return

        try:
            provider.load_from_path(css_path)
        except GLib.Error as exc:
            self._log.error('Unable to load CSS from %s: %s', css_path, exc)
            return

        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _init_stream_client(self):
        try:
            try:
                self._stream_client = StreamClient(config=self._config)
            except TypeError:
                self._stream_client = StreamClient()

            self._set_stream_callback(
                names=['set_frame_callback', 'set_on_frame_callback', 'on_frame'],
                callback=self._on_frame,
            )
            self._set_stream_callback(
                names=['set_status_callback', 'set_on_status_callback', 'on_status_change'],
                callback=self._on_status_change,
            )

            self._log.info('StreamClient initialized')
        except Exception as exc:  # pylint: disable=broad-except
            self._log.exception('Failed to initialize StreamClient: %s', exc)
            self._stream_client = None

    def _set_stream_callback(self, names, callback):
        if self._stream_client is None:
            return

        for name in names:
            target = getattr(self._stream_client, name, None)
            if callable(target):
                try:
                    target(callback)
                    return
                except TypeError:
                    continue

    def _on_start_stream(self, _button):
        self._stack.set_visible_child_name('stream')
        self._connect_stream_client()

    def _on_back(self, _button=None):
        self._stop_stream_client()
        self._stack.set_visible_child_name('home')

    def _connect_stream_client(self):
        if self._stream_client is None:
            return

        try:
            connect_method = getattr(self._stream_client, 'connect', None)
            if callable(connect_method):
                connect_method()
            self._last_status['connected'] = True
            self._last_status['reconnecting'] = False
            self._refresh_status()
        except Exception as exc:  # pylint: disable=broad-except
            self._log.exception('Failed to start stream: %s', exc)
            self._last_status['connected'] = False
            self._refresh_status()

    def _stop_stream_client(self):
        if self._stream_client is None:
            return

        for method_name in ('disconnect', 'stop'):
            method = getattr(self._stream_client, method_name, None)
            if callable(method):
                try:
                    method()
                    break
                except Exception as exc:  # pylint: disable=broad-except
                    self._log.warning('Stream client %s failed: %s', method_name, exc)

        self._last_status['connected'] = False
        self._last_status['reconnecting'] = False
        self._refresh_status()

    def _on_frame(self, texture):
        self._current_texture = texture
        if self._drawing_area is not None:
            self._drawing_area.queue_draw()

    def _draw_video(self, _area, cr, width, height):
        cr.set_source_rgb(0.0, 0.0, 0.0)
        cr.paint()

        if self._current_texture is None:
            return

        tex_w = self._current_texture.get_width()
        tex_h = self._current_texture.get_height()
        if tex_w <= 0 or tex_h <= 0:
            return

        scale = max(width / tex_w, height / tex_h)
        draw_w = tex_w * scale
        draw_h = tex_h * scale
        offset_x = (width - draw_w) / 2.0
        offset_y = (height - draw_h) / 2.0

        # Preferred path in GTK4 is drawing the texture directly via GDK.
        if hasattr(Gdk, 'cairo_set_source_texture'):
            try:
                cr.save()
                cr.translate(offset_x, offset_y)
                cr.scale(draw_w / tex_w, draw_h / tex_h)
                Gdk.cairo_set_source_texture(cr, self._current_texture, 0, 0)
                cr.paint()
                cr.restore()
                return
            except Exception as exc:  # pylint: disable=broad-except
                self._log.debug('cairo_set_source_texture failed: %s', exc)

        # Fallback: convert texture to pixbuf and paint via cairo.
        pixbuf = None
        try:
            if hasattr(Gdk, 'pixbuf_get_from_texture'):
                pixbuf = Gdk.pixbuf_get_from_texture(self._current_texture)
            elif hasattr(GdkPixbuf.Pixbuf, 'get_from_texture'):
                pixbuf = GdkPixbuf.Pixbuf.get_from_texture(self._current_texture)
        except Exception as exc:  # pylint: disable=broad-except
            self._log.debug('Texture to pixbuf conversion failed: %s', exc)

        if pixbuf is None:
            return

        pix_w = pixbuf.get_width()
        pix_h = pixbuf.get_height()
        if pix_w <= 0 or pix_h <= 0:
            return

        cr.save()
        cr.translate(offset_x, offset_y)
        cr.scale(draw_w / pix_w, draw_h / pix_h)
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.paint()
        cr.restore()

    def _on_status_change(self, *args, **kwargs):
        payload = {}

        if args:
            if isinstance(args[0], dict):
                payload.update(args[0])
            elif len(args) >= 3:
                payload['connected'] = bool(args[0])
                payload['quality'] = str(args[1])
                payload['signal_dbm'] = str(args[2])
                if len(args) >= 4:
                    payload['reconnecting'] = bool(args[3])

        payload.update(kwargs)

        if 'connected' in payload:
            self._last_status['connected'] = bool(payload.get('connected'))
        if 'reconnecting' in payload:
            self._last_status['reconnecting'] = bool(payload.get('reconnecting'))
        if payload.get('quality') is not None:
            self._last_status['quality'] = str(payload.get('quality'))
        if payload.get('signal_dbm') is not None:
            signal = str(payload.get('signal_dbm'))
            if not signal.endswith('dBm'):
                signal = f'{signal}dBm'
            self._last_status['signal_dbm'] = signal

        self._refresh_status()

    def _refresh_status(self):
        connected = self._last_status.get('connected', False)
        reconnecting = self._last_status.get('reconnecting', False)
        quality = self._last_status.get('quality', 'n/a')
        signal = self._last_status.get('signal_dbm', 'n/a')

        dot_color = '#34c759' if connected else '#ff453a'
        state_text = 'Connected' if connected else 'Disconnected'

        if reconnecting and self._reconnecting_label is not None:
            self._reconnecting_label.set_visible(True)
        elif self._reconnecting_label is not None:
            self._reconnecting_label.set_visible(False)

        if self._status_label is not None:
            self._status_label.set_markup(
                f'Status: <span foreground="{dot_color}">●</span> {state_text} | {quality} | {signal}'
            )

    def _on_zoom_in(self, _button):
        self._zoom_level = min(8.0, self._zoom_level + self._zoom_step)
        self._apply_client_crop()
        self._reset_debounce_timer()

    def _on_zoom_out(self, _button):
        self._zoom_level = max(1.0, self._zoom_level - self._zoom_step)
        self._apply_client_crop()
        self._reset_debounce_timer()

    def _on_pan(self, direction):
        step = self._pan_step
        if direction == 'left':
            self._pan_x = max(-0.5, self._pan_x - step)
        elif direction == 'right':
            self._pan_x = min(0.5, self._pan_x + step)
        elif direction == 'up':
            self._pan_y = max(-0.5, self._pan_y - step)
        elif direction == 'down':
            self._pan_y = min(0.5, self._pan_y + step)

        self._apply_client_crop()
        self._reset_debounce_timer()

    def _apply_client_crop(self):
        if self._stream_client is None:
            return

        method = getattr(self._stream_client, 'set_client_crop', None)
        if callable(method):
            try:
                method(self._zoom_level, self._pan_x, self._pan_y)
            except Exception as exc:  # pylint: disable=broad-except
                self._log.warning('set_client_crop failed: %s', exc)

    def _reset_debounce_timer(self):
        if self._zoom_pan_timer:
            GLib.source_remove(self._zoom_pan_timer)

        self._zoom_pan_timer = GLib.timeout_add_seconds(
            self._zoom_debounce_seconds,
            self._send_server_roi,
        )

    def _send_server_roi(self):
        w = 1.0 / self._zoom_level
        h = 1.0 / self._zoom_level
        x = 0.5 - w / 2 + self._pan_x * w
        y = 0.5 - h / 2 + self._pan_y * h

        x = max(0.0, min(1.0 - w, x))
        y = max(0.0, min(1.0 - h, y))

        if self._stream_client is not None:
            method = getattr(self._stream_client, 'request_server_roi', None)
            if callable(method):
                try:
                    method(x, y, w, h)
                except Exception as exc:  # pylint: disable=broad-except
                    self._log.warning('request_server_roi failed: %s', exc)

        self._zoom_pan_timer = None
        return False

    def _reset_zoom_pan(self):
        self._zoom_level = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._apply_client_crop()
        self._reset_debounce_timer()

    def _on_shutdown_clicked(self, _button):
        dialog = Gtk.MessageDialog(
            transient_for=self._window,
            modal=True,
            text='Shut down tablet?',
        )
        dialog.add_buttons(
            '_Cancel', Gtk.ResponseType.CANCEL,
            '_Shut Down', Gtk.ResponseType.YES,
        )
        dialog.connect('response', self._on_shutdown_response)
        dialog.present()

    def _on_shutdown_response(self, dialog, response_id):
        dialog.close()
        if response_id == Gtk.ResponseType.YES:
            try:
                subprocess.run(['systemctl', 'poweroff'], check=False)
            except Exception as exc:  # pylint: disable=broad-except
                self._log.error('Poweroff command failed: %s', exc)

    def _on_key_pressed(self, _controller, keyval, _keycode, _state):
        if keyval in (Gdk.KEY_plus, Gdk.KEY_KP_Add):
            self._on_zoom_in(None)
            return True

        if keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self._on_zoom_out(None)
            return True

        if keyval == Gdk.KEY_Left:
            self._on_pan('left')
            return True

        if keyval == Gdk.KEY_Right:
            self._on_pan('right')
            return True

        if keyval == Gdk.KEY_Up:
            self._on_pan('up')
            return True

        if keyval == Gdk.KEY_Down:
            self._on_pan('down')
            return True

        if keyval in (Gdk.KEY_Escape, Gdk.KEY_q, Gdk.KEY_Q):
            if self._stack.get_visible_child_name() == 'stream':
                self._on_back()
            else:
                self.quit()
            return True

        if keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self._reset_zoom_pan()
            return True

        return False


def main():
    app = HorseCamApp()
    return app.run(sys.argv)


if __name__ == '__main__':
    raise SystemExit(main())
