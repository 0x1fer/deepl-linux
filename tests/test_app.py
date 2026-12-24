import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import subprocess  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import app as app_mod  # noqa: E402
from deepl_linux import capture, languages, main_window  # noqa: E402
from deepl_linux.config import Config  # noqa: E402
from deepl_linux.quick import QuickWindow  # noqa: E402


class FakeWindow:
    def __init__(self, visible=True):
        self.visible = visible

    def get_visible(self):
        return self.visible

    def set_visible(self, visible):
        self.visible = visible


class FakeApp:
    """Runs DeepLApp methods without a display: anything not faked here comes from DeepLApp."""

    def __init__(self):
        self.config = Config()
        self.windows = []
        self.shown = []
        self.notes = []
        self._ocr_running = False
        self._selection_generation = 0
        self._quick = None

    def __getattr__(self, name):
        return getattr(app_mod.DeepLApp, name).__get__(self)

    def get_windows(self):
        return self.windows

    def show_quick(self, text="", source=None, target=None):
        self.shown.append(text)

    def show_main(self):
        self.shown.append("<main>")

    def notify(self, title, body):
        self.notes.append((title, body))


class SyncThread:
    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


def synchronous():
    """Run worker threads and main-loop callbacks immediately."""
    glib = SimpleNamespace(idle_add=lambda f, *a: f(*a), timeout_add=lambda _ms, f: f())
    return mock.patch.multiple(app_mod, GLib=glib, threading=SimpleNamespace(Thread=SyncThread))


class ConfigChangedTest(unittest.TestCase):
    def test_source_and_target_change_together(self):
        app = FakeApp()
        app.config.source_lang, app.config.target_lang = "DE", "FR"
        translations, saves = [], []
        quick = SimpleNamespace(app=app, _keep_defaults=False, _temporary_langs=False,
                                refresh_key_banner=lambda: None,
                                _translate_now=lambda: translations.append(
                                    (quick.source_dd.code, quick.target_dd.code)))

        def dropdown(code):
            dd = SimpleNamespace(code=code)

            def select(new):
                if new != dd.code:
                    dd.code = new
                    QuickWindow._on_lang_changed(quick)  # what "notify::selected" does
            dd.select = select
            return dd

        quick.source_dd, quick.target_dd = dropdown("EN"), dropdown("TR")
        app._quick = quick

        with mock.patch.object(Config, "save", lambda self: saves.append(1)):
            app.on_config_changed()

        self.assertEqual((app.config.source_lang, app.config.target_lang), ("DE", "FR"))
        self.assertEqual((quick.source_dd.code, quick.target_dd.code), ("DE", "FR"))
        self.assertEqual(translations, [("DE", "FR")])  # never translated with a half-applied pair
        self.assertFalse(quick._keep_defaults)

    def test_history_languages_are_left_alone(self):
        app = FakeApp()
        app.config.source_lang, app.config.target_lang = "DE", "FR"
        selected, translations, banners = [], [], []

        def dropdown(code):
            return SimpleNamespace(code=code, select=selected.append)

        app._quick = SimpleNamespace(_keep_defaults=False, _temporary_langs=True,
                                     source_dd=dropdown("EN"), target_dd=dropdown("TR"),
                                     refresh_key_banner=lambda: banners.append(1),
                                     _translate_now=lambda: translations.append(1))
        app.on_config_changed()
        self.assertEqual((selected, translations, banners), ([], [], [1]))


class RecordHistoryTest(unittest.TestCase):
    def test_returns_id_and_passes_replace_id(self):
        app = FakeApp()
        calls = []
        app.history = SimpleNamespace(add=lambda *a, **kw: calls.append((a, kw)) or 7)
        self.assertEqual(app.record_history("a", "b", "EN", "TR"), 7)
        self.assertEqual(app.record_history("a", "b", "EN", "TR", replace_id=7), 7)
        self.assertEqual([kw.get("replace_id") for _, kw in calls], [None, 7])

        app.config.history_enabled = False
        self.assertIsNone(app.record_history("a", "b", "EN", "TR"))
        self.assertEqual(len(calls), 2)


