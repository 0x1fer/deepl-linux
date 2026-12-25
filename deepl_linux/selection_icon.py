"""A small icon next to the mouse when text is selected in another application (Hyprland).

The selected text is read to decide whether to offer the icon, and is kept in memory only while
the icon is visible: a click translates that text, not whatever is selected by then. It is never
logged or written anywhere, and nothing is sent before the click.
"""

import json
import math
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import capture, paste  # noqa: E402
from .config import APP_ID  # noqa: E402

# One line per selection change; sh gets the content on stdin and does not read it.
WATCH_COMMAND = ["wl-paste", "--primary", "--watch", "sh", "-c", 'echo "$CLIPBOARD_STATE" 2>/dev/null']
RESTART_DELAY = 3     # seconds
STABLE_AFTER = 30     # seconds: a watcher that lived this long does not count as failing
MAX_RESTARTS = 3      # quick failures in a row before giving up
DEBOUNCE_MS = 200
SETTLE_STEP = 0.15    # seconds between the looks at a cursor that may still be dragging
SETTLE_LIMIT = 3.0
POLL_MS = 250
LIFETIME = 4.0        # seconds
LINGER = 1.0          # seconds left after the cursor leaves an icon that should be gone
FAR = 200             # pixels
OFFSET = 12           # not under the cursor: a double click must not hit the icon
SIZE = 36
CSS = """
window.deepl-selection-icon { background: transparent; }
window.deepl-selection-icon button {
    background-color: @window_bg_color;
    border: 1px solid alpha(@window_fg_color, 0.25);
    padding: 0;
    min-width: 0;
    min-height: 0;
}
window.deepl-selection-icon button:hover { background-color: @view_bg_color; }
"""


def _layer_shell():
    """The Gtk4LayerShell module, or None."""
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
    except (ImportError, ValueError):
        return None
    return Gtk4LayerShell


def _socket_path() -> Path | None:
    runtime, signature = os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not runtime or not signature:
        return None
    return Path(runtime) / "hypr" / signature / ".socket.sock"


def available() -> bool:
    """Whether the icon can work here: layer shell, Hyprland and wl-paste."""
    try:
        path = _socket_path()
        if path is None or not path.is_socket() or not shutil.which("wl-paste"):
            return False
        layer = _layer_shell()
        return bool(layer and layer.is_supported())
    except Exception:
        return False


def _watch_command() -> list[str]:
    """With setpriv (util-linux) the watcher ends even if we crash. It execs wl-paste: same pid."""
    if shutil.which("setpriv"):
        return ["setpriv", "--pdeathsig", "TERM", *WATCH_COMMAND]
    return WATCH_COMMAND


def cursor_position()-> tuple[int, int] | None:
    """Ask Hyprland where the mouse is. Blocks for a moment, so call it from a thread."""
    path = _socket_path()
    if path is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.5)
            connection.connect(str(path))
            connection.sendall(b"j/cursorpos")
            answer = b""
            while len(answer) < 4096 and (chunk := connection.recv(4096)):
                answer += chunk
        position = json.loads(answer)
        return int(position["x"]), int(position["y"])
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


def _monitor_at(x: int, y: int):
    display = Gdk.Display.get_default()
    if display is None:
        return None
    for monitor in display.get_monitors():
        if not monitor.is_valid():
            continue
        area = monitor.get_geometry()
        if area.x <= x < area.x + area.width and area.y <= y < area.y + area.height:
            return monitor
    return None


