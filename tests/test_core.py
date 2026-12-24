import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import json  # noqa: E402
import sqlite3  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

from deepl_linux import api, capture, config, history  # noqa: E402
from deepl_linux.config import Config  # noqa: E402
from deepl_linux.history import History  # noqa: E402


class FakeDeepL(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.headers["Authorization"] != "DeepL-Auth-Key good:fx":
            return self._reply(403, {"message": "Wrong key"})
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._reply(200, {"translations": [
            {"detected_source_language": "EN", "text": f"[{req['target_lang']}] {req['text'][0]}"}]})

    def do_GET(self):
        self._reply(200, {"character_count": 42, "character_limit": 500000})


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeDeepL)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def client(self, key):
        c = api.DeepLClient(key)
        c.host = self.url
        return c

    def test_host_selection(self):
        self.assertEqual(api.host_for_key("abc:fx"), api.FREE_HOST)
        self.assertEqual(api.host_for_key("abc"), api.PRO_HOST)

    def test_translate(self):
        t = self.client("good:fx").translate("Hello", "TR")
        self.assertEqual(t.text, "[TR] Hello")
        self.assertEqual(t.detected_source_language, "EN")

    def test_bad_key(self):
        with self.assertRaisesRegex(api.DeepLError, "geçersiz"):
            self.client("bad").translate("Hello", "TR")

    def test_usage(self):
        self.assertEqual(self.client("good:fx").usage(), (42, 500000))


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.addCleanup(os.umask, os.umask(0o022))


