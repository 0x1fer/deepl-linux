"""The icon next to selected text. No real wl-paste, Hyprland, network or screen: all faked."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import contextlib  # noqa: E402
import io  # noqa: E402
import runpy  # noqa: E402
import select  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
import urllib.request  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import capture, paste, selection_icon  # noqa: E402
from deepl_linux.config import APP_ID  # noqa: E402
from deepl_linux.selection_icon import GLib, SelectionIcon  # noqa: E402


class Loop:
    """Stands in for GLib and the clock: timers run only when a test advances the time."""

    PRIORITY_DEFAULT = 0
    Error = GLib.Error

    def __init__(self):
        self.now = 100.0
        self.sources = {}  # id -> [due, interval, function, args]
        self.last_id = 0
        self.held = None  # a list here keeps idle callbacks back
        self.slept = []
        self.during_sleep = []  # what happens during the next sleeps of a thread, one each

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept.append(seconds)
        if self.during_sleep:
            self.during_sleep.pop(0)()

    def timeout_add(self, ms, function, *args):
        self.last_id += 1
        self.sources[self.last_id] = [self.now + ms / 1000, ms / 1000, function, args]
        return self.last_id

    def timeout_add_seconds(self, seconds, function, *args):
        return self.timeout_add(seconds * 1000, function, *args)

    def source_remove(self, source):
        del self.sources[source]  # KeyError: removed twice, or already finished

    def idle_add(self, function, *args):
        if self.held is None:
            function(*args)
        else:
            self.held.append((function, args))

    def advance(self, seconds):
        end = self.now + seconds
        while True:
            due = [(s[0], i) for i, s in self.sources.items() if s[0] <= end + 1e-9]
            if not due:
                break
            when, source = min(due)
            self.now = max(self.now, when)
            _, interval, function, args = self.sources[source]
            if function(*args):
                if source in self.sources:
                    self.sources[source][0] = self.now + interval
            else:
                self.sources.pop(source, None)
        self.now = max(self.now, end)


class SyncThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class LaterThread(SyncThread):
    """Runs at the next turn of the fake loop, after the event that started it is handled."""

    loop = None

    def start(self):
        self.loop.timeout_add(0, self.target, *self.args)


class NoThread(SyncThread):
    def start(self):
        raise RuntimeError("can't start new thread")


class FakeProcess:
    """A wl-paste watcher and its output stream; emit() delivers a line, None is the end."""

    def __init__(self, argv):
        self.argv = argv
        self.killed = False
        self.pending = None

    def get_stdout_pipe(self):
        return self

    def force_exit(self):
        self.killed = True

    def read_line_async(self, _priority, _cancellable, callback, data):
        self.pending = callback, data

    def read_line_finish_utf8(self, line):
        return line, len(line or "")

    def emit(self, line):
        callback, data = self.pending
        self.pending = None
        callback(self, line, data)


class FakeMonitor:
    def __init__(self, x, y, width, height, valid=True):
        self.area = SimpleNamespace(x=x, y=y, width=width, height=height)
        self.valid = valid
        self.handlers = {}

    def is_valid(self):
        return self.valid

    def get_geometry(self):
        return self.area

    def connect(self, signal, handler):
        number = len(self.handlers) + 1
        self.handlers[number] = signal, handler
        return number

    def disconnect(self, number):
        del self.handlers[number]


class FakeWindow:
    visible = False

    def set_visible(self, visible):
        self.visible = visible


class IconTest(unittest.TestCase):
    def setUp(self):
        self.loop = Loop()
        self.cursor = (500, 400)
        self.cursor_calls = 0
        self.processes = []
        self.monitors = [FakeMonitor(0, 0, 1920, 1080), FakeMonitor(1920, 100, 1280, 720)]
        self.layer = mock.MagicMock()
        self.window = FakeWindow()
        self.app = mock.Mock()

        def spawn(argv, _flags):
            self.processes.append(FakeProcess(argv))
            return self.processes[-1]

        gio = SimpleNamespace(Subprocess=SimpleNamespace(new=spawn),
                              SubprocessFlags=SimpleNamespace(STDOUT_PIPE=1),
                              DataInputStream=SimpleNamespace(new=lambda pipe: pipe),
                              Cancellable=mock.Mock)
        display = SimpleNamespace(get_monitors=lambda: self.monitors)
        gdk = SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display))

        def patch(target, name, value):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
            return value

        for name, value in (("GLib", self.loop), ("Gio", gio), ("Gdk", gdk),
                            ("time", self.loop), ("threading", SimpleNamespace(Thread=LaterThread)),
                            ("cursor_position", self.cursor_position),
                            ("_layer_shell", lambda: self.layer)):
            patch(selection_icon, name, value)
        patch(SelectionIcon, "_create_window", lambda _icon: self.window)
        patch(LaterThread, "loop", self.loop)
        self.which = patch(selection_icon.shutil, "which", mock.Mock(return_value="/usr/bin/setpriv"))
        self.active = patch(paste, "active_window", mock.Mock(return_value={"class": "firefox"}))
        self.text = patch(capture, "selected_text", mock.Mock(return_value="hello world"))
        self.urlopen = patch(urllib.request, "urlopen", mock.Mock())

        self.icon = SelectionIcon(self.app)
        self.icon.start()
        self.emit("nil")  # the selection that was there at the start

    def cursor_position(self):
        self.cursor_calls += 1
        return self.cursor

    def emit(self, state):
        self.processes[-1].emit(state)

    def select(self):
        """A new selection, followed until the icon had its chance to appear."""
        self.emit("data")
        self.loop.advance(0.2)

    def margins(self):
        edges = {self.layer.Edge.LEFT: "left", self.layer.Edge.TOP: "top"}
        return {edges[c.args[1]]: c.args[2] for c in self.layer.set_margin.call_args_list[-2:]}

    # ----- showing

    def test_watches_the_primary_selection_and_only_asks_for_the_state(self):
        self.assertEqual(self.processes[0].argv,
                         ["setpriv", "--pdeathsig", "TERM", "wl-paste", "--primary", "--watch", "sh", "-c",
                          'echo "$CLIPBOARD_STATE" 2>/dev/null'])
        self.which.assert_called_with("setpriv")

    def test_without_setpriv_wl_paste_is_started_directly(self):
        self.which.return_value = None
        self.icon.stop()
        self.icon.start()
        self.assertEqual(self.processes[-1].argv,
                         ["wl-paste", "--primary", "--watch", "sh", "-c", 'echo "$CLIPBOARD_STATE" 2>/dev/null'])

    def test_the_watcher_command_kills_nothing(self):
        command = " ".join(self.processes[0].argv)
        self.assertNotIn("kill", command)
        self.assertNotIn("PPID", command)

    def test_the_first_report_shows_nothing(self):
        icon = SelectionIcon(self.app)
        icon.start()
        self.emit("data")
        self.loop.advance(1)
        self.text.assert_not_called()
        self.assertFalse(self.window.visible)
        self.select()
        self.assertTrue(self.window.visible)

    def test_shown_below_right_of_the_cursor_after_a_pause(self):
        read_before_the_pause = []
        self.loop.during_sleep = [lambda: read_before_the_pause.append(self.text.call_count)]
        self.select()
        self.assertEqual((self.loop.slept[0], read_before_the_pause), (0.2, [0]))
        self.assertTrue(self.window.visible)
        self.layer.set_monitor.assert_called_once_with(self.window, self.monitors[0])
        self.assertEqual(self.margins(), {"left": 512, "top": 412})

    def test_events_in_a_row_give_one_icon(self):
        for _ in range(5):
            self.emit("data")
        self.loop.advance(1)
        self.assertEqual(self.text.call_count, 1)
        self.layer.set_monitor.assert_called_once()

    def test_an_event_during_the_pause_gives_one_read(self):
        self.loop.during_sleep = [lambda: self.emit("data")]
        self.select()
        self.loop.advance(1)
        self.assertEqual(self.text.call_count, 1)
        self.layer.set_monitor.assert_called_once()

    def test_the_window_is_asked_for_before_the_pause_and_after_the_read(self):
        order = []
        self.active.side_effect = lambda: order.append("window") or {"class": "firefox"}
        self.text.side_effect = lambda: order.append("text") or "hello"
        self.loop.during_sleep = [lambda: order.append("pause")]
        self.select()
        self.assertEqual(order, ["window", "pause", "text", "window"])

    def test_no_icon_if_the_focus_moves_during_the_pause(self):
        firefox, other = {"class": "firefox", "address": "0x1"}, {"class": "firefox", "address": "0x2"}
        for before, after in ((firefox, other), (None, firefox), (firefox, None)):
            with self.subTest(before=before, after=after):
                self.active.return_value = before
                self.loop.during_sleep = [lambda: setattr(self.active, "return_value", after)]
                self.select()
                self.assertFalse(self.window.visible)
                self.assertIsNone(self.icon._text)

    def test_no_icon_if_the_focus_moves_while_the_text_is_read(self):
        def read():
            self.active.return_value = {"class": "keepassxc"}
            return "hello"

        self.text.side_effect = read
        self.select()
        self.assertFalse(self.window.visible)

    def test_passwords_and_cleared_selections_are_never_read(self):
        for state in ("sensitive", "nil", "clear", ""):
            with self.subTest(state=state):
                self.select()
                self.text.reset_mock()
                self.emit(state)
                self.assertFalse(self.window.visible)
                self.loop.advance(1)
                self.text.assert_not_called()
                self.assertFalse(self.window.visible)

    def test_a_password_selected_during_the_pause_is_not_read(self):
        self.loop.during_sleep = [lambda: self.emit("sensitive")]
        self.select()
        self.text.assert_not_called()
        self.assertEqual((self.loop.slept, self.cursor_calls), ([0.2], 0))  # the thread just ends

    def test_a_selection_that_changed_while_being_read_is_dropped(self):
        self.text.side_effect = lambda: self.emit("clear") or "old text"
        self.select()
        self.assertFalse(self.window.visible)

    def test_text_of_an_outdated_selection_is_not_passed_on(self):
        self.loop.held = []
        self.text.side_effect = lambda: self.emit("sensitive") or "old text"
        self.select()
        self.assertEqual(self.loop.held, [])

    def test_a_late_result_has_no_effect(self):
        self.loop.held = []
        self.select()
        (show, args), = self.loop.held
        self.emit("nil")
        show(*args)
        self.assertFalse(self.window.visible)
        self.layer.set_monitor.assert_not_called()

    def test_selections_in_our_own_windows_are_ignored(self):
        self.active.return_value = {"class": APP_ID}
        self.select()
        self.text.assert_not_called()
        self.assertFalse(self.window.visible)

    def test_an_unknown_active_window_is_no_obstacle(self):
        self.active.return_value = None
        self.select()
        self.assertTrue(self.window.visible)

    def test_only_text_with_two_characters_and_a_letter(self):
        for text, shown in (("", False), ("a", False), ("12 345", False), ("?!…", False),
                            ("ab", True), ("ş1", True), ("日本", True)):
            with self.subTest(text=text):
                self.text.return_value = text
                self.select()
                self.assertEqual(self.window.visible, shown)

    def test_a_failed_read_is_silent(self):
        self.text.side_effect = capture.CaptureError("secret words")
        with contextlib.redirect_stderr(io.StringIO()) as log, contextlib.redirect_stdout(log):
            self.select()
        self.assertEqual((self.window.visible, log.getvalue()), (False, ""))

    def test_waits_until_the_cursor_stops(self):
        path = iter([(10, 10), (100, 10), (300, 10), (300, 10)])
        with mock.patch.object(selection_icon, "cursor_position", lambda: next(path)):
            self.select()
        self.assertEqual(self.margins()["left"], 312)

    def test_a_cursor_that_never_stops_is_not_waited_for_forever(self):
        count = iter(range(1000))
        started = self.loop.now
        with mock.patch.object(selection_icon, "cursor_position", lambda: (next(count), 5)):
            self.select()
        self.assertTrue(self.window.visible)
        self.assertLess(self.loop.now - started, 4)

    def test_without_a_cursor_position_nothing_is_shown(self):
        self.cursor = None
        self.select()
        self.text.assert_not_called()
        self.assertFalse(self.window.visible)

    # ----- where

    def test_stays_on_the_monitor(self):
        place, size = selection_icon._place, selection_icon.SIZE
        self.assertEqual(place(100, 100, 1920, 1080), (112, 112))
        self.assertEqual(place(1915, 100, 1920, 1080), (1915 - 12 - size, 112))
        self.assertEqual(place(100, 1075, 1920, 1080), (112, 1075 - 12 - size))
        self.assertEqual(place(1919, 1079, 1920, 1080), (1919 - 12 - size, 1079 - 12 - size))
        self.assertEqual(place(5, 5, 40, 40), (0, 0))

    def test_margins_are_relative_to_the_second_monitor(self):
        self.cursor = (2000, 150)
        self.select()
        self.layer.set_monitor.assert_called_once_with(self.window, self.monitors[1])
        self.assertEqual(self.margins(), {"left": 92, "top": 62})

    def test_no_monitor_at_the_cursor(self):
        for x, y, valid in ((2000, 50, True), (-1, 5, True), (500, 400, False)):
            with self.subTest(x=x, y=y, valid=valid):
                self.cursor, self.monitors[0].valid = (x, y), valid
                self.select()
                self.assertFalse(self.window.visible)

    def test_hidden_when_its_monitor_goes_away(self):
        self.select()
        (signal, handler), = self.monitors[0].handlers.values()
        self.assertEqual(signal, "invalidate")
        handler(self.monitors[0])
        self.assertFalse(self.window.visible)
        self.assertEqual((self.monitors[0].handlers, self.loop.sources), ({}, {}))

    # ----- disappearing

    def test_disappears_after_a_few_seconds(self):
        self.select()
        self.loop.advance(3.5)
        self.assertTrue(self.window.visible)
        self.loop.advance(1)
        self.assertFalse(self.window.visible)

    def test_disappears_when_the_cursor_moves_far_away(self):
        self.select()
        self.cursor = (500 + 190, 400)
        self.loop.advance(0.3)
        self.assertTrue(self.window.visible)
        self.cursor = (500 + 150, 400 + 150)
        self.loop.advance(0.3)
        self.assertFalse(self.window.visible)

    def test_does_not_expire_under_the_cursor(self):
        self.select()
        self.cursor = (520, 420)
        self.loop.advance(20)
        self.assertTrue(self.window.visible)
        self.cursor = (560, 420)
        self.loop.advance(2)
        self.assertFalse(self.window.visible)

    def test_no_polling_while_idle(self):
        self.cursor_calls = 0
        self.loop.advance(60)
        self.assertEqual((self.cursor_calls, self.loop.sources), (0, {}))
        self.select()
        self.loop.advance(10)
        self.cursor_calls = 0
        self.loop.advance(60)
        self.assertEqual((self.cursor_calls, self.loop.sources), (0, {}))

    def test_the_cursor_is_polled_in_one_thread_at_a_time(self):
        self.select()
        started = []

        class Stuck(SyncThread):
            def start(self):
                started.append(self)

        self.cursor_calls = 0
        with mock.patch.object(selection_icon, "threading", SimpleNamespace(Thread=Stuck)):
            self.loop.advance(1)
        self.assertEqual((len(started), self.cursor_calls), (1, 0))  # nothing on the main loop

    def test_an_icon_whose_cursor_cannot_be_polled_is_hidden(self):
        self.select()
        poll = self.icon._poll
        with mock.patch.object(selection_icon, "threading", SimpleNamespace(Thread=NoThread)), \
                mock.patch.object(self.loop, "source_remove", wraps=self.loop.source_remove) as remove:
            self.loop.advance(0.3)
        self.assertNotIn(mock.call(poll), remove.call_args_list)  # returning False removes it
        self.assertEqual((self.window.visible, self.icon._polling, self.loop.sources), (False, False, {}))
        self.select()  # the next icon is followed again
        self.cursor = (900, 400)
        self.loop.advance(0.3)
        self.assertFalse(self.window.visible)

    def test_a_reading_thread_that_cannot_be_started_does_not_raise(self):
        with mock.patch.object(selection_icon, "threading", SimpleNamespace(Thread=NoThread)):
            self.select()
        self.assertEqual((self.window.visible, self.loop.sources), (False, {}))
        self.select()
        self.assertTrue(self.window.visible)

    # ----- clicking

    def test_a_click_translates_once_and_nothing_is_sent_before_it(self):
        with mock.patch("deepl_linux.api.DeepLClient") as client:
            self.select()
            self.loop.advance(1)
            self.assertEqual(self.app.method_calls, [])
            self.icon._on_clicked()
            self.icon._on_clicked()
        self.assertEqual(self.app.method_calls,
                         [mock.call.show_quick("hello world", paste_window={"class": "firefox"})])
        self.assertFalse(self.window.visible)
        client.assert_not_called()
        self.urlopen.assert_not_called()

    def test_a_click_sends_the_text_the_icon_was_offered_for(self):
        self.select()
        self.text.return_value = "a password selected since"
        self.active.return_value = {"class": "keepassxc"}
        self.icon._on_clicked()
        self.app.show_quick.assert_called_once_with("hello world", paste_window={"class": "firefox"})
        self.app.translate_selection.assert_not_called()
        self.assertEqual(self.text.call_count, 1)

    def test_a_click_without_a_known_window(self):
        self.active.return_value = None
        self.select()
        self.icon._on_clicked()
        self.app.show_quick.assert_called_once_with("hello world", paste_window=None)

    def test_the_text_is_kept_only_while_the_icon_is_visible(self):
        for name, hide in (("click", self.icon._on_clicked), ("expiry", lambda: self.loop.advance(10)),
                           ("password", lambda: self.emit("sensitive")), ("stop", self.icon.stop)):
            with self.subTest(name):
                self.select()
                self.assertEqual((self.icon._text, self.icon._source), ("hello world", {"class": "firefox"}))
                hide()
                self.assertEqual((self.icon._text, self.icon._source), (None, None))

    # ----- stopping and the watcher

    def test_nothing_happens_after_stop(self):
        self.emit("data")  # still pausing
        process = self.processes[0]
        self.icon.stop()
        self.icon.stop()
        self.assertTrue(process.killed)
        process.emit("data")  # a line that was already on its way
        self.loop.advance(60)
        self.text.assert_not_called()
        self.assertEqual((self.window.visible, self.loop.sources, len(self.processes)), (False, {}, 1))

    def test_stop_hides_the_icon_and_drops_a_pending_result(self):
        self.loop.held = []
        self.select()
        self.icon.stop()
        for show, args in self.loop.held:
            show(*args)
        self.assertFalse(self.window.visible)

    def test_start_twice_watches_once_and_can_start_again(self):
        self.icon.start()
        self.assertEqual(len(self.processes), 1)
        self.icon.stop()
        self.icon.start()
        self.assertEqual(len(self.processes), 2)
        self.emit("data")  # its first report
        self.loop.advance(1)
        self.text.assert_not_called()

    def test_a_dead_watcher_is_restarted(self):
        self.select()
        self.emit(None)
        self.assertFalse(self.window.visible)
        self.loop.advance(2)
        self.assertEqual(len(self.processes), 1)
        self.loop.advance(1)
        self.assertEqual(len(self.processes), 2)

    def test_gives_up_on_a_watcher_that_keeps_dying(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            for _ in range(10):
                if self.processes[-1].pending:
                    self.emit(None)
                self.loop.advance(3)
        self.assertEqual(len(self.processes), 4)
        self.assertEqual(self.loop.sources, {})
        self.assertIn("bırakıldı", log.getvalue())

    def test_a_watcher_that_lived_long_does_not_count(self):
        for _ in range(10):
            self.loop.advance(60)
            self.emit(None)
            self.loop.advance(3)
        self.assertEqual(len(self.processes), 11)

    def test_stop_cancels_a_restart(self):
        self.emit(None)
        self.icon.stop()
        self.loop.advance(60)
        self.assertEqual(len(self.processes), 1)

    def test_a_watcher_that_cannot_be_started_does_not_raise(self):
        def fail(*_):
            raise GLib.Error("wl-paste yok")

        with mock.patch.object(selection_icon.Gio.Subprocess, "new", fail), \
                contextlib.redirect_stderr(io.StringIO()):
            icon = SelectionIcon(self.app)
            icon.start()
            self.loop.advance(60)
            icon.stop()
        self.assertEqual(self.loop.sources, {})


class WatcherProcessTest(unittest.TestCase):
    """A real process and main loop, with a script in place of wl-paste."""

    def test_reads_states_and_is_killed_by_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "wl-paste"
            script.write_text('#!/bin/sh\n[ "$1 $2" = "--primary --watch" ] || exit 1\nshift 2\n'
                              'for state in data nil data sensitive; do CLIPBOARD_STATE=$state "$@"; done\n'
                              'exec sleep 30\n')
            script.chmod(0o755)
            states = []
            icon = SelectionIcon(mock.Mock())
            path = directory + os.pathsep + os.environ["PATH"]
            with mock.patch.dict(os.environ, PATH=path), mock.patch.object(icon, "_on_event", states.append):
                icon.start()
                process = icon._process
                context = GLib.MainContext.default()
                limit = time.monotonic() + 5
                while len(states) < 3 and time.monotonic() < limit:
                    context.iteration(False)
                    time.sleep(0.01)
                icon.stop()
                process.wait(None)
        self.assertEqual(states, ["nil", "data", "sensitive"])  # the first one is the start
        self.assertTrue(process.get_if_signaled())


@unittest.skipUnless(shutil.which("setpriv"), "setpriv (util-linux) yok")
class ParentDeathTest(unittest.TestCase):
    """The real setpriv, with a harmless sleep in place of wl-paste and a parent of our own."""

    # Starts the command, tells its pid and waits to be killed.
    PARENT = ("import subprocess, sys, time; "
              "print(subprocess.Popen(sys.argv[1:]).pid, flush=True); time.sleep(30)")

    def test_the_watcher_ends_when_its_parent_dies(self):
        with mock.patch.object(selection_icon, "WATCH_COMMAND", ["sleep", "30"]):
            command = selection_icon._watch_command()
        parent = subprocess.Popen([sys.executable, "-I", "-c", self.PARENT, *command],
                                  stdout=subprocess.PIPE, bufsize=0)
        child, ended = None, False
        try:
            child = int(parent.stdout.readline())
            name = Path(f"/proc/{child}/comm")
            limit = time.monotonic() + 5
            while name.read_text() != "sleep\n" and time.monotonic() < limit:  # setpriv has not exec'd yet
                time.sleep(0.01)
            self.assertEqual(name.read_text(), "sleep\n")
            parent.kill()
            parent.wait()
            # The child holds the other end of the pipe: it can be read once the child is gone.
            ended = bool(select.select([parent.stdout], [], [], 5)[0])
            self.assertTrue(ended)
        finally:
            parent.kill()
            parent.wait()
            parent.stdout.close()
            if child and not ended:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child, signal.SIGKILL)


class WindowTest(unittest.TestCase):
    def test_a_layer_surface_that_takes_no_focus(self):
        layer, gtk = mock.MagicMock(), mock.MagicMock()
        with mock.patch.object(selection_icon, "_layer_shell", lambda: layer), \
                mock.patch.object(selection_icon, "Gtk", gtk), mock.patch.object(selection_icon, "Gdk"):
            icon = SelectionIcon(mock.Mock())
            window = icon._create_window()
        self.assertNotIn("application", gtk.Window.call_args.kwargs)
        layer.init_for_window.assert_called_once_with(window)
        layer.set_namespace.assert_called_once_with(window, "deepl-selection-icon")
        layer.set_layer.assert_called_once_with(window, layer.Layer.OVERLAY)
        layer.set_keyboard_mode.assert_called_once_with(window, layer.KeyboardMode.NONE)
        layer.set_exclusive_zone.assert_called_once_with(window, -1)
        self.assertEqual(layer.set_anchor.call_args_list,
                         [mock.call(window, layer.Edge.LEFT, True), mock.call(window, layer.Edge.TOP, True)])
        self.assertEqual(gtk.Button.call_args.kwargs["tooltip_text"], "Seçili metni çevir")
        self.assertEqual(gtk.Image.call_args.kwargs["icon_name"], "deepl-linux")
        gtk.Button.return_value.connect.assert_called_once_with("clicked", icon._on_clicked)


class AvailableTest(unittest.TestCase):
    def available(self, env=True, is_socket=True, wl_paste="/bin/wl-paste", layer=True, supported=True):
        shell = mock.Mock() if layer else None
        if layer:
            shell.is_supported.side_effect = [supported]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hypr" / "sig" / ".socket.sock"
            path.parent.mkdir(parents=True)
            with socket.socket(socket.AF_UNIX) as server:
                if is_socket:
                    server.bind(str(path))
                variables = {"XDG_RUNTIME_DIR": directory, "HYPRLAND_INSTANCE_SIGNATURE": "sig" if env else ""}
                with mock.patch.dict(os.environ, variables), \
                        mock.patch.object(selection_icon.shutil, "which", return_value=wl_paste), \
                        mock.patch.object(selection_icon, "_layer_shell", return_value=shell):
                    return selection_icon.available()

    def test_needs_everything(self):
        self.assertTrue(self.available())
        for missing in ({"env": False}, {"is_socket": False}, {"wl_paste": None}, {"layer": False},
                        {"supported": False}, {"supported": RuntimeError("no display")}):
            with self.subTest(missing=missing):
                self.assertFalse(self.available(**missing))

    def test_missing_typelib(self):
        with mock.patch.object(selection_icon.gi, "require_version", side_effect=ValueError("not available")):
            self.assertIsNone(selection_icon._layer_shell())

    def test_missing_library_does_not_stop_the_program(self):
        app = SimpleNamespace(main=lambda: 7)
        for error in (OSError("not found"), None):
            with self.subTest(error=error), mock.patch("ctypes.CDLL", side_effect=error) as load, \
                    mock.patch.dict(sys.modules, {"deepl_linux.app": app}):
                with self.assertRaises(SystemExit) as exit_:
                    runpy.run_module("deepl_linux.__main__", run_name="__main__")
                self.assertEqual(exit_.exception.code, 7)
                load.assert_called_once_with("libgtk4-layer-shell.so.0")


class CursorPositionTest(unittest.TestCase):
    def ask(self, answer):
        requests = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hypr" / "sig" / ".socket.sock"
            path.parent.mkdir(parents=True)
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.listen()
                server.settimeout(5)

                def serve():
                    connection = server.accept()[0]
                    with connection:
                        requests.append(connection.recv(100))
                        connection.sendall(answer)

                thread = threading.Thread(target=serve)
                thread.start()
                with mock.patch.dict(os.environ, XDG_RUNTIME_DIR=directory, HYPRLAND_INSTANCE_SIGNATURE="sig"):
                    position = selection_icon.cursor_position()
                thread.join()
        self.assertEqual(requests, [b"j/cursorpos"])
        return position

    def test_asks_hyprland(self):
        self.assertEqual(self.ask(b'{"x": 12, "y": -3}'), (12, -3))

    def test_unusable_answers(self):
        for answer in (b"", b"unknown request", b"[1, 2]", b'{"x": 1}', b'{"x": null, "y": 1}'):
            with self.subTest(answer=answer):
                self.assertIsNone(self.ask(answer))

    def test_without_hyprland(self):
        with mock.patch.dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=""):
            self.assertIsNone(selection_icon.cursor_position())
        with mock.patch.dict(os.environ, XDG_RUNTIME_DIR="/nonexistent", HYPRLAND_INSTANCE_SIGNATURE="sig"):
            self.assertIsNone(selection_icon.cursor_position())


if __name__ == "__main__":
    unittest.main()
