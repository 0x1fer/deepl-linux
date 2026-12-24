import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import json  # noqa: E402
import subprocess  # noqa: E402
import unittest  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import paste  # noqa: E402

WINDOW = {"address": "0x55aa01", "class": "firefox", "pid": 100}


class Desktop:
    """Stands in for hyprctl and wtype: no real program is ever run."""

    def __init__(self, active="0x1", cls="firefox", new_syntax=True, focus_after=0, missing=(), pid=100):
        self.active, self.cls, self.pid = active, cls, pid
        # What `hyprctl clients` lists.
        self.clients = [{"address": a, "class": cls, "pid": pid} for a in ("0x55aa01", "0x2")]
        self.focused = {}  # overrides what `activewindow` says once the focus has moved
        self.new_syntax = new_syntax
        self.focus_after = focus_after  # queries answered before the focus moves; None: never
        self.missing = missing
        self.wanted = None
        self.commands = []
        self.now = 0.0

    def which(self, name):
        return None if name in self.missing else f"/usr/bin/{name}"

    def run(self, args, **_):
        args = [args[0].rsplit("/", 1)[-1], *args[1:]]
        self.commands.append(args)
        out = "ok\n"
        if args[1:] == ["activewindow", "-j"]:
            if self.wanted and self.focus_after is not None:
                if self.focus_after:
                    self.focus_after -= 1
                else:
                    self.active = self.wanted
            window = {"address": self.active, "class": self.cls, "pid": self.pid, "title": "x"}
            if self.wanted and self.active == self.wanted:
                window |= self.focused
            out = json.dumps(window if self.active else {})
        elif args[1:] == ["clients", "-j"]:
            out = json.dumps(self.clients)
        elif args[1] == "dispatch" and args[2].startswith("hl."):
            if self.new_syntax:
                self.wanted = args[2].split("address:")[1].split('"')[0]
            else:
                out = "Invalid dispatcher\n"
        elif args[1:3] == ["dispatch", "focuswindow"]:
            self.wanted = args[3].removeprefix("address:")
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    def patch(self):
        def sleep(seconds):
            self.now += seconds

        return mock.patch.multiple(
            paste, shutil=SimpleNamespace(which=self.which),
            subprocess=SimpleNamespace(run=self.run, SubprocessError=subprocess.SubprocessError),
            time=SimpleNamespace(sleep=sleep, monotonic=lambda: self.now))

    def keys(self):
        return [c[1:] for c in self.commands if c[0] == "wtype"]


class ActiveWindowTest(unittest.TestCase):
    def test_active_window(self):
        with Desktop(active="0x55aa01").patch():
            self.assertEqual(paste.active_window(), WINDOW)

    def test_window_without_a_usable_pid_or_class(self):
        for change in ({"pid": None}, {"pid": "7"}, {"pid": -1}, {"pid": 0}, {"pid": True},
                       {"cls": None}, {"cls": ""}, {"cls": 5}):
            with self.subTest(change=change), Desktop(active="0x55aa01", **change).patch():
                self.assertIsNone(paste.active_window())

    def test_no_window_or_no_hyprland(self):
        for desktop in (Desktop(active=None), Desktop(missing=("hyprctl",))):
            with desktop.patch():
                self.assertIsNone(paste.active_window())

    def test_unusable_answers(self):
        results = [subprocess.CompletedProcess([], 1, b"HYPRLAND_INSTANCE_SIGNATURE not set", b""),
                   subprocess.CompletedProcess([], 0, b"Invalid", b""),
                   subprocess.CompletedProcess([], 0, b"[]", b""),
                   subprocess.CompletedProcess([], 0, b'{"address": "0x1; rm", "class": "a"}', b""),
                   subprocess.CompletedProcess([], 0, b'{"address": 5}', b"")]
        for result in results:
            with self.subTest(result=result.stdout), Desktop().patch():
                with mock.patch.object(paste.subprocess, "run", return_value=result):
                    self.assertIsNone(paste.active_window())
        for failure in (OSError("exec"), subprocess.TimeoutExpired("hyprctl", 1)):
            with Desktop().patch(), mock.patch.object(paste.subprocess, "run", side_effect=failure):
                self.assertIsNone(paste.active_window())


