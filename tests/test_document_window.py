"""Document translation window with a fake client. The window is built but never shown."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib  # noqa: E402

from deepl_linux import document_window  # noqa: E402
from deepl_linux.api import DeepLError  # noqa: E402
from deepl_linux.config import Config  # noqa: E402

DISPLAY = Gdk.Display.get_default()
APP = None


def error(message, code=None):
    e = DeepLError(message)
    e.code = code
    return e


def status(state, seconds=None, billed=None, message=""):
    return SimpleNamespace(status=state, seconds_remaining=seconds, billed_characters=billed, message=message)


class FakeClient:
    """Stands for DeepLClient; the class attributes are reset by every test."""

    def __init__(self, key):
        self.key = key

    @classmethod
    def reset(cls):
        cls.uploads, cls.polls, cls.downloads, cls.contents = [], [], [], []
        cls.statuses = [status("done", billed=50000)]  # the last one repeats
        cls.upload_error = None
        cls.download_errors = []
        cls.quota = (1000, 500000)
        cls.gate = threading.Event()
        cls.gate.set()

    def usage(self):
        if isinstance(self.quota, Exception):
            raise self.quota
        return self.quota

    def upload_document(self, path, target_lang, source_lang=None, formality=None, glossary_id="",
                        content=None):
        self.uploads.append((Path(path).name, target_lang, source_lang, formality, glossary_id))
        self.contents.append(content)
        if self.upload_error:
            raise self.upload_error
        return SimpleNamespace(id="d1", key="k1")

    def document_status(self, document):
        self.gate.wait(5)
        self.polls.append((self.key, document.id))
        answer = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def download_document(self, document, destination):
        self.downloads.append(Path(destination).name)
        if self.download_errors:
            raise self.download_errors.pop(0)
        with open(destination, "x") as f:
            f.write("çeviri")


def app_instance():
    global APP
    if APP is None:
        APP = Adw.Application(application_id="io.github.deepl_linux.DocumentTest",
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


class FileRulesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def file(self, name, data=b"x"):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def sized(self, name, size):
        path = self.dir / name
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def test_size_limits_of_the_free_plan(self):
        kb, mb = 1024, 1024 * 1024
        for limit, extensions in ((10 * mb, "docx doc pptx xlsx pdf odt rtf xml xlf xliff"),
                                  (1 * mb, "txt md json yaml yml properties strings resx"),
                                  (5 * mb, "html htm"), (150 * kb, "srt vtt"), (3 * mb, "jpg jpeg png")):
            for extension in extensions.split():
                with self.subTest(extension=extension):
                    ok = self.sized(f"a.{extension.upper()}", limit)
                    self.assertEqual(document_window.file_problem(ok, "k:fx"), "")
                    big = self.sized(f"b.{extension}", limit + 1)
                    self.assertIn("büyük", document_window.file_problem(big, "k:fx"))
                    self.assertEqual(document_window.file_problem(big, "pro-key"), "")

    def test_unusable_files(self):
        self.assertIn("desteklenmiyor", document_window.file_problem(self.file("a.exe"), "k:fx"))
        self.assertIn("boş", document_window.file_problem(self.file("a.txt", b""), "k:fx"))
        self.assertTrue(document_window.file_problem(self.dir / "yok.txt", "k:fx"))
        (self.dir / "d.txt").mkdir()
        self.assertTrue(document_window.file_problem(self.dir / "d.txt", "k:fx"))
        with mock.patch.object(document_window.os, "access", return_value=False):
            self.assertIn("yazılamıyor", document_window.file_problem(self.file("b.txt"), "k:fx"))

    def test_cost(self):
        for extension in "docx doc pptx xlsx pdf odt rtf jpg jpeg png".split():
            self.assertEqual(document_window.estimate(self.file(f"a.{extension}")), (50_000, True))
        self.assertEqual(document_window.estimate(self.file("a.txt", "şğü ab".encode())), (6, False))
        self.assertEqual(document_window.estimate(self.file("a.resx", "şğü ab".encode("utf-16"))), (6, False))
        self.assertEqual(document_window.estimate(self.file("a.srt", "abc".encode("utf-8-sig"))), (3, False))

    def test_output_name_never_hits_an_existing_file(self):
        source = self.file("ad.son.txt")
        first = document_window.output_path(source, "TR")
        self.assertEqual(first, self.dir / "ad.son.TR.txt")
        first.write_text("x")
        second = document_window.output_path(source, "TR")
        self.assertEqual(second.name, "ad.son.TR (2).txt")
        second.symlink_to(self.dir / "nowhere")  # a dangling link is taken too
        self.assertEqual(document_window.output_path(source, "TR").name, "ad.son.TR (3).txt")

    def test_doc_comes_back_as_docx(self):
        for name in ("eski.doc", "eski.DOC"):
            self.assertEqual(document_window.output_path(self.file(name), "TR").name, "eski.TR.docx")

    def test_long_output_name_is_shortened(self):
        output = document_window.output_path(self.file("ş" * 120 + ".docx"), "EN-GB")
        self.assertLessEqual(len(output.name.encode()), 240)
        self.assertTrue(output.name.endswith(".EN-GB.docx"))


@unittest.skipUnless(DISPLAY, "GTK needs a display")
class DocumentWindowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        FakeClient.reset()
        self.sleeps, self.dialogs = [], []
        for patcher in (mock.patch.object(document_window, "DeepLClient", FakeClient),
                        mock.patch.object(document_window, "_sleep", self.sleeps.append),
                        mock.patch.object(Adw.AlertDialog, "present",
                                          lambda dialog, parent: self.dialogs.append(dialog)),
                        mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("DEEPL_AUTH_KEY", None)
        self.app = app_instance()
        self.app.config = Config(api_key="test:fx")
        self.app.glossary = SimpleNamespace(request_id="g1", revision=0)
        self.window = document_window.DocumentWindow(self.app)
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.settle)

    def settle(self):
        FakeClient.gate.set()
        pump()
        end = time.monotonic() + 3
        while self.window._working and time.monotonic() < end:
            pump()

    def file(self, name="rapor.docx", data=b"x"):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def ask(self):
        """Press "Çevir" and return the confirmation dialog."""
        count = len(self.dialogs)
        self.window.translate_btn.emit("clicked")
        end = time.monotonic() + 3
        while len(self.dialogs) == count and time.monotonic() < end:
            pump()
        return self.dialogs[-1]

    def confirm(self):
        self.ask().emit("response", "translate")
        self.settle()

    def status(self):
        return self.window.status.get_label()

    def test_window_basics(self):
        self.assertTrue(self.window.get_hide_on_close())
        self.assertEqual((self.window.source_dd.code, self.window.target_dd.code), ("", "TR"))
        self.assertFalse(self.window.translate_btn.get_sensitive())
        self.assertFalse(self.window.folder_btn.get_visible())

    def test_file_information(self):
        self.window.select_file(self.file())
        self.assertIn("rapor.docx", self.window.info.get_label())
        self.assertIn("en az 50.000", self.window.info.get_label())
        self.assertTrue(self.window.translate_btn.get_sensitive())
        self.window.select_file(self.file("a.txt", b"x" * 1234))
        self.assertIn("yaklaşık 1.234 karakter", self.window.info.get_label())
        self.window.select_file(self.file("a.exe"))
        self.assertIn("desteklenmiyor", self.status())
        self.assertFalse(self.window.translate_btn.get_sensitive())

    def test_dropped_files(self):
        one = Gio.File.new_for_path(str(self.file()))
        self.assertTrue(self.window._on_drop(None, Gdk.FileList.new_from_list([one]), 0, 0))
        self.assertIn("rapor.docx", self.window.info.get_label())
        self.assertFalse(self.window._on_drop(None, Gdk.FileList.new_from_list([one, one]), 0, 0))
        self.assertIn("tek", self.status())

    def test_the_same_language_cannot_be_chosen(self):
        self.window.select_file(self.file())
        self.window.source_dd.select("EN")
        self.window.target_dd.select("EN-GB")
        self.assertFalse(self.window.translate_btn.get_sensitive())
        self.assertIn("aynı", self.status())
        self.window.target_dd.select("DE")
        self.assertTrue(self.window.translate_btn.get_sensitive())
        self.assertNotIn("aynı", self.status())

    def test_confirmation_shows_cost_and_quota_and_defaults_to_cancel(self):
        self.window.select_file(self.file())
        dialog = self.ask()
        self.assertEqual((dialog.get_default_response(), dialog.get_close_response()), ("cancel", "cancel"))
        self.assertEqual(dialog.get_response_label("cancel"), "Vazgeç")
        for words in ("rapor.docx", "en az 50.000", "Kalan kota: 499.000"):
            self.assertIn(words, dialog.get_body())
        self.assertNotIn("yetmeyebilir", dialog.get_body())
        self.assertFalse(self.window.translate_btn.get_sensitive())
        dialog.emit("response", "cancel")
        self.settle()
        self.assertEqual(FakeClient.uploads, [])
        self.assertTrue(self.window.translate_btn.get_sensitive())

    def test_confirmation_without_a_quota_and_with_too_little(self):
        self.window.select_file(self.file())
        FakeClient.quota = error("yok")
        dialog = self.ask()
        self.assertNotIn("Kalan kota", dialog.get_body())
        dialog.emit("response", "cancel")
        FakeClient.quota = (499_000, 500_000)
        self.assertIn("yetmeyebilir", self.ask().get_body())
        self.dialogs[-1].emit("response", "cancel")

    def test_translation_is_saved_next_to_the_original(self):
        FakeClient.statuses = [status("queued"), status("translating", seconds=7)] \
            + [status("translating")] * 4 + [status("done", billed=51234)]
        self.window.select_file(self.file())
        self.confirm()
        self.assertEqual(FakeClient.uploads, [("rapor.docx", "TR", None, "default", "")])
        self.assertEqual((self.dir / "rapor.TR.docx").read_text(), "çeviri")
        self.assertEqual(self.sleeps, [1, 2, 4, 8, 10, 10])
        self.assertIn("rapor.TR.docx", self.status())
        self.assertIn("51.234", self.status())
        self.assertTrue(self.window.folder_btn.get_visible())
        self.confirm()  # once more: nothing is overwritten
        self.assertTrue((self.dir / "rapor.TR (2).docx").exists())

    def test_chosen_source_language_allows_the_glossary(self):
        self.window.select_file(self.file())
        self.window.source_dd.select("EN")
        self.app.config.formality = "prefer_more"
        self.confirm()
        self.assertEqual(FakeClient.uploads, [("rapor.docx", "TR", "EN", "prefer_more", "g1")])

    def test_one_document_at_a_time_and_it_survives_closing(self):
        FakeClient.gate.clear()
        self.window.select_file(self.file())
        self.ask().emit("response", "translate")
        pump(0.05)
        self.assertFalse(self.window.translate_btn.get_sensitive())
        self.assertFalse(self.window.choose_btn.get_sensitive())
        self.window.select_file(self.file("b.txt"))
        self.assertIn("rapor.docx", self.window.info.get_label())
        self.window.close()
        self.settle()
        self.assertTrue((self.dir / "rapor.TR.docx").exists())
        self.assertTrue(self.window.choose_btn.get_sensitive())

    def test_failed_upload_is_not_repeated(self):
        FakeClient.upload_error = error("Bağlantı hatası", None)
        self.window.select_file(self.file())
        self.confirm()
        self.assertEqual((len(FakeClient.uploads), FakeClient.polls), (1, []))
        self.assertIn("Bağlantı hatası", self.status())
        self.assertFalse(self.window.retry_btn.get_visible())
        self.assertTrue(self.window.translate_btn.get_sensitive())

    def test_passing_network_errors_are_ridden_out(self):
        FakeClient.statuses = [error("ağ"), error("meşgul", 503), error("yavaş", 429), status("done", billed=3)]
        self.window.select_file(self.file("a.txt"))
        self.confirm()
        self.assertEqual((len(FakeClient.uploads), len(FakeClient.polls)), (1, 4))
        self.assertTrue((self.dir / "a.TR.txt").exists())

    def test_retry_after_a_long_outage_does_not_upload_again(self):
        FakeClient.statuses = [error("ağ yok")]
        self.window.select_file(self.file())
        self.confirm()
        self.assertEqual(len(FakeClient.polls), document_window.POLL_ATTEMPTS)
        self.assertIn("ağ yok", self.status())
        self.assertTrue(self.window.retry_btn.get_visible())
        self.assertIn("yeniden ücretlenir", self.ask().get_body())  # pressing "Çevir" instead
        self.dialogs[-1].emit("response", "cancel")
        self.assertTrue(self.window.retry_btn.get_visible())
        FakeClient.statuses = [status("done", billed=1)]
        self.app.config.api_key = "other:fx"  # the document belongs to the first key
        self.window.retry_btn.emit("clicked")
        self.settle()
        self.assertEqual((len(FakeClient.uploads), FakeClient.polls[-1]), (1, ("test:fx", "d1")))
        self.assertTrue((self.dir / "rapor.TR.docx").exists())
        self.assertFalse(self.window.retry_btn.get_visible())

    def test_a_failed_new_upload_keeps_the_waiting_document(self):
        FakeClient.statuses = [error("ağ yok")]
        self.window.select_file(self.file())
        self.confirm()
        FakeClient.upload_error = error("kota", 456)
        self.window.select_file(self.file("b.txt"))
        self.confirm()
        self.assertIn("kota", self.status())
        self.assertTrue(self.window.retry_btn.get_visible())
        self.assertEqual(self.window.retry_btn.get_tooltip_text(), "rapor.docx")
        FakeClient.statuses = [status("done", billed=1)]
        self.window.retry_btn.emit("clicked")
        self.settle()
        self.assertTrue((self.dir / "rapor.TR.docx").exists())
        self.assertFalse(self.window.retry_btn.get_visible())

    def test_a_client_error_is_not_polled_again_but_keeps_the_document(self):
        FakeClient.statuses = [error("yasak", 403)]
        self.window.select_file(self.file())
        self.confirm()
        self.assertEqual(len(FakeClient.polls), 1)
        self.assertTrue(self.window.retry_btn.get_visible())

    def test_failed_download_can_be_retried(self):
        FakeClient.download_errors = [OSError("disk dolu")]
        self.window.select_file(self.file())
        self.confirm()
        self.assertIn("disk dolu", self.status())
        self.window.retry_btn.emit("clicked")
        self.settle()
        self.assertEqual(len(FakeClient.uploads), 1)
        self.assertTrue((self.dir / "rapor.TR.docx").exists())

    def test_server_side_failure(self):
        FakeClient.statuses = [status("error", message="Kaynak ve hedef dil aynı")]
        self.window.select_file(self.file())
        self.confirm()
        self.assertIn("Kaynak ve hedef dil aynı", self.status())
        self.assertFalse(self.window.retry_btn.get_visible())
        self.assertEqual(FakeClient.downloads, [])

    def keep_jobs(self):
        """The jobs that reach the confirmation."""
        jobs, confirm = [], self.window._confirm
        self.window._confirm = lambda job, *args: jobs.append(job) or confirm(job, *args)
        return jobs

    def test_what_was_confirmed_is_what_gets_uploaded(self):
        path = self.file("a.txt", b"confirmed")
        self.window.select_file(path)
        dialog = self.ask()
        path.write_bytes(b"changed while the dialog was open")
        dialog.emit("response", "translate")
        self.settle()
        self.assertEqual(FakeClient.contents, [b"confirmed"])

    def test_size_limit_holds_for_what_was_read(self):
        path = self.file("a.srt")
        self.window.select_file(path)
        path.write_bytes(b"x" * (150 * 1024 + 1))  # it grew after the check of the file
        with mock.patch.object(document_window, "file_problem", return_value=""):
            self.window.translate_btn.emit("clicked")
        pump(0.05)
        self.assertEqual(self.dialogs, [])
        self.assertIn("büyük", self.status())

    def test_content_is_released_when_no_longer_needed(self):
        jobs = self.keep_jobs()
        self.window.select_file(self.file())
        FakeClient.gate.clear()
        self.ask().emit("response", "translate")
        pump(0.05)
        self.assertIsNone(jobs[-1].content)  # already while DeepL is translating
        self.settle()
        FakeClient.upload_error = error("kota", 456)
        self.confirm()
        self.assertIsNone(jobs[-1].content)
        self.ask().emit("response", "cancel")
        self.assertIsNone(jobs[-1].content)
        self.assertEqual(FakeClient.contents, [b"x", b"x"])

    def test_without_a_key_nothing_is_asked(self):
        self.app.config.api_key = ""
        self.window.select_file(self.file())
        self.window.translate_btn.emit("clicked")
        pump(0.05)
        self.assertEqual(self.dialogs, [])
        self.assertIn("API anahtarı", self.status())


if __name__ == "__main__":
    unittest.main()
