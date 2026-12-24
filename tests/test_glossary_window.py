"""Glossary window with a fake glossary module. The window is built but never shown."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import types  # noqa: E402
import unittest  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from unittest import mock  # noqa: E402

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib  # noqa: E402

from deepl_linux import glossary_window  # noqa: E402
from deepl_linux.api import DeepLError  # noqa: E402
from deepl_linux.config import Config  # noqa: E402

DISPLAY = Gdk.Display.get_default()
APP = None


@dataclass(frozen=True)
class Term:
    source_lang: str
    target_lang: str
    source: str
    target: str


class GlossaryError(Exception):
    pass


class FakeGlossary:
    def __init__(self):
        self.terms, self.pending, self.synced = [], False, []
        self.damaged = False
        self.gate = threading.Event()
        self.gate.set()
        self.error = None

    def add(self, term):
        if not term.source or not term.target:
            raise GlossaryError("Terim boş olamaz.")
        self.terms = [t for t in self.terms if (t.source_lang, t.target_lang, t.source)
                      != (term.source_lang, term.target_lang, term.source)] + [term]
        self.pending, self.damaged = True, False

    def remove(self, term):
        self.terms.remove(term)
        self.pending, self.damaged = True, False

    def sync(self, client):
        self.synced.append((client.auth_key, list(self.terms)))
        self.gate.wait(5)
        if self.error:
            raise self.error
        self.pending = False


def app_instance():
    global APP
    if APP is None:
        APP = Adw.Application(application_id="io.github.deepl_linux.GlossaryTest",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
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
class GlossaryWindowTest(unittest.TestCase):
    def setUp(self):
        module = types.ModuleType("deepl_linux.glossary")
        module.Term, module.GlossaryError = Term, GlossaryError
        for patcher in (mock.patch.dict(sys.modules, {"deepl_linux.glossary": module}),
                        mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("DEEPL_AUTH_KEY", None)
        self.app = app_instance()
        self.app.config = Config(api_key="test:fx")
        self.app.glossary = self.glossary = FakeGlossary()
        self.open()

    def open(self):
        self.window = glossary_window.GlossaryWindow(self.app)
        self.toasts = []
        self.window.toasts.add_toast = lambda toast: self.toasts.append(toast.get_title())
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.settle)

    def settle(self):
        self.glossary.gate.set()
        end = time.monotonic() + 3
        pump()
        while self.window._syncing and time.monotonic() < end:
            pump()

    def add(self, source, target):
        self.window.source_entry.set_text(source)
        self.window.target_entry.set_text(target)
        self.window.add_btn.emit("clicked")

    def rows(self):
        rows, i = [], 0
        while (row := self.window.list.get_row_at_index(i)) is not None:
            rows.append(row)
            i += 1
        return rows

    def titles(self):
        return [r.get_title() for r in self.rows()]

    def page(self):
        return self.window.stack.get_visible_child_name()

    def status(self):
        return self.window.status.get_label()

    def test_window_basics(self):
        self.assertTrue(self.window.get_hide_on_close())
        self.assertEqual((self.window.source_dd.code, self.window.target_dd.code), ("EN", "TR"))
        for dropdown in (self.window.source_dd, self.window.target_dd):
            self.assertNotIn("", dropdown.codes)
            self.assertFalse([c for c in dropdown.codes if "-" in c])
        self.assertEqual(self.page(), "empty")

    def test_damaged_file_is_explained_and_not_synced(self):
        self.assertFalse(self.window.warning.get_visible())
        self.glossary.damaged = self.glossary.pending = True
        self.window._on_opened()
        self.settle()
        self.assertTrue(self.window.warning.get_visible())
        self.assertIn("glossary.json.bak", self.window.warning.get_label())
        self.assertEqual(self.glossary.synced, [])
        self.assertNotIn("eşitlendi", self.status())
        self.add("a", "1")
        self.settle()
        self.assertFalse(self.window.warning.get_visible())
        self.assertEqual(len(self.glossary.synced), 1)

    def test_hint_says_where_the_glossary_applies(self):
        self.assertIn("belge çevirisinde yalnız kaynak dil seçiliyken", self.window.hint.get_label())

    def test_adding_saves_locally_then_syncs(self):
        self.glossary.gate.clear()
        self.add("  pull request ", "çekme isteği")
        self.assertEqual(self.glossary.terms, [Term("EN", "TR", "pull request", "çekme isteği")])
        self.assertEqual(self.titles(), ["pull request → çekme isteği"])
        self.assertEqual(self.rows()[0].get_subtitle(), "İngilizce → Türkçe")
        self.assertEqual((self.page(), self.status()), ("list", "Kaydediliyor…"))
        self.assertEqual((self.window.source_entry.get_text(), self.window.target_entry.get_text()), ("", ""))
        self.settle()
        self.assertEqual(self.status(), "DeepL ile eşitlendi")
        self.assertEqual(self.glossary.synced, [("test:fx", self.glossary.terms)])
        self.assertFalse(self.window.retry_btn.get_visible())

    def test_invalid_term_is_explained(self):
        self.add("", "x")
        self.assertEqual(self.toasts, ["Terim boş olamaz."])
        self.assertEqual((self.glossary.synced, self.window.target_entry.get_text()), ([], "x"))

    def test_deleting_a_term(self):
        self.add("a <b>", "c & d")
        self.settle()
        self.assertEqual(self.titles(), ["a &lt;b&gt; → c &amp; d"])
        self.rows()[0].delete_btn.emit("clicked")
        self.settle()
        self.assertEqual((self.glossary.terms, self.page(), len(self.glossary.synced)), ([], "empty", 2))

    def test_search(self):
        self.add("Issue", "İş kaydı")
        self.add("merge", "birleştirme")
        self.window.search.set_text("iş")
        self.window.refresh()
        self.assertEqual(self.titles(), ["Issue → İş kaydı"])
        self.window.search.set_text("MERGE")
        self.window.refresh()
        self.assertEqual(self.titles(), ["merge → birleştirme"])
        self.window.search.set_text("yok")
        self.window.refresh()
        self.assertEqual((self.titles(), self.page()), ([], "nothing"))

    def test_one_sync_at_a_time_and_again_after_changes(self):
        self.glossary.gate.clear()
        self.add("a", "1")
        pump(0.05)
        self.add("b", "2")
        self.add("c", "3")
        pump(0.05)
        self.assertEqual(len(self.glossary.synced), 1)
        self.settle()
        self.assertEqual([len(terms) for _, terms in self.glossary.synced], [1, 3])
        self.assertEqual(self.status(), "DeepL ile eşitlendi")

    def test_error_can_be_retried(self):
        self.glossary.error = DeepLError("Bağlantı hatası")
        self.add("a", "1")
        self.settle()
        self.assertIn("Bağlantı hatası", self.status())
        self.assertTrue(self.window.retry_btn.get_visible())
        self.glossary.error = None
        self.window.retry_btn.emit("clicked")
        self.settle()
        self.assertEqual(self.status(), "DeepL ile eşitlendi")
        self.assertFalse(self.window.retry_btn.get_visible())

    def test_unexpected_error_is_shown(self):
        self.glossary.error = RuntimeError("boom")
        self.add("a", "1")
        self.settle()
        self.assertIn("RuntimeError", self.status())

    def test_without_a_key_the_term_stays_local(self):
        self.app.config.api_key = ""
        self.add("a", "1")
        self.settle()
        self.assertEqual((len(self.glossary.terms), self.glossary.synced), (1, []))
        self.assertIn("API anahtarı", self.status())

    def test_unsent_changes_are_sent_when_the_window_opens(self):
        self.glossary.add(Term("EN", "TR", "a", "1"))
        self.window._on_opened()
        self.settle()
        self.assertEqual((self.titles(), len(self.glossary.synced)), (["a → 1"], 1))
        self.window._on_opened()
        self.settle()
        self.assertEqual(len(self.glossary.synced), 1)


if __name__ == "__main__":
    unittest.main()
