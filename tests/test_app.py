import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import contextlib  # noqa: E402
import io  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import __version__  # noqa: E402
from deepl_linux import app as app_mod  # noqa: E402
from deepl_linux import capture, languages, main_window, paste, selection_icon  # noqa: E402
from deepl_linux.api import DeepLError  # noqa: E402
from deepl_linux.config import APP_ID, Config  # noqa: E402
from deepl_linux.quick import QuickWindow  # noqa: E402

TERMINAL = {"address": "0xab", "class": "kitty"}


def setUpModule():
    # Never ask the real compositor, whichever test starts a selection.
    # Nor may the real selection of whoever runs the tests be watched.
    for patcher in (mock.patch.object(paste, "active_window", return_value=None),
                    mock.patch.object(selection_icon, "available", return_value=False)):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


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
        self._quick = self._glossary_win = self._document_win = None
        self._selection_icon = None
        self._glossary_key = self.config.effective_api_key
        self.paste_window = None

    def __getattr__(self, name):
        return getattr(app_mod.DeepLApp, name).__get__(self)

    def get_windows(self):
        return self.windows

    def show_quick(self, text="", source=None, target=None, paste_window=None):
        self.shown.append(text)
        self.paste_window = paste_window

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


class PasteWindowTest(unittest.TestCase):
    def select(self, window):
        app = FakeApp()
        order = []

        def active_window():
            order.append("window")
            return window

        with synchronous(), mock.patch.object(paste, "active_window", active_window), \
                mock.patch.object(capture, "selected_text", lambda: order.append("text") or "hi"):
            app.translate_selection()
        self.assertEqual(order, ["window", "text"])
        return app

    def test_remembers_the_window_the_selection_came_from(self):
        self.assertEqual(self.select(TERMINAL).paste_window, TERMINAL)

    def test_an_empty_selection_has_no_target_window(self):
        app = FakeApp()
        app._selection_done(0, "", None, TERMINAL)
        self.assertEqual((app.shown, app.paste_window), ([""], None))

    def test_our_own_window_is_not_a_target(self):
        self.assertIsNone(self.select({"address": "0x1", "class": APP_ID}).paste_window)

    def test_set_before_the_window_translates_and_cleared_on_other_paths(self):
        app = FakeApp()
        seen = []
        app._quick = SimpleNamespace(present_with_text=lambda *_: seen.append(app.paste_window))
        app_mod.DeepLApp.show_quick(app, "a", paste_window=TERMINAL)
        app_mod.DeepLApp.show_quick(app, "b")  # --text, OCR, tray, history...
        self.assertEqual(seen, [TERMINAL, None])

    def test_failing_lookup_does_not_stop_the_translation(self):
        app = FakeApp()
        with synchronous(), mock.patch.object(paste, "active_window", side_effect=RuntimeError("x")), \
                mock.patch.object(capture, "selected_text", return_value="hi"):
            app.translate_selection()
        self.assertEqual((app.shown, app.paste_window), (["hi"], None))


class PasteTranslationTest(unittest.TestCase):
    def paste(self, window=TERMINAL, copy=None, into=None):
        app = FakeApp()
        app.paste_window = window
        app._quick = FakeWindow()
        steps = []

        def copy_to_clipboard(text):
            steps.append(("copy", text))
            if copy:
                raise copy

        def paste_into(target):
            steps.append(("paste", target, app._quick.visible))
            if into:
                raise into

        with synchronous(), mock.patch.object(capture, "copy_to_clipboard", copy_to_clipboard), \
                mock.patch.object(paste, "paste_into", paste_into):
            app.paste_translation("merhaba")
        return app, steps

    def test_copies_hides_and_pastes(self):
        app, steps = self.paste()
        self.assertEqual(steps, [("copy", "merhaba"), ("paste", TERMINAL, False)])
        self.assertEqual(app.notes, [])

    def test_failure_is_notified_and_the_text_stays_on_the_clipboard(self):
        for error in (paste.PasteError("Hedef pencereye odaklanılamadı."), RuntimeError("boom")):
            with self.subTest(error=error):
                app, _ = self.paste(into=error)
                self.assertIn(str(error), app.notes[0][1])
                self.assertIn("Çeviri panoda", app.notes[0][1])

    def test_without_a_target_window_nothing_is_hidden_or_typed(self):
        app, steps = self.paste(window=None)
        self.assertEqual(steps, [("copy", "merhaba")])
        self.assertTrue(app._quick.visible)
        self.assertIn("Çeviri panoda", app.notes[0][1])

    def test_clipboard_failure(self):
        app, steps = self.paste(copy=capture.CaptureError("wl-copy yok"))
        self.assertEqual(steps, [("copy", "merhaba")])
        self.assertTrue(app._quick.visible)
        self.assertEqual(app.notes[0][1], "wl-copy yok")