class LanguageRefreshTest(unittest.TestCase):
    def test_runs_in_a_background_thread_with_the_current_key(self):
        app = FakeApp()
        app.config.api_key = "k:fx"
        threads = []

        class Recorded:
            def __init__(self, target, args=(), daemon=None):
                threads.append((target, args, daemon))

            def start(self):
                pass

        with mock.patch.dict(os.environ, DEEPL_AUTH_KEY=""), \
                mock.patch.object(app_mod, "threading", SimpleNamespace(Thread=Recorded)), \
                mock.patch.object(languages, "refresh") as refresh:
            app.refresh_languages()
            refresh.assert_not_called()  # nothing on the main thread
        self.assertEqual(threads, [(refresh, ("k:fx",), True)])


class OcrTest(unittest.TestCase):
    def run_ocr(self, **ocr):
        app = FakeApp()
        app.windows = [FakeWindow(), FakeWindow(visible=False)]
        with synchronous(), mock.patch.object(capture, "ocr_region", **ocr):
            app.translate_screen_region()
        self.assertFalse(app._ocr_running)
        return app, [w.visible for w in app.windows]

    def test_cancel_restores_windows(self):
        app, visible = self.run_ocr(return_value=None)
        self.assertEqual(visible, [True, False])
        self.assertEqual((app.notes, app.shown), ([], []))

    def test_capture_error_restores_windows(self):
        app, visible = self.run_ocr(side_effect=capture.CaptureError("grim yok"))
        self.assertEqual(visible, [True, False])
        self.assertEqual(app.notes[0][1], "grim yok")

    def test_unexpected_error_is_notified(self):
        app, visible = self.run_ocr(side_effect=OSError("boom"))
        self.assertEqual(visible, [True, False])
        self.assertIn("boom", app.notes[0][1])

    def test_no_text_restores_windows(self):
        app, visible = self.run_ocr(return_value="")
        self.assertEqual(visible, [True, False])
        self.assertEqual(app.notes[0][0], "Metin bulunamadı")

    def test_success_opens_quick_window(self):
        app, _ = self.run_ocr(return_value="hello")
        self.assertEqual(app.shown, ["hello"])


class SelectionTest(unittest.TestCase):
    def test_capture_error_is_notified(self):
        app = FakeApp()
        with synchronous(), mock.patch.object(capture, "selected_text",
                                              side_effect=capture.CaptureError("wl-paste yok")):
            app.translate_selection()
        self.assertEqual(app.notes[0][1], "wl-paste yok")
        self.assertEqual(app.shown, [])

    def test_does_not_block_the_main_loop(self):
        app = FakeApp()
        release, done = threading.Event(), threading.Event()
        pending = []

        def slow():
            release.wait(2)
            return "slow"

        glib = SimpleNamespace(idle_add=lambda f, *a: pending.append((f, a)) or done.set())
        with mock.patch.object(app_mod, "GLib", glib), mock.patch.object(capture, "selected_text", slow):
            app.translate_selection()
            self.assertEqual((app.shown, pending), ([], []))  # returned while wl-paste still runs
            release.set()
            self.assertTrue(done.wait(2))
        f, args = pending[0]
        f(*args)
        self.assertEqual(app.shown, ["slow"])

    def test_stale_result_is_dropped(self):
        app = FakeApp()
        workers = []

        class Deferred(SyncThread):
            def start(self):
                workers.append(self.target)

        glib = SimpleNamespace(idle_add=lambda f, *a: f(*a))
        with mock.patch.multiple(app_mod, GLib=glib, threading=SimpleNamespace(Thread=Deferred)), \
                mock.patch.object(capture, "selected_text", side_effect=["new", "old"]):
            app.translate_selection()
            app.translate_selection()
            workers[1]()
            workers[0]()  # the first request finishes last
        self.assertEqual(app.shown, ["new"])

    def test_late_selection_does_not_replace_a_newer_text(self):
        app = FakeApp()
        workers, presented = [], []
        app._quick = SimpleNamespace(present_with_text=lambda text, *_: presented.append(text))

        class Deferred(SyncThread):
            def start(self):
                workers.append(self.target)

        glib = SimpleNamespace(idle_add=lambda f, *a: f(*a))
        with mock.patch.multiple(app_mod, GLib=glib, threading=SimpleNamespace(Thread=Deferred)), \
                mock.patch.object(capture, "selected_text", return_value="old selection"):
            app.translate_selection()
            app_mod.DeepLApp.show_quick(app, "newer")  # e.g. --text, a link or a history row
            workers[0]()
        self.assertEqual((presented, app.shown), (["newer"], []))

    def selected(self, **run):
        with mock.patch.object(capture.shutil, "which", return_value="/bin/wl-paste"), \
                mock.patch.object(capture.subprocess, "run", **run):
            return capture.selected_text()

    def test_no_selection_is_empty(self):
        for stderr in (b"Nothing is copied\n", b"Clipboard content is not available as a suitable type\n"):
            with self.subTest(stderr=stderr):
                self.assertEqual(self.selected(return_value=subprocess.CompletedProcess([], 1, b"", stderr)), "")

    def test_wl_paste_failures_raise_capture_error(self):
        failures = [
            {"return_value": subprocess.CompletedProcess([], 1, b"", b"Failed to connect to a Wayland server\n")},
            {"return_value": subprocess.CompletedProcess([], 1, b"", b"")},
            {"side_effect": subprocess.TimeoutExpired("wl-paste", 3)},
            {"side_effect": OSError("exec failed")},
        ]
        for failure in failures:
            with self.subTest(failure=failure), self.assertRaises(capture.CaptureError):
                self.selected(**failure)

    def test_empty_selection_never_reads_the_clipboard(self):
        calls = []

        def run(args, **_):
            calls.append(args)
            out = b"" if "--primary" in args else b"secret password"
            return subprocess.CompletedProcess(args, 0, out, b"")

        app = FakeApp()
        with synchronous(), mock.patch.object(capture.shutil, "which", return_value="/bin/wl-paste"), \
                mock.patch.object(capture.subprocess, "run", run):
            app.translate_selection()
        self.assertEqual(app.shown, [""])
        self.assertEqual(len(calls), 1)
        self.assertIn("--primary", calls[0])