class HistoryTest(TempDirTest):
    def history(self):
        h = History(self.dir / "h.db")
        self.addCleanup(h.db.close)
        return h

    def texts(self, h, query=""):
        return [e.source_text for e in h.search(query)]

    def test_prefixes_stay_separate(self):
        h = self.history()
        first = h.add("Hello", "a", "EN", "TR")
        second = h.add("Hello world", "b", "EN", "TR")
        third = h.add("Hel", "c", "EN", "TR")
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(self.texts(h), ["Hel", "Hello world", "Hello"])

    def test_replace_id_updates_only_that_entry(self):
        h = self.history()
        first = h.add("Hel", "a", "EN", "TR")
        h.add("Other", "b", "EN", "TR")
        self.assertEqual(h.add("Hello", "c", "DE", "FR", replace_id=first), first)
        self.assertEqual(self.texts(h), ["Other", "Hello"])
        e = h.search()[1]
        self.assertEqual((e.target_text, e.source_lang, e.target_lang), ("c", "DE", "FR"))

    def test_replacing_a_deleted_entry_adds_a_new_one(self):
        h = self.history()
        gone = h.add("a", "1", "EN", "TR")
        h.delete(gone)
        new = h.add("b", "2", "EN", "TR", replace_id=gone)
        self.assertEqual(self.texts(h), ["b"])
        self.assertEqual(h.search()[0].id, new)

    def test_deleted_id_is_not_reused(self):
        h = self.history()
        stale = h.add("a", "1", "EN", "TR")
        h.clear()
        h.add("unrelated", "2", "EN", "TR")
        h.add("a b", "3", "EN", "TR", replace_id=stale)
        self.assertEqual(self.texts(h), ["a b", "unrelated"])

    def test_wildcards_are_literal(self):
        h = self.history()
        for text in ("100% sure", "100 sure", "a_b", "axb", "c\\d"):
            h.add(text, "-", "EN", "TR")
        self.assertEqual(self.texts(h, "%"), ["100% sure"])
        self.assertEqual(self.texts(h, "a_b"), ["a_b"])
        self.assertEqual(self.texts(h, "\\"), ["c\\d"])

    def test_existing_database_is_read_and_made_private(self):
        path = self.dir / "h.db"
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE history (
            id INTEGER PRIMARY KEY, created REAL NOT NULL,
            source_text TEXT NOT NULL, target_text TEXT NOT NULL,
            source_lang TEXT NOT NULL, target_lang TEXT NOT NULL)""")
        db.execute("INSERT INTO history VALUES (5, 1.0, 'old', 'eski', 'EN', 'TR')")
        db.commit()
        db.close()
        path.chmod(0o644)
        h = self.history()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(h.search(), [history.Entry(5, 1.0, "old", "eski", "EN", "TR")])
        self.assertEqual(h.add("new", "yeni", "EN", "TR"), 6)

    def test_default_location_is_private(self):
        data = self.dir / "data"
        for existing_mode in (None, 0o755):
            if existing_mode:
                data.chmod(existing_mode)
            with mock.patch.object(history, "DATA_DIR", data):
                History().db.close()
            self.assertEqual(data.stat().st_mode & 0o777, 0o700)
            self.assertEqual((data / "history.sqlite3").stat().st_mode & 0o777, 0o600)


class ConfigTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.file = self.dir / "config.json"
        self.backup = self.dir / "config.json.bak"
        patcher = mock.patch.multiple(config, CONFIG_DIR=self.dir, CONFIG_FILE=self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_backed_up(self, content: bytes):
        self.file.write_bytes(content)
        self.backup.unlink(missing_ok=True)
        Config.load().save()
        self.assertEqual(self.backup.read_bytes(), content)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(Config.load(), Config(**json.loads(self.file.read_text())))

    def test_non_dict_or_broken_file_gives_defaults_and_is_backed_up(self):
        for content in (b"[1, 2]", b'"text"', b"5", b"null", b'{"api_key": ', b"\xff\xfe\x00"):
            with self.subTest(content=content):
                self.file.write_bytes(content)
                self.assertEqual(Config.load(), Config())
                self.assert_backed_up(content)

    def test_invalid_fields_fall_back_one_by_one(self):
        raw = {"api_key": "key", "source_lang": "XX", "target_lang": ["TR"], "formality": 3,
               "ocr_languages": "eng", "history_enabled": "no", "close_on_copy": False}
        content = json.dumps(raw).encode()
        self.file.write_bytes(content)
        self.assertEqual(Config.load(), Config(api_key="key", close_on_copy=False))
        self.assert_backed_up(content)

    def test_unknown_target_and_bad_list_items(self):
        self.file.write_text(json.dumps({"source_lang": "DE", "target_lang": "EN",
                                         "ocr_languages": ["eng", 1]}))
        self.assertEqual(Config.load(), Config(source_lang="DE"))

    def test_lone_surrogate_in_key_can_be_saved(self):
        Config(api_key="\ud800").save()
        self.assertEqual(Config.load().api_key, "\ud800")

    def test_valid_file_is_not_backed_up(self):
        saved = Config(api_key="k", source_lang="EN", target_lang="DE", ocr_languages=["tur", "osd_x"])
        saved.save()
        self.assertEqual(Config.load(), saved)
        saved.save()
        self.assertFalse(self.backup.exists())


class OcrCleanupTest(unittest.TestCase):
    def test_joins_wrapped_lines(self):
        self.assertEqual(capture._clean_ocr("one\ntwo\n\nthree  four\n"), "one two\n\nthree four")


def png(width, height):
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, width, height)
    pixbuf.fill(0xFFFFFFFF)
    return bytes(pixbuf.save_to_bufferv("png", [], [])[1])


def png_size(data):
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")  # IHDR


class OcrUpscaleTest(unittest.TestCase):
    def image_given_to_tesseract(self, shot):
        inputs = []

        def run(cmd, **kwargs):
            inputs.append(kwargs.get("input"))
            return subprocess.CompletedProcess(cmd, 0, "0,0 1x1" if kwargs.get("text") else shot, b"")

        with mock.patch.object(capture, "_require", lambda tool, _package: tool), \
                mock.patch.object(capture, "installed_ocr_languages", lambda: ["eng"]), \
                mock.patch.object(capture.subprocess, "run", run):
            capture.ocr_region(["eng"])
        return inputs[-1]

    def test_image_is_doubled(self):
        self.assertEqual(png_size(self.image_given_to_tesseract(png(30, 20))), (60, 40))

    def test_huge_image_is_left_alone(self):
        shot = png(30, 20)
        with mock.patch.object(capture, "MAX_OCR_PIXELS", 60 * 40 - 1):
            self.assertEqual(self.image_given_to_tesseract(shot), shot)
        with mock.patch.object(capture, "MAX_OCR_PIXELS", 60 * 40):
            self.assertEqual(png_size(self.image_given_to_tesseract(shot)), (60, 40))
        self.assertEqual(capture.MAX_OCR_PIXELS, 40_000_000)

    def test_failed_scaling_uses_the_original(self):
        self.assertEqual(self.image_given_to_tesseract(b"not a png"), b"not a png")
        shot = png(30, 20)
        with mock.patch.object(GdkPixbuf.Pixbuf, "scale_simple", return_value=None):
            self.assertEqual(self.image_given_to_tesseract(shot), shot)


class OcrLanguageOrderTest(unittest.TestCase):
    def languages_passed(self, enabled, installed):
        calls = []

        def run(cmd, **_kwargs):
            calls.append(cmd)
            text = isinstance(_kwargs.get("text"), bool)
            return subprocess.CompletedProcess(cmd, 0, "0,0 1x1" if text else b"x", b"")

        with mock.patch.object(capture, "_require", lambda tool, _package: tool), \
                mock.patch.object(capture, "installed_ocr_languages", lambda: installed), \
                mock.patch.object(capture.subprocess, "run", run):
            capture.ocr_region(enabled)
        return calls[-1][calls[-1].index("-l") + 1]

    def test_english_goes_last(self):
        # With English first, Tesseract drops Turkish letters: "Lütfen" becomes "Liitfen".
        self.assertEqual(self.languages_passed(["eng", "tur"], ["eng", "tur"]), "tur+eng")
        self.assertEqual(self.languages_passed(["deu", "eng", "tur"], ["deu", "eng", "tur"]), "deu+tur+eng")

    def test_missing_languages_fall_back_to_english(self):
        self.assertEqual(self.languages_passed(["tur"], ["eng"]), "eng")
        self.assertEqual(self.languages_passed(["tur"], ["eng", "tur"]), "tur")


if __name__ == "__main__":
    unittest.main()
