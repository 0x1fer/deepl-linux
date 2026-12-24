"""Quick window, settings and history window tests. Windows are built but never shown."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")
os.environ["no_proxy"] = "*"
os.environ["DEEPL_API_HOST"] = "http://127.0.0.1:9"  # never the real API, even from a stray thread

import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from types import SimpleNamespace  # noqa: E402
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

    def do_GET(self):  # /v2/usage
        server = self.server
        server.usage_requests.append(self.headers["Authorization"])
        server.usage_gate.wait(5)
        if server.usage is None:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(dict(zip(("character_count", "character_limit"), server.usage))).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        self.server.usage, self.server.usage_requests = None, []
        self.server.usage_gate = threading.Event()
        self.server.usage_gate.set()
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
        self.app.glossary = SimpleNamespace(request_id="", revision=0)
        self.app.paste_window = None
        self.pasted = []
        self.app.paste_translation = self.pasted.append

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
        self.app.config.smart_target = False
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

    # ----- smart target language

    def targets(self):
        """Target languages asked for since the last call."""
        targets = [r["target_lang"] for r in self.server.requests]
        self.server.requests.clear()
        return targets

    def test_text_in_the_target_language_goes_to_the_second_language(self):
        self.server.detected = "TR"
        with mock.patch.object(Config, "save") as save:
            self.present("merhaba")
        save.assert_not_called()
        self.assertEqual(self.targets(), ["TR", "EN-US"])
        self.assertEqual(self.target_text(), "[EN-US] merhaba")
        self.assertEqual(self.records, [("merhaba", "TR", "EN-US", None, 1)])
        self.assertEqual(self.window.status.get_label(), "Türkçe → İngilizce (Amerikan) · 7 karakter")
        self.assertEqual((self.langs(), self.app.config.target_lang), (("", "TR"), "TR"))

    def test_the_redirect_is_remembered_while_typing(self):
        self.server.detected = "TR"
        self.present("merhaba")
        self.targets()
        self.type_more(" dünya")
        self.assertEqual(self.targets(), ["EN-US"])
        self.server.detected = "DE"  # another language: back to the selected target
        self.type_more(" hallo")
        self.assertEqual(self.targets(), ["EN-US", "TR"])
        self.assertEqual(self.target_text(), "[TR] merhaba dünya hallo")
        self.assertEqual(self.records[-1][1:4], ("DE", "TR", 1))
        self.type_more(" welt")
        self.assertEqual(self.targets(), ["TR"])

    def test_writing_in_the_second_language_returns_to_the_target(self):
        self.server.detected = "TR"
        self.present("merhaba")
        self.targets()
        self.server.detected = "EN"
        self.type_more(" hello")
        self.assertEqual(self.targets(), ["EN-US", "TR"])

    def test_the_redirect_is_forgotten_with_the_session(self):
        self.server.detected = "TR"
        self.present("merhaba")
        self.targets()
        self.present("selam")
        self.assertEqual(self.targets(), ["TR", "EN-US"])
        self.type("")
        self.type("naber")
        self.assertEqual(self.targets(), ["TR", "EN-US"])

    def test_english_target_redirects_to_turkish(self):
        self.app.config.target_lang = "EN-GB"
        self.present("hello")
        self.assertEqual(self.targets(), ["EN-GB", "TR"])

    def test_no_extra_request_when_the_second_language_is_the_detected_one(self):
        self.app.config.second_lang = "EN-US"
        self.app.config.target_lang = "EN-GB"
        self.present("hello")
        self.assertEqual(self.targets(), ["EN-GB"])
        self.assertEqual(self.target_text(), "[EN-GB] hello")
        self.type_more(" there")
        self.assertEqual(self.targets(), ["EN-GB"])

    def test_no_redirect_when_it_does_not_apply(self):
        self.server.detected = "TR"
        self.app.config.smart_target = False
        self.present("merhaba")
        self.assertEqual(self.targets(), ["TR"])
        self.app.config.smart_target = True
        self.present("selam", source="TR", target="TR")  # history entry
        self.assertEqual(self.targets(), ["TR"])
        self.present("naber", target="TR")  # history entry with a detected source
        self.assertEqual(self.targets(), ["TR"])
        self.app.config.source_lang = "TR"
        self.present("iyi")
        self.assertEqual(self.targets(), ["TR"])

    def test_redirected_translation_comes_from_the_cache(self):
        self.server.detected = "TR"
        self.present("merhaba")
        self.targets()
        self.present("merhaba")
        self.assertEqual((self.targets(), self.target_text()), ([], "[EN-US] merhaba"))

    def test_no_follow_up_for_a_dropped_response(self):
        self.server.detected = "TR"
        self.server.gate.clear()
        self.window.present_with_text("merhaba")
        pump(0.1)
        self.window.source_view.get_buffer().set_text("")
        self.settle()
        self.assertEqual((self.targets(), self.records), (["TR"], []))

    def test_error_of_the_second_request_is_shown(self):
        def translate(_client, _text, target, *_):
            if target != "TR":
                raise quick.DeepLError("olmadı")
            return Translation("merhaba", "TR")

        with mock.patch.object(quick.DeepLClient, "translate", translate):
            self.present("merhaba")
        self.assertEqual((self.window.status.get_label(), self.target_text(), self.records), ("olmadı", "", []))
        self.assertFalse(self.window.spinner.get_visible())

    def test_swap_and_open_use_the_shown_target(self):
        self.server.detected = "TR"
        self.present("merhaba")
        opened = []
        self.app.show_main = lambda *args: opened.append(args)
        self.addCleanup(self.app.__dict__.pop, "show_main", None)
        with mock.patch.object(self.window, "close"):
            self.window._on_open_main()
        self.assertEqual(opened, [("merhaba", "TR", "EN-US")])
        self.server.detected = "EN"
        self.swap()
        self.assertEqual(self.requests(), [("EN", "TR", "[EN-US] merhaba")])
        self.assertEqual((self.app.config.source_lang, self.app.config.target_lang), ("EN", "TR"))

    def test_picking_the_second_language_keeps_the_pair(self):
        self.window.target_dd.select("EN-GB")
        self.settle()
        self.assertEqual((self.app.config.target_lang, self.app.config.second_lang), ("EN-GB", "TR"))

    def test_swapping_to_the_second_language_keeps_the_pair(self):
        self.present("hello")
        self.swap()
        self.assertEqual((self.app.config.target_lang, self.app.config.second_lang), ("EN-US", "TR"))

    # ----- quota indicator

    def wait_for(self, condition):
        end = time.monotonic() + 3
        while not condition() and time.monotonic() < end:
            pump()
        self.assertTrue(condition())

    def show_quota(self, used, limit):
        self.server.usage = (used, limit)
        self.present("")
        self.wait_for(lambda: self.window._usage == [used, limit])

    def quota_classes(self):
        return {"warning", "error"} & set(self.window.quota.get_css_classes())

    def test_quota_is_shown(self):
        self.assertFalse(self.window.quota.get_visible())
        self.show_quota(69647, 500000)
        self.assertTrue(self.window.quota.get_visible())
        self.assertEqual(self.window.quota.get_label(), "Kota: %13")
        self.assertEqual(self.window.quota.get_tooltip_text(), "69.647 / 500.000 karakter")
        self.assertEqual(self.quota_classes(), set())

    def test_translated_characters_are_added_locally(self):
        self.show_quota(1000, 500000)
        self.present("hello")
        self.present("hello")  # from the cache: free
        self.assertEqual(self.window._usage, [1005, 500000])
        self.assertEqual(self.window.quota.get_tooltip_text(), "1.005 / 500.000 karakter")
        self.server.status = 403
        self.present("failed")
        self.assertEqual(self.window._usage, [1005, 500000])
        self.assertEqual(len(self.server.usage_requests), 1)

    def test_quota_warning_and_error(self):
        with mock.patch.object(quick, "USAGE_INTERVAL", 0):
            for used, classes in ((89, set()), (90, {"warning"}), (100, {"error"}), (10, set())):
                self.show_quota(used, 100)
                self.assertEqual(self.quota_classes(), classes, used)

    def test_quota_is_hidden_without_a_real_limit(self):
        with mock.patch.object(quick, "USAGE_INTERVAL", 0):
            for limit in (0, 1_000_000_000_000):
                self.show_quota(5, 100)
                self.show_quota(5, limit)
                self.assertFalse(self.window.quota.get_visible(), limit)

    def test_quota_is_asked_at_most_every_ten_minutes(self):
        self.assertEqual(quick.USAGE_INTERVAL, 600)
        self.show_quota(1, 100)
        self.present("")
        self.assertEqual(len(self.server.usage_requests), 1)
        later = time.monotonic() + 601
        with mock.patch.object(quick, "_now", lambda: later):
            self.present("")
        self.wait_for(lambda: len(self.server.usage_requests) == 2)

    def test_quota_errors_are_silent(self):
        self.present("")
        self.wait_for(lambda: self.server.usage_requests)
        self.assertFalse(self.window.quota.get_visible())
        self.assertEqual(self.toasts, [])
        with mock.patch.object(quick, "USAGE_INTERVAL", 0):
            self.show_quota(1, 100)
            self.server.usage = None
            self.present("")
            self.wait_for(lambda: len(self.server.usage_requests) == 3)
        self.assertEqual(self.window.quota.get_label(), "Kota: %1")

    def test_quota_is_asked_again_for_a_new_key(self):
        self.show_quota(1, 100)
        self.server.usage_gate.clear()
        self.server.usage = (50, 100)
        self.app.config.api_key = "other:fx"
        self.window.refresh_key_banner()  # what the app does after a settings change
        self.assertFalse(self.window.quota.get_visible())
        self.server.usage_gate.set()
        self.wait_for(lambda: self.window.quota.get_label() == "Kota: %50")
        self.assertEqual(self.server.usage_requests[-1], "DeepL-Auth-Key other:fx")
        self.app.config.api_key = ""
        self.window.refresh_key_banner()
        self.assertFalse(self.window.quota.get_visible())

    def test_quota_does_not_delay_the_translation(self):
        self.addCleanup(self.server.usage_gate.set)
        self.server.usage_gate.clear()
        self.present("hello")
        self.assertEqual(self.target_text(), "[TR] hello")

    def test_quota_floor_does_not_warn_early(self):
        self.show_quota(896, 1000)
        self.assertEqual((self.window.quota.get_label(), self.quota_classes()), ("Kota: %89", set()))

    def test_first_quota_answer_is_taken_as_it_is(self):
        self.addCleanup(self.server.usage_gate.set)
        self.server.usage_gate.clear()
        self.server.usage = (1000, 500000)
        self.present("hello")
        self.server.usage_gate.set()
        self.wait_for(lambda: self.window._usage is not None)
        self.assertEqual(self.window._usage, [1000, 500000])

    def quota_after_translating_during_a_request(self, server_used):
        """The local value is 1006; "hello" is translated while usage() is on its way."""
        self.addCleanup(self.server.usage_gate.set)
        self.show_quota(1000, 500000)
        self.present("before")
        self.server.usage_gate.clear()
        self.server.usage = (server_used, 500000)
        with mock.patch.object(quick, "USAGE_INTERVAL", 0):
            self.present("hello")
        self.assertEqual(self.window._usage, [1011, 500000])
        answered = []
        with mock.patch.object(self.window, "_show_usage", lambda: answered.append(1)):
            self.server.usage_gate.set()
            self.wait_for(lambda: answered)
        return self.window._usage[0]

    def test_translation_during_a_quota_request_is_not_counted_twice(self):
        self.assertEqual(self.quota_after_translating_during_a_request(1011), 1011)

    def test_larger_server_quota_wins(self):
        self.assertEqual(self.quota_after_translating_during_a_request(2000), 2000)

    def test_local_count_wins_over_a_server_quota_that_lags(self):
        self.assertEqual(self.quota_after_translating_during_a_request(1006), 1011)

    def test_smaller_server_quota_means_a_new_month(self):
        self.assertEqual(self.quota_after_translating_during_a_request(3), 3)

    # ----- paste in place

    def press_paste(self):
        return self.window._on_key(None, Gdk.KEY_Return, 0,
                                   Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)

    def test_paste_is_offered_only_with_a_paste_window(self):
        self.present("one")
        self.assertEqual(self.window.paste_btn.get_label(), "Yerine yapıştır")
        self.assertFalse(self.window.paste_btn.get_visible())
        with mock.patch.object(capture, "copy_to_clipboard") as copy:
            self.press_paste()
        copy.assert_not_called()
        self.assertEqual(self.pasted, [])
        self.app.paste_window = {"address": "0x1"}
        self.present("one")
        self.assertTrue(self.window.paste_btn.get_visible())
        self.app.paste_window = None
        self.present("one")
        self.assertFalse(self.window.paste_btn.get_visible())

    def test_paste_by_button_and_shortcut(self):
        self.app.paste_window = {"address": "0x1"}
        self.present("one")
        with mock.patch.object(capture, "copy_to_clipboard") as copy:
            self.window.paste_btn.emit("clicked")
            self.assertTrue(self.press_paste())
        copy.assert_not_called()
        self.assertEqual(self.pasted, ["[TR] one", "[TR] one"])

    def test_outdated_or_missing_translation_is_not_pasted(self):
        self.app.paste_window = {"address": "0x1"}
        self.present("one")
        self.type_without_waiting(" two")
        self.window.paste_btn.emit("clicked")
        self.press_paste()
        self.assertEqual((self.pasted, len(self.toasts)), ([], 2))
        self.settle()
        self.server.gate.clear()
        self.window.source_view.get_buffer().set_text("three")
        pump(0.15)  # the request is on its way
        self.window.paste_btn.emit("clicked")
        self.press_paste()
        self.assertEqual(self.pasted, [])

    def assert_paste_forgotten(self):
        self.assertIsNone(self.app.paste_window)
        self.assertFalse(self.window.paste_btn.get_visible())

    def test_deleting_all_the_text_forgets_the_paste_window(self):
        self.app.paste_window = {"address": "0x1"}
        self.present("one")
        self.type("")
        self.assert_paste_forgotten()
        self.type("typed by hand")
        self.press_paste()
        self.assert_paste_forgotten()
        self.assertEqual(self.pasted, [])

    def test_an_empty_text_has_no_paste_window(self):
        for before in ("", "one"):
            with self.subTest(before=before):
                self.present(before)
                self.app.paste_window = {"address": "0x1"}
                self.present("")
                self.assert_paste_forgotten()

    def test_replacing_the_text_keeps_the_paste_window(self):
        self.present("old")
        self.app.paste_window = {"address": "0x1"}
        self.present("one")  # the buffer is empty for a moment
        self.window.source_dd.select("EN")
        self.settle()
        self.swap()
        self.assertEqual(self.app.paste_window, {"address": "0x1"})
        self.assertTrue(self.window.paste_btn.get_visible())

    # ----- context and glossary

    def fake_translate(self):
        calls = []

        def translate(_client, text, target, source=None, formality=None, context="", glossary_id=""):
            calls.append((source, context, glossary_id))
            return Translation(f"[{target}] {text}", source or "EN")

        patcher = mock.patch.object(quick.DeepLClient, "translate", translate)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_context_and_glossary_are_sent(self):
        calls = self.fake_translate()
        self.app.config.context, self.app.config.source_lang = "arayüz", "EN"
        self.window.source_dd.select("EN")
        self.app.glossary.request_id = "g1"
        self.present("one")
        self.assertEqual(calls, [("EN", "arayüz", "g1")])

    def test_glossary_is_sent_with_language_detection_too(self):
        calls = self.fake_translate()
        self.app.glossary.request_id = "g1"
        self.present("one")
        self.assertEqual(calls, [(None, "", "g1")])

    def test_cache_depends_on_context_and_glossary(self):
        calls = self.fake_translate()
        self.app.config.source_lang = "EN"
        self.present("one")
        for change in (lambda: setattr(self.app.config, "context", "arayüz"),
                       lambda: setattr(self.app.glossary, "request_id", "g1"),
                       lambda: setattr(self.app.glossary, "revision", 1)):
            change()
            self.present("one")
            self.present("one")
        self.assertEqual(len(calls), 4)

    def test_context_is_not_counted_in_the_quota(self):
        self.fake_translate()
        self.show_quota(1000, 500000)
        self.app.config.context = "a long context"
        self.present("hello")
        self.assertEqual(self.window._usage, [1005, 500000])

    def test_menu_offers_documents_and_glossary(self):
        model = self.window.menu.get_menu_model()
        items = {model.get_item_attribute_value(i, "label", None).get_string():
                 model.get_item_attribute_value(i, "action", None).get_string()
                 for i in range(model.get_n_items())}
        self.assertEqual((items["Belge çevir"], items["Terim sözlüğü"]), ("app.documents", "app.glossary"))

    # ----- regional variant of a history entry

    def test_double_swap_of_a_history_entry_keeps_its_variant(self):
        self.present("hallo", source="DE", target="EN-GB")
        with mock.patch.object(Config, "save") as save:
            self.swap()
            self.swap()
        save.assert_not_called()
        self.assertEqual(self.langs(), ("DE", "EN-GB"))
        self.assertEqual(self.app.config.target_lang, "TR")
        self.assertNotIn("EN", self.window._variants)

    def test_history_variant_does_not_reach_the_next_text(self):
        for leave in (lambda: self.present("next"), lambda: (self.type(""), self.type("next"))):
            self.present("hallo", source="DE", target="EN-GB")
            self.swap()
            leave()
            self.present("x", source="EN", target="DE")
            self.swap()
            self.assertEqual(self.langs(), ("DE", "EN-US"))

    # ----- answers arriving after the text or the settings changed

    def send_and_hold(self, text):
        """Present a text and return once its request waits at the server."""
        self.server.gate.clear()
        self.window.present_with_text(text)
        self.wait_for(lambda: self.server.requests)

    def answer_while_pending(self, text):
        """The answer for `text` arrives while more typed text waits for the debounce."""
        self.send_and_hold(text)
        with mock.patch.object(quick, "DEBOUNCE_MS", 500):
            buf = self.window.source_view.get_buffer()
            buf.insert(buf.get_end_iter(), " two")
        self.server.gate.set()
        pump(0.15)
        self.assertTrue(self.window._debounce_id)

    def test_outdated_answer_is_neither_shown_nor_recorded(self):
        self.app.config.smart_target = False
        self.show_quota(1000, 500000)
        self.answer_while_pending("one")
        self.assertEqual((self.target_text(), self.records), ("", []))
        self.assertEqual((self.window.spinner.get_visible(), self.window.status.get_label()),
                         (True, "Çevriliyor…"))
        self.assertEqual(self.window._usage, [1003, 500000])  # it was billed
        self.settle()
        self.assertEqual(self.target_text(), "[TR] one two")
        self.assertEqual([r[0] for r in self.records], ["one two"])
        self.assertFalse(self.window.spinner.get_visible())
        self.present("one")  # the outdated answer was cached
        self.assertEqual([r[2] for r in self.requests()], ["one", "one two"])

    def test_outdated_answer_starts_no_second_request(self):
        self.server.detected = "TR"
        self.answer_while_pending("merhaba")
        self.assertEqual(self.targets(), ["TR"])
        self.settle()
        self.assertEqual(self.targets(), ["TR", "EN-US"])

    def assert_first_answer_is_final(self, change):
        self.server.detected = "TR"
        self.send_and_hold("merhaba")
        change()
        self.settle()
        self.assertEqual((self.targets(), self.target_text()), (["TR"], "[TR] merhaba"))
        self.assertEqual(self.records, [("merhaba", "TR", "TR", None, 1)])
        self.assertFalse(self.window.spinner.get_visible())

    def test_no_second_request_after_smart_target_is_turned_off(self):
        self.assert_first_answer_is_final(lambda: setattr(self.app.config, "smart_target", False))

    def test_no_second_request_after_the_key_changes(self):
        self.assert_first_answer_is_final(lambda: setattr(self.app.config, "api_key", "other:fx"))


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