class ClipboardTest(unittest.TestCase):
    def test_failures_raise_capture_error(self):
        failures = [
            {"return_value": subprocess.CompletedProcess([], 1)},
            {"side_effect": subprocess.TimeoutExpired("wl-copy", 3)},
            {"side_effect": OSError("exec failed")},
        ]
        for failure in failures:
            with self.subTest(failure=failure), \
                    mock.patch.object(capture.shutil, "which", return_value="/bin/wl-copy"), \
                    mock.patch.object(capture.subprocess, "run", **failure):
                with self.assertRaises(capture.CaptureError):
                    capture.copy_to_clipboard("x")


class HandleUriTest(unittest.TestCase):
    def handle(self, uri):
        app = FakeApp()
        with mock.patch.object(main_window, "show_page") as show_page:
            app.handle_uri(uri)
        return app.shown, show_page.call_args_list

    def test_deepl_hosts_open_in_browser(self):
        for uri in ("https://deepl.com/translator", "https://www.deepl.com/translator#en/tr/hi",
                    "http://WWW.DeepL.com:443/write"):
            with self.subTest(uri=uri):
                self.assertEqual(self.handle(uri), ([], [mock.call("translator", uri)]))

    def test_other_hosts_are_not_opened(self):
        for uri in ("https://evildeepl.com/x", "https://deepl.com.evil.com/", "https://evil.com/?deepl.com",
                    # Browsers read "\" as "/", so the real host here is evil.com.
                    "https://evil.com\\@www.deepl.com/", "https://user@www.deepl.com/",
                    "https://evil.com%2f.deepl.com/", "https://[www.deepl.com/"):
            with self.subTest(uri=uri):
                self.assertEqual(self.handle(uri), ([uri], []))


class DataDirTest(unittest.TestCase):
    def test_browser_profile_keeps_data_dir_private(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            with mock.patch.object(main_window, "DATA_DIR", data), \
                    mock.patch.object(main_window, "find_browser", return_value="/bin/false"), \
                    mock.patch.object(main_window.subprocess, "Popen"):
                main_window.open_url("https://www.deepl.com/")
            self.assertEqual(data.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