class GlossarySyncTest(unittest.TestCase):
    def make(self, key="k:fx", error=None):
        app = FakeApp()
        app.config.api_key = key
        keys = []

        def sync(client):
            keys.append(client.auth_key)
            if error:
                raise error

        app.glossary = SimpleNamespace(sync=sync, pending=True, terms=[],
                                       use_key=lambda key: keys.append(f"use {key}"))
        return app, keys

    def run_with(self, call):
        with synchronous(), mock.patch.dict(os.environ, DEEPL_AUTH_KEY=""):
            call()

    def test_syncs_with_the_current_key(self):
        app, keys = self.make()
        self.run_with(app.sync_glossary)
        self.assertEqual(keys, ["k:fx"])

    def test_without_a_key_nothing_happens(self):
        app, keys = self.make(key="")
        self.run_with(app.sync_glossary)
        self.assertEqual(keys, [])

    def test_failure_is_only_logged(self):
        app, _ = self.make(error=DeepLError("kota", 456))
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.run_with(app.sync_glossary)
        self.assertIn("kota", log.getvalue())
        self.assertEqual(app.notes, [])

    def test_a_new_key_syncs_once(self):
        app, keys = self.make(key="old:fx")
        app._glossary_key = "old:fx"
        self.run_with(app.on_config_changed)
        app.config.api_key = "new:fx"
        self.run_with(app.on_config_changed)
        self.run_with(app.on_config_changed)
        self.assertEqual(keys, ["use new:fx", "new:fx"])  # switched before anything is sent

    def test_a_removed_key_stops_the_old_account_being_used(self):
        app, keys = self.make(key="")
        app._glossary_key = "old:fx"
        self.run_with(app.on_config_changed)
        self.assertEqual(keys, ["use "])


class StartupTest(unittest.TestCase):
    def start(self, pending, terms=()):
        app = FakeApp()
        actions, timers, synced, tray = {}, [], [], {}
        app.hold = lambda: None
        app.add_action = lambda action: actions.update({action.get_name(): action})
        app.set_accels_for_action = lambda *_: None
        app.get_dbus_connection = lambda: None
        app.refresh_languages = lambda: synced.append("languages")
        app.sync_glossary = lambda: synced.append("glossary")
        app.show_glossary = lambda: synced.append("show glossary")
        app.show_documents = lambda: synced.append("show documents")
        app.glossary = SimpleNamespace(pending=pending, terms=list(terms),
                                       use_key=lambda key: synced.append("use key"))
        fake_tray = SimpleNamespace(TrayIcon=lambda *a, items, **kw: tray.update(items))
        glib = SimpleNamespace(timeout_add_seconds=lambda seconds, f: timers.append((seconds, f)))
        with mock.patch.object(app_mod.Adw.Application, "do_startup"), \
                mock.patch.multiple(app_mod, Gtk=mock.MagicMock(), Gdk=mock.MagicMock(), GLib=glib), \
                mock.patch.dict(sys.modules, {"deepl_linux.tray": fake_tray}):
            app_mod.DeepLApp.do_startup(app)
        return app, actions, timers, synced, tray

    def test_new_windows_have_actions_and_tray_items(self):
        _app, actions, _timers, synced, tray = self.start(pending=False)
        synced.clear()
        actions["glossary"].activate(None)
        actions["documents"].activate(None)
        tray["Terim sözlüğü"]()
        tray["Belge çevir"]()
        self.assertEqual(synced, ["show glossary", "show documents"] * 2)

    def test_languages_are_checked_daily_while_running(self):
        _app, _actions, timers, synced, _tray = self.start(pending=False)
        self.assertEqual([seconds for seconds, _ in timers], [24 * 3600])
        synced.clear()
        self.assertTrue(timers[0][1]())  # True: keep the timer
        self.assertEqual(synced, ["languages"])

    def test_pending_glossary_is_sent_at_startup(self):
        self.assertIn("glossary", self.start(pending=True)[3])
        self.assertIn("glossary", self.start(pending=False, terms=["a term"])[3])  # maybe a new key
        self.assertNotIn("glossary", self.start(pending=False)[3])

    def test_the_account_is_chosen_before_the_first_sync(self):
        synced = self.start(pending=True)[3]
        self.assertLess(synced.index("use key"), synced.index("glossary"))
        self.assertIn("use key", self.start(pending=False)[3])


class FakeIcon:
    def __init__(self, app=None, error=None):
        self.app, self.error, self.calls = app, error, []

    def _call(self, name):
        self.calls.append(name)
        if self.error:
            raise self.error

    def start(self):
        self._call("start")

    def stop(self):
        self._call("stop")

    def dismiss(self):
        self._call("dismiss")


