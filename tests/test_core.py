import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from deepl_linux import api, capture
from deepl_linux.history import History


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


class HistoryTest(unittest.TestCase):
    def test_growing_text_is_merged(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(Path(d) / "h.db")
            h.add("Hel", "a", "EN", "TR")
            h.add("Hello", "b", "EN", "TR")
            h.add("Other", "c", "EN", "TR")
            self.assertEqual([e.source_text for e in h.search()], ["Other", "Hello"])
            self.assertEqual(len(h.search("Hell")), 1)


class OcrCleanupTest(unittest.TestCase):
    def test_joins_wrapped_lines(self):
        self.assertEqual(capture._clean_ocr("one\ntwo\n\nthree  four\n"), "one two\n\nthree four")


if __name__ == "__main__":
    unittest.main()
