"""Quick window, settings and history window tests. Windows are built but never shown."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["no_proxy"] = "*"
os.environ["DEEPL_API_HOST"] = "http://127.0.0.1:9"  # never the real API, even from a stray thread

import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from unittest import mock  # noqa: E402

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib  # noqa: E402

from deepl_linux import capture, quick  # noqa: E402
from deepl_linux.api import Translation  # noqa: E402
from deepl_linux.config import Config  # noqa: E402
from deepl_linux.history_window import HistoryWindow  # noqa: E402
from deepl_linux.settings import SettingsDialog  # noqa: E402

DISPLAY = Gdk.Display.get_default()
APP = None


class FakeDeepL(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        server.requests.append(req)
        server.gate.wait(5)
        source = req.get("source_lang") or server.detected
        body = json.dumps({"translations": [{"detected_source_language": source,
                                             "text": f"[{req['target_lang']}] {req['text'][0]}"}]}).encode()
        self.send_response(server.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def app_instance():
    global APP
    if APP is None:
        APP = Adw.Application(application_id="io.github.deepl_linux.Test", flags=Gio.ApplicationFlags.NON_UNIQUE)
        APP.register(None)
    return APP


def pump(seconds=0.02):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.iteration(False):
            pass
        time.sleep(0.002)


@unittest.skipUnless(DISPLAY, "GTK needs a display")
class GtkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDeepL)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.requests, self.server.status, self.server.detected = [], 200, "EN"
        self.server.gate = threading.Event()
        self.server.gate.set()
        env = mock.patch.dict(os.environ, DEEPL_API_HOST=f"http://127.0.0.1:{self.server.server_port}")
        for patcher in (env, mock.patch.object(quick, "DEBOUNCE_MS", 30),
                        mock.patch.object(quick.QuickWindow, "present", lambda self: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("DEEPL_AUTH_KEY", None)  # restored by patch.dict

        self.app = app_instance()
        self.app.config = Config(api_key="test:fx")
        self.records = []
        self.app.record_history = self.record_history

    def record_history(self, source, target, sl, tl, replace_id=None):
        rid = replace_id or len(self.records) + 1
        self.records.append((source, sl, tl, replace_id, rid))
        return rid


class QuickTest(GtkTest):
    def setUp(self):
        super().setUp()
        self.window = quick.QuickWindow(self.app)
        self.toasts = []
        self.window.toasts.add_toast = lambda toast: self.toasts.append(toast.get_title())
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.settle)

    def settle(self):
        """Let the debounce timer and all requests finish."""
        self.server.gate.set()
        pump(0.08)
        end = time.monotonic() + 3
        while time.monotonic() < end and (self.window.spinner.get_visible() or self.window._debounce_id):
            pump()
        pump(0.08)

    def present(self, text, **kwargs):
        self.window.present_with_text(text, **kwargs)
        self.settle()

    def type(self, text):
        self.window.source_view.get_buffer().set_text(text)
        self.settle()

    def source_text(self):
        return quick._buffer_text(self.window.source_view)

    def target_text(self):
        return quick._buffer_text(self.window.target_view)

    def langs(self):
        return self.window.source_dd.code, self.window.target_dd.code

    def requests(self):
        return [(r.get("source_lang", ""), r["target_lang"], r["text"][0]) for r in self.server.requests]

    def swap(self):
        self.server.requests.clear()
        self.window._on_swap()
        self.settle()

    def assert_cannot_copy(self):
        with mock.patch.object(capture, "copy_to_clipboard") as copy:
            self.window.copy_btn.emit("clicked")
            self.window._on_key(None, Gdk.KEY_Return, 0, Gdk.ModifierType.CONTROL_MASK)
        copy.assert_not_called()

    # 1
    def test_one_request_per_presented_text(self):
        self.present("one")
        self.assertEqual(len(self.server.requests), 1)
        self.present("two")  # replacing existing text
        self.assertEqual([r[2] for r in self.requests()], ["one", "two"])

    # 2
    def test_swap_sends_one_request_and_keeps_english_variant(self):
        self.app.config.source_lang, self.app.config.target_lang = "TR", "EN-GB"
        self.present("merhaba")
        self.swap()
        self.assertEqual(self.requests(), [("EN", "TR", "[EN-GB] merhaba")])
        self.assertEqual((self.app.config.source_lang, self.app.config.target_lang), ("EN", "TR"))
        self.swap()
        self.assertEqual(self.requests(), [("TR", "EN-GB", "[TR] [EN-GB] merhaba")])
        self.assertEqual(self.langs(), ("TR", "EN-GB"))

    def test_swap_with_detected_source(self):
        self.present("hello")
        self.swap()
        self.assertEqual(self.requests(), [("TR", "EN-US", "[TR] hello")])
        self.assertEqual(self.toasts, [])

    def test_impossible_swap_is_explained(self):
        self.window._on_swap()  # nothing translated: the source language is unknown
        self.assertEqual(len(self.toasts), 1)
        self.server.detected = "TR"  # detected language equals the target
        self.present("merhaba")
        self.swap()
        self.assertEqual(len(self.toasts), 2)
        self.assertEqual((self.langs(), self.requests()), (("", "TR"), []))

    # 3
    def test_old_translation_cannot_be_copied_while_translating(self):
        self.present("one")
        self.server.gate.clear()
        self.window.source_view.get_buffer().set_text("two")
        pump(0.15)
        self.assert_cannot_copy()

    def test_old_translation_cannot_be_copied_after_an_error(self):
        self.present("one")
        self.server.status = 403
        self.type("two")
        self.assertIn("geçersiz", self.window.status.get_label())
        self.assert_cannot_copy()

    def test_old_translation_cannot_be_copied_without_a_key(self):
        self.present("one")
        self.app.config.api_key = ""
        self.type("two")
        self.assert_cannot_copy()

    def test_copy_failure_is_shown_and_window_stays(self):
        self.present("one")
        closed = []
        self.window.close = lambda: closed.append(1)
        with mock.patch.object(capture, "copy_to_clipboard", side_effect=capture.CaptureError("wl-copy <yok>")):
            self.window.copy_translation()
        self.assertEqual((self.toasts, closed), (["wl-copy &lt;yok&gt;"], []))

    def test_unexpected_error_in_worker_is_shown(self):
        with mock.patch.object(quick.DeepLClient, "translate", side_effect=RuntimeError("boom")):
            self.present("one")
        self.assertIn("RuntimeError", self.window.status.get_label())
        self.assertFalse(self.window.spinner.get_visible())

    # 4
    def test_deleting_the_text_drops_the_pending_response(self):
        self.server.gate.clear()
        self.window.present_with_text("one")
        pump(0.1)
        self.window.source_view.get_buffer().set_text("")
        self.assertFalse(self.window.spinner.get_visible())
        self.settle()
        self.assertEqual((self.target_text(), self.records), ("", []))
        self.assertIn("yazın", self.window.status.get_label())

    # history sessions (shared contract)
    def test_history_entry_is_replaced_within_a_typing_session(self):
        self.present("he")
        self.type_more("llo")
        self.type_more(" you")
        self.assertEqual([r[3] for r in self.records], [None, 1, 1])
        self.present("other")
        self.assertIsNone(self.records[-1][3])
        self.type("")
        self.type("new")
        self.assertIsNone(self.records[-1][3])

    def type_more(self, text):
        buf = self.window.source_view.get_buffer()
        buf.insert(buf.get_end_iter(), text)
        self.settle()

    # 7
    def test_history_languages_do_not_carry_over(self):
        self.present("hallo", source="DE", target="FR")
        self.assertEqual(self.requests(), [("DE", "FR", "hallo")])
        self.type_more(" welt")  # editing the entry keeps its languages
        self.assertEqual(self.langs(), ("DE", "FR"))
        self.present("next")
        self.assertEqual(self.requests()[-1], ("", "TR", "next"))

    def test_history_languages_end_when_the_text_is_deleted(self):
        self.present("hallo", source="DE", target="FR")
        self.type("")
        self.type("next")
        self.assertEqual(self.requests()[-1], ("", "TR", "next"))

    def test_changing_one_language_saves_only_that_one(self):
        self.present("hallo", source="DE", target="FR")
        self.window.target_dd.select("IT")
        self.settle()
        self.assertEqual((self.app.config.source_lang, self.app.config.target_lang), ("", "IT"))

    # 8
    def test_repeated_translation_comes_from_the_cache(self):
        self.present("one")
        self.present("two")
        self.present("one")
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(self.target_text(), "[TR] one")
        self.assertEqual(self.records[-1][0], "one")
        self.app.config.formality = "prefer_more"
        self.present("one")
        self.window.target_dd.select("DE")
        self.settle()
        self.assertEqual(len(self.server.requests), 4)

    def test_cache_is_limited(self):
        with mock.patch.object(quick, "CACHE_SIZE", 2, create=True):
            for text in ("a", "b", "a", "c", "a", "b"):
                self.present(text)
        self.assertEqual([r[2] for r in self.requests()], ["a", "b", "c", "b"])
        self.assertEqual(quick.CACHE_SIZE, 50)


    def type_without_waiting(self, text):
        """Type more and leave the translation pending: the old one is still on screen."""
        buf = self.window.source_view.get_buffer()
        buf.insert(buf.get_end_iter(), text)
        self.assertTrue(self.window._debounce_id)
        self.assertTrue(self.target_text())

    def test_outdated_translation_cannot_be_copied_before_the_debounce(self):
        self.present("one")
        self.type_without_waiting(" two")
        self.assert_cannot_copy()
        self.assertEqual(len(self.toasts), 2)  # the button and Ctrl+Enter each explain

    def test_swap_with_pending_text_keeps_what_was_typed(self):
        self.present("one")
        self.type_without_waiting(" two")
        self.swap()
        self.assertEqual(self.source_text(), "one two")
        self.assertEqual(self.requests(), [("TR", "EN-US", "one two")])

    def test_late_old_response_does_not_replace_a_newer_cached_one(self):
        release, returned, calls = threading.Event(), threading.Event(), []

        def translate(_client, *_args):
            calls.append(1)
            if len(calls) > 1:
                return Translation("new", "EN")
            release.wait(5)
            returned.set()
            return Translation("old", "EN")

        with mock.patch.object(quick.DeepLClient, "translate", translate):
            self.addCleanup(release.set)
            self.window.present_with_text("one")
            pump(0.05)
            self.present("one")  # asked again before the first answer: the second one is faster
            self.assertEqual(self.target_text(), "new")
            release.set()
            self.assertTrue(returned.wait(2))
            pump(0.1)
            self.present("two")
            self.present("one")
        self.assertEqual(self.target_text(), "new")

    def test_swap_of_history_languages_stays_temporary(self):
        self.present("hallo", source="DE", target="FR")
        with mock.patch.object(Config, "save") as save:
            self.swap()
        save.assert_not_called()
        self.assertEqual((self.app.config.source_lang, self.app.config.target_lang), ("", "TR"))
        self.assertEqual(self.requests(), [("FR", "DE", "[FR] hallo")])
        self.type_more("!")
        self.assertEqual(self.langs(), ("FR", "DE"))
        self.present("next")
        self.assertEqual(self.requests()[-1], ("", "TR", "next"))

    def test_swap_of_history_languages_keeps_the_preferred_variant(self):
        self.app.config.source_lang, self.app.config.target_lang = "TR", "EN-US"
        self.present("merhaba")
        self.swap()  # EN -> TR; EN-US is now the preferred English
        self.present("hallo", source="DE", target="EN-GB")
        self.swap()
        self.present("hello")
        self.swap()
        self.assertEqual((self.app.config.source_lang, self.app.config.target_lang), ("TR", "EN-US"))


class HistoryWindowTest(GtkTest):
    def test_copy_failure_is_shown(self):
        window = HistoryWindow(self.app)
        self.addCleanup(window.destroy)
        toasts = []
        window.toasts.add_toast = lambda toast: toasts.append(toast.get_title())
        with mock.patch.object(capture, "copy_to_clipboard", side_effect=capture.CaptureError("wl-copy yok")):
            window._copy("x")
        self.assertEqual(toasts, ["wl-copy yok"])


class SettingsTest(GtkTest):
    # 9
    def test_clearing_history_needs_confirmation(self):
        cleared, dialogs = [], []
        self.app.history = mock.Mock(clear=lambda: cleared.append(1))
        with mock.patch.object(capture, "installed_ocr_languages", return_value=[]):
            settings = SettingsDialog(self.app)
        with mock.patch.object(Adw.AlertDialog, "present", lambda dialog, parent: dialogs.append(dialog)):
            settings._on_clear_history()
            settings._on_clear_history()
        self.assertEqual((cleared, len(dialogs)), ([], 2))
        self.assertEqual(dialogs[0].get_close_response(), "cancel")
        dialogs[0].emit("response", "cancel")
        self.assertEqual(cleared, [])
        dialogs[1].emit("response", "clear")
        self.assertEqual(cleared, [1])


if __name__ == "__main__":
    unittest.main()