class PasteTest(unittest.TestCase):
    def paste(self, desktop, window=WINDOW):
        with desktop.patch():
            paste.paste_into(window)

    def test_focuses_then_types_ctrl_v(self):
        desktop = Desktop(focus_after=3)
        self.paste(desktop)
        self.assertEqual(desktop.commands[:2],
                         [["hyprctl", "clients", "-j"],
                          ["hyprctl", "dispatch", 'hl.dsp.focus({ window = "address:0x55aa01" })']])
        self.assertEqual(desktop.commands[-1], ["wtype", "-M", "ctrl", "v", "-m", "ctrl"])
        self.assertEqual(desktop.commands[-2][1], "activewindow")
        self.assertNotIn("focuswindow", sum(desktop.commands, []))

    def test_old_dispatch_syntax(self):
        desktop = Desktop(new_syntax=False)
        self.paste(desktop)
        self.assertIn(["hyprctl", "dispatch", "focuswindow", "address:0x55aa01"], desktop.commands)
        self.assertEqual(len(desktop.keys()), 1)

    def test_terminals_get_ctrl_shift_v(self):
        for cls in ("Alacritty", "foot", "footclient", "kitty", "com.mitchellh.ghostty",
                    "org.wezfurlong.wezterm", "org.kde.konsole", "gnome-terminal-server",
                    "org.gnome.Terminal", "org.gnome.Console", "org.gnome.Ptyxis", "herdr-app"):
            with self.subTest(cls=cls):
                desktop = Desktop(cls=cls)
                self.paste(desktop, {"address": "0x2", "class": cls, "pid": 100})
                self.assertEqual(desktop.keys(), [["-M", "ctrl", "-M", "shift", "v", "-m", "shift",
                                                   "-m", "ctrl"]])

    def test_no_keys_unless_the_window_is_really_active(self):
        desktop = Desktop(focus_after=None)
        with self.assertRaisesRegex(paste.PasteError, "odaklanılamadı"):
            self.paste(desktop)
        self.assertEqual(desktop.keys(), [])
        self.assertTrue(0.9 <= desktop.now <= 1.1, desktop.now)

    def test_a_reused_or_closed_address_is_not_even_focused(self):
        other_class = [{"address": "0x55aa01", "class": "kitty", "pid": 100}]
        other_pid = [{"address": "0x55aa01", "class": "firefox", "pid": 101}]
        for clients in (other_class, other_pid, [], {}, [7]):
            with self.subTest(clients=clients):
                desktop = Desktop()
                desktop.clients = clients
                with self.assertRaises(paste.PasteError):
                    self.paste(desktop)
                self.assertEqual(desktop.commands, [["hyprctl", "clients", "-j"]])

    def test_no_keys_if_the_focused_window_is_another_one(self):
        for change in ({"class": "kitty"}, {"pid": 101}, {"pid": None}):
            with self.subTest(change=change):
                desktop = Desktop()
                desktop.focused = change
                with self.assertRaises(paste.PasteError):
                    self.paste(desktop)
                self.assertEqual(desktop.keys(), [])

    def test_bad_address_runs_nothing(self):
        for address in ("", "55aa", "0x", "0xzz", '0x1" })', "0x1\n", None, 5):
            with self.subTest(address=address):
                desktop = Desktop()
                with self.assertRaises(paste.PasteError):
                    self.paste(desktop, {"address": address, "class": "a"})
                self.assertEqual(desktop.commands, [])

    def test_unknown_class_or_pid_never_matches(self):
        for name, value in (("pid", None), ("pid", 0), ("pid", True), ("class", None), ("class", "")):
            with self.subTest(name=name, value=value):
                # Both sides lack it in the same way (and True == 1).
                desktop = Desktop(pid=1)
                desktop.clients = [{**WINDOW, "pid": 1, name: value}]
                desktop.focused = {name: value}
                with self.assertRaises(paste.PasteError):
                    self.paste(desktop, {**WINDOW, "pid": 1, name: value})
                self.assertEqual(desktop.keys(), [])

    def test_missing_tools(self):
        for tool in ("wtype", "hyprctl"):
            desktop = Desktop(missing=(tool,))
            with self.subTest(tool=tool), self.assertRaisesRegex(paste.PasteError, tool):
                self.paste(desktop)
            self.assertEqual(desktop.commands, [])

    def test_failing_wtype(self):
        desktop = Desktop()
        real = desktop.run

        def run(args, **kwargs):
            if args[0].endswith("wtype"):
                return subprocess.CompletedProcess(args, 1, b"", b"no virtual keyboard")
            return real(args, **kwargs)

        desktop.run = run
        with self.assertRaisesRegex(paste.PasteError, "wtype"):
            self.paste(desktop)

    def test_hanging_tool(self):
        desktop = Desktop()
        desktop.run = mock.Mock(side_effect=subprocess.TimeoutExpired("hyprctl", 1))
        with self.assertRaises(paste.PasteError):
            self.paste(desktop)


if __name__ == "__main__":
    unittest.main()