class SelectionIconAppTest(unittest.TestCase):
    def usable(self, value=True, icon=FakeIcon):
        return mock.patch.multiple(selection_icon, available=lambda: value, SelectionIcon=icon)

    def test_started_stopped_and_started_again_with_the_setting(self):
        app = FakeApp()
        with self.usable():
            app.on_config_changed()  # no quick window yet: the icon is still handled
            app.config.selection_icon = False
            app.on_config_changed()
            app.config.selection_icon = True
            app.on_config_changed()
        self.assertIs(app._selection_icon.app, app)
        self.assertEqual(app._selection_icon.calls, ["start", "stop", "start"])

    def test_not_created_when_switched_off_or_unusable(self):
        for enabled, usable in ((False, True), (True, False)):
            with self.subTest(enabled=enabled, usable=usable):
                app = FakeApp()
                app.config.selection_icon = enabled
                with self.usable(usable):
                    app._update_selection_icon()
                self.assertIsNone(app._selection_icon)

    def test_startup_starts_it(self):
        with self.usable():
            app = StartupTest.start(self, pending=False)[0]
        self.assertEqual(app._selection_icon.calls, ["start"])

    def test_a_failing_icon_stops_neither_startup_nor_translation(self):
        def broken(app):
            raise RuntimeError("bozuk")

        with self.usable(icon=broken), contextlib.redirect_stderr(io.StringIO()) as log:
            app = StartupTest.start(self, pending=True)[0]
        self.assertIn("bozuk", log.getvalue())

        app._selection_icon = FakeIcon(error=RuntimeError("bozuk"))
        with contextlib.redirect_stderr(io.StringIO()), synchronous(), \
                mock.patch.object(capture, "selected_text", return_value="hi"):
            app.translate_selection()
            app._update_selection_icon()
        self.assertEqual(app.shown, ["hi"])

    def test_every_translation_path_hides_the_icon_first(self):
        app = FakeApp()
        app._quick = SimpleNamespace(present_with_text=lambda *_: None)
        app._selection_icon = icon = FakeIcon()
        app_mod.DeepLApp.show_quick(app, "a")
        self.assertEqual(icon.calls, ["dismiss"])
        with mock.patch.object(app_mod, "threading", mock.Mock()):
            app.translate_selection()
        self.assertEqual(icon.calls, ["dismiss"] * 2)
        with mock.patch.object(app_mod, "GLib", mock.Mock()):
            app.translate_screen_region()
        self.assertEqual(icon.calls, ["dismiss"] * 3)

    def test_shutdown_stops_it(self):
        app = app_mod.DeepLApp()
        self.addCleanup(app.history.db.close)
        app._selection_icon = icon = FakeIcon()
        with mock.patch.object(app_mod.Adw.Application, "do_shutdown"):
            app.do_shutdown()
        self.assertEqual(icon.calls, ["stop"])


class NewWindowTest(unittest.TestCase):
    def test_created_once_and_presented(self):
        for method, module, name in (("show_glossary", "glossary_window", "GlossaryWindow"),
                                     ("show_documents", "document_window", "DocumentWindow")):
            with self.subTest(method=method):
                app, made, presented = FakeApp(), [], []

                def window(owner):
                    made.append(owner)
                    return SimpleNamespace(present=lambda: presented.append(1))

                fake = SimpleNamespace(**{name: window})
                with mock.patch.dict(sys.modules, {f"deepl_linux.{module}": fake}):
                    getattr(app, method)()
                    getattr(app, method)()
                self.assertEqual((made, len(presented)), ([app], 2))


class CommandLineTest(unittest.TestCase):
    def real_app(self):
        app = app_mod.DeepLApp()
        self.addCleanup(app.history.db.close)
        return app

    def test_version_is_printed_without_contacting_a_running_copy(self):
        app = self.real_app()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(app.run(["deepl-linux", "--version"]), 0)
        self.assertEqual(out.getvalue(), f"deepl-linux {__version__}\n")
        self.assertFalse(app.get_is_registered())

    def test_links_arrive_as_arguments(self):
        app = self.real_app()
        self.assertFalse(app.get_flags() & app_mod.Gio.ApplicationFlags.HANDLES_OPEN)
        fake = FakeApp()
        options = SimpleNamespace(end=lambda: SimpleNamespace(unpack=dict))
        cmdline = SimpleNamespace(get_options_dict=lambda: options,
                                  get_arguments=lambda: ["deepl-linux", "deepl://translate?text=hi"])
        app_mod.DeepLApp.do_command_line(fake, cmdline)
        self.assertEqual(fake.shown, ["hi"])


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