def _place(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Where the icon goes on a monitor of this size: below right of the cursor, if it fits."""
    left = x + OFFSET if x + OFFSET + SIZE <= width else x - OFFSET - SIZE
    top = y + OFFSET if y + OFFSET + SIZE <= height else y - OFFSET - SIZE
    return max(left, 0), max(top, 0)


class SelectionIcon:
    def __init__(self, app):
        self.app = app
        self._running = False
        self._process = self._stream = self._cancellable = None
        self._initial = True   # the watcher first reports the selection that is already there
        self._started = 0.0
        self._failures = 0
        self._generation = 0   # anything started for an older selection has no effect
        self._poll = self._restart = 0  # GLib source ids
        self._polling = False
        self._window = None
        self._monitor = None
        self._monitor_handler = 0
        self._shown = False
        self._text = self._source = None  # the selection and its window, while the icon is shown
        self._anchor = self._corner = (0, 0)  # cursor and icon, in global coordinates
        self._deadline = 0.0

    def start(self):
        if self._running:
            return
        self._running = True
        self._failures = 0
        self._watch()

    def stop(self):
        self._running = False
        if self._restart:
            GLib.source_remove(self._restart)
            self._restart = 0
        self._end_watch()
        self.dismiss()

    def dismiss(self):
        """Hide the icon and drop whatever is on the way to showing one."""
        self._generation += 1
        if self._poll:
            GLib.source_remove(self._poll)
            self._poll = 0
        self._shown = False
        self._text = self._source = None
        if self._monitor is not None:
            self._monitor.disconnect(self._monitor_handler)
            self._monitor = None
        if self._window is not None:
            self._window.set_visible(False)

    # ----- watching the selection

    def _watch(self):
        self._restart = 0
        self._initial = True
        self._started = time.monotonic()
        self._cancellable = Gio.Cancellable()
        try:
            self._process = Gio.Subprocess.new(_watch_command(), Gio.SubprocessFlags.STDOUT_PIPE)
            self._stream = Gio.DataInputStream.new(self._process.get_stdout_pipe())
            self._read_line()
        except Exception as e:
            print(f"Seçim izlenemiyor: {e}", file=sys.stderr)
            self._watch_ended()
        return False

    def _end_watch(self):
        if self._cancellable is not None:
            self._cancellable.cancel()
        if self._process is not None:
            self._process.force_exit()
        self._process = self._stream = self._cancellable = None

    def _read_line(self):
        self._stream.read_line_async(GLib.PRIORITY_DEFAULT, self._cancellable, self._on_line,
                                     self._cancellable)

    def _on_line(self, stream, result, cancellable):
        if cancellable is not self._cancellable:
            return  # stopped meanwhile
        try:
            line = stream.read_line_finish_utf8(result)[0]
        except GLib.Error:
            line = None
        if line is None:
            self._watch_ended()
            return
        if self._initial:
            self._initial = False
        else:
            self._on_event(line.strip())
        self._read_line()

    def _watch_ended(self):
        self._end_watch()
        self.dismiss()
        stable = time.monotonic() - self._started >= STABLE_AFTER
        self._failures = 1 if stable else self._failures + 1
        if self._failures > MAX_RESTARTS:
            print("Seçim simgesi: wl-paste sürekli kapanıyor, izleme bırakıldı.", file=sys.stderr)
            return
        self._restart = GLib.timeout_add_seconds(RESTART_DELAY, self._watch)

    def _on_event(self, state: str):
        self.dismiss()
        # "sensitive" (passwords), "nil" and "clear" are never read.
        if state == "data":
            try:
                threading.Thread(target=self._read, args=(self._generation,), daemon=True).start()
            except RuntimeError:  # no more threads: no icon for this selection
                pass

    def _read(self, generation):
        """In a thread: decide whether the new selection gets an icon."""
        try:
            window = paste.active_window()  # at once: the focus may move during the pause
            time.sleep(DEBOUNCE_MS / 1000)
            if generation != self._generation:
                return
            position = self._settled_cursor(generation)
            if position is None:
                return
            if (window and window["class"] == APP_ID) or generation != self._generation:
                return
            text = capture.selected_text()
            if generation != self._generation:
                return  # no longer the selection: drop it at once
            if paste.active_window() != window:
                return  # the text may belong to another window
        except Exception:  # the icon is optional, and nothing about the text belongs in a log
            return
        if len(text) >= 2 and any(c.isalpha() for c in text):
            GLib.idle_add(self._show, generation, position, text, window)

    def _settled_cursor(self, generation) -> tuple[int, int] | None:
        """The cursor position once it stops moving: the user may still be dragging."""
        limit = time.monotonic() + SETTLE_LIMIT
        last = cursor_position()
        while last is not None and generation == self._generation:
            time.sleep(SETTLE_STEP)
            position = cursor_position()
            if position == last or time.monotonic() >= limit:
                return position
            last = position
        return None

    # ----- the icon

    def _show(self, generation, position, text, window):
        if generation != self._generation:
            return False
        monitor = _monitor_at(*position)
        if monitor is None:
            return False
        area = monitor.get_geometry()
        left, top = _place(position[0] - area.x, position[1] - area.y, area.width, area.height)
        if self._window is None:
            self._window = self._create_window()
        layer = _layer_shell()
        layer.set_monitor(self._window, monitor)
        layer.set_margin(self._window, layer.Edge.LEFT, left)
        layer.set_margin(self._window, layer.Edge.TOP, top)
        self._window.set_visible(True)
        self._monitor = monitor
        self._monitor_handler = monitor.connect("invalidate", lambda *_: self.dismiss())
        self._shown = True
        self._text, self._source = text, window
        self._anchor = position
        self._corner = (area.x + left, area.y + top)
        self._deadline = time.monotonic() + LIFETIME
        self._poll = GLib.timeout_add(POLL_MS, self._tick, generation)
        return False

    def _create_window(self):
        # Not added to the application: OCR hides and restores the application's windows.
        layer = _layer_shell()
        window = Gtk.Window(css_classes=["deepl-selection-icon"], hide_on_close=True)
        layer.init_for_window(window)
        layer.set_namespace(window, "deepl-selection-icon")
        layer.set_layer(window, layer.Layer.OVERLAY)
        layer.set_keyboard_mode(window, layer.KeyboardMode.NONE)  # the other window keeps the focus
        layer.set_exclusive_zone(window, -1)  # margins count from the monitor edge, not from panels
        layer.set_anchor(window, layer.Edge.LEFT, True)
        layer.set_anchor(window, layer.Edge.TOP, True)

        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        button = Gtk.Button(child=Gtk.Image(icon_name="deepl-linux", pixel_size=22),
                            tooltip_text="Seçili metni çevir", css_classes=["circular"],
                            width_request=SIZE, height_request=SIZE)
        button.connect("clicked", self._on_clicked)
        window.set_child(button)
        return window

    def _on_clicked(self, *_):
        if not self._shown:
            return  # a second click that was already on its way
        text, window = self._text, self._source
        self.dismiss()
        self.app.show_quick(text, paste_window=window)

    def _tick(self, generation):
        if generation != self._generation:
            return False
        if not self._polling:
            self._polling = True
            try:
                threading.Thread(target=lambda: GLib.idle_add(self._polled, generation, cursor_position()),
                                 daemon=True).start()
            except RuntimeError:  # the cursor cannot be followed: do not leave the icon stuck
                self._polling = False
                self._poll = 0  # returning False removes this source: dismiss() must not
                self.dismiss()
                return False
        return True

    def _polled(self, generation, position):
        self._polling = False
        if generation != self._generation:
            return False
        now = time.monotonic()
        if position is not None:
            x, y = position
            left, top = self._corner
            if left <= x < left + SIZE and top <= y < top + SIZE:
                self._deadline = max(self._deadline, now + LINGER)
                return False
            if math.hypot(x - self._anchor[0], y - self._anchor[1]) > FAR:
                self.dismiss()
                return False
        if now >= self._deadline:
            self.dismiss()
        return False
