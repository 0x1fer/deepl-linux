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
from email.utils import formatdate  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import api  # noqa: E402

OK = json.dumps({"translations": [{"detected_source_language": "EN", "text": "merhaba"}]}).encode()


class Scripted(BaseHTTPRequestHandler):
    """Answers with the queued (status, body, headers) entries; None drops the connection."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests += 1
        self.server.path = self.path
        reply = self.server.replies.pop(0) if self.server.replies else (200, OK, {})
        if reply is None:
            self.close_connection = True
            return
        code, body, headers = reply
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.requests, self.server.replies, self.sleeps = 0, [], []
        env = mock.patch.dict(os.environ, DEEPL_API_HOST=f"http://127.0.0.1:{self.server.server_port}")
        clock = mock.patch.object(api, "time", SimpleNamespace(sleep=self.sleeps.append, time=time.time),
                                  create=True)
        for patcher in (env, clock):
            patcher.start()
            self.addCleanup(patcher.stop)

    def translate(self, key="good:fx"):
        return api.DeepLClient(key).translate("hello", "TR")


class ErrorTest(ServerTest):
    def test_timeout(self):
        with mock.patch.object(api._opener, "open", side_effect=TimeoutError("timed out")):
            with self.assertRaisesRegex(api.DeepLError, "zaman aşımı"):
                self.translate()

    def test_broken_response(self):
        for body in (b"{", b"\xff\xfe\x00", b"<html>", b"{}", b"[]", b"null", b'{"translations": []}',
                     b'{"translations": [{"text": 5}]}'):
            with self.subTest(body=body):
                self.server.replies = [(200, body, {})]
                with self.assertRaises(api.DeepLError):
                    self.translate()

    def test_languages(self):
        body = json.dumps([
            {"lang": "de", "name": "German", "status": "stable", "usable_as_source": True,
             "usable_as_target": True, "features": {}},
            {"lang": "zh-Hans", "name": "Chinese (simplified)", "status": "stable",
             "usable_as_source": False, "usable_as_target": True, "features": {}},
        ]).encode()
        self.server.replies = [(200, body, {})]
        self.assertEqual(api.DeepLClient("good:fx").languages(), [
            api.Language("DE", "German", True, True),
            api.Language("ZH-HANS", "Chinese (simplified)", False, True)])
        self.assertEqual(self.server.path, "/v3/languages?resource=translate_text")

    def test_broken_usage_and_language_responses(self):
        for call, body in (("usage", b"[]"), ("usage", b'{"character_count": "x"}'),
                           ("languages", b"[1]"), ("languages", b'{"a": 1}'), ("languages", b"{}"),
                           ("languages", b'[{"lang": "de"}]'), ("languages", b'[{"lang": 1, "name": "x"}]')):
            with self.subTest(call=call, body=body):
                self.server.replies = [(200, body, {})]
                with self.assertRaises(api.DeepLError):
                    getattr(api.DeepLClient("good:fx"), call)()

    def test_unusable_key_is_reported_without_echoing_it(self):
        for key in ("anahtar-ş:fx", "\ud800", "secret\nkey"):
            with self.subTest(key=key):
                with self.assertRaises(api.DeepLError) as ctx:
                    self.translate(key)
                self.assertNotIn("secret", str(ctx.exception))
        self.assertEqual(self.server.requests, 0)

    def test_dropped_connection(self):
        self.server.replies = [None]
        with self.assertRaisesRegex(api.DeepLError, "Bağlantı"):
            self.translate()

    def test_any_other_failure(self):
        with mock.patch.object(api._opener, "open", side_effect=RuntimeError("boom")):
            with self.assertRaises(api.DeepLError):
                self.translate()


    def test_unencodable_text(self):
        with self.assertRaises(api.DeepLError):
            api.DeepLClient("good:fx").translate("a\ud800b", "TR")
        self.assertEqual(self.server.requests, 0)

    def test_unencodable_translation_from_server(self):
        body = json.dumps({"translations": [{"text": "\ud800"}]}).encode()
        self.server.replies = [(200, body, {})]
        with self.assertRaises(api.DeepLError):
            self.translate()

    def test_server_message_does_not_reveal_the_key(self):
        body = json.dumps({"message": "unknown key secret-key:fx, see docs"}).encode()
        self.server.replies = [(400, body, {})]
        with self.assertRaises(api.DeepLError) as ctx:
            self.translate("secret-key:fx")
        self.assertNotIn("secret-key", str(ctx.exception))
        self.assertIn("see docs", str(ctx.exception))


class RedirectTest(ServerTest):
    def test_redirects_are_not_followed(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        other.requests, other.replies = 0, []
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        location = {"Location": f"http://127.0.0.1:{other.server_port}/elsewhere"}

        for code in (301, 302, 303, 307, 308):
            for call in (self.translate, api.DeepLClient("good:fx").usage):  # POST and GET
                with self.subTest(code=code, call=call.__name__):
                    other.requests = 0
                    self.server.replies = [(code, b"", location)]
                    with self.assertRaisesRegex(api.DeepLError, str(code)):
                        call()
                    self.assertEqual(other.requests, 0)


class RetryTest(ServerTest):
    def test_temporary_errors_are_retried_twice_with_growing_delays(self):
        for code in (429, 529, 500, 503, 504):
            with self.subTest(code=code):
                self.server.requests, self.sleeps[:] = 0, []
                self.server.replies = [(code, b"{}", {})] * 2
                self.assertEqual(self.translate().text, "merhaba")
                self.assertEqual(self.server.requests, 3)
                self.assertEqual(len(self.sleeps), 2)
                self.assertLess(self.sleeps[0], self.sleeps[1])

    def test_gives_up_after_two_retries(self):
        self.server.replies = [(503, b"{}", {})] * 5
        with self.assertRaisesRegex(api.DeepLError, "503"):
            self.translate()
        self.assertEqual(self.server.requests, 3)

    def test_permanent_errors_are_not_retried(self):
        for code in (456, 400, 403, 404, 413):
            with self.subTest(code=code):
                self.server.requests = 0
                self.server.replies = [(code, b"{}", {})]
                with self.assertRaises(api.DeepLError):
                    self.translate()
                self.assertEqual((self.server.requests, self.sleeps), (1, []))

    def test_retry_after_seconds(self):
        self.server.replies = [(429, b"{}", {"Retry-After": "7"})]
        self.translate()
        self.assertEqual(self.sleeps, [7])

    def test_retry_after_date(self):
        self.server.replies = [(503, b"{}", {"Retry-After": formatdate(time.time() + 10, usegmt=True)})]
        self.translate()
        self.assertTrue(7 < self.sleeps[0] <= 10, self.sleeps)

    def test_too_long_retry_after_is_not_cut_short(self):
        self.server.replies = [(429, b"{}", {"Retry-After": "3600"})]
        with self.assertRaises(api.DeepLError):
            self.translate()
        self.assertEqual((self.server.requests, self.sleeps), (1, []))


if __name__ == "__main__":
    unittest.main()
