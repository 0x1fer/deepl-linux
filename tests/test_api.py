import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")
os.environ["no_proxy"] = "*"
os.environ["DEEPL_API_HOST"] = "http://127.0.0.1:9"  # never the real API, even from a stray thread

import contextlib  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from email.parser import BytesParser  # noqa: E402
from email.policy import default  # noqa: E402
from email.utils import formatdate  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import api  # noqa: E402

OK = json.dumps({"translations": [{"detected_source_language": "EN", "text": "merhaba"}]}).encode()


class Scripted(BaseHTTPRequestHandler):
    """Answers with the queued (status, body, headers) entries; None drops the connection."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests += 1
        self.server.path = self.path
        if hasattr(self.server, "log"):
            self.server.log.append((self.command, self.path, dict(self.headers), body))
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

    do_GET = do_PUT = do_DELETE = do_POST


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
        self.server.log = []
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


def reply(data, code=200):
    return (code, json.dumps(data).encode(), {})


class TranslateOptionsTest(ServerTest):
    def sent(self, index=-1):
        return json.loads(self.server.log[index][3])

    def test_context_and_glossary_are_sent(self):
        api.DeepLClient("good:fx").translate("hello", "TR", context="a greeting", glossary_id="g1")
        self.assertEqual(self.sent(), {"text": ["hello"], "target_lang": "TR", "context": "a greeting",
                                       "glossary_id": "g1", "customizations": {"on_no_match": "skip"}})

    def test_empty_context_and_glossary_are_left_out(self):
        api.DeepLClient("good:fx").translate("hello", "TR", context="", glossary_id="")
        self.assertEqual(self.sent(), {"text": ["hello"], "target_lang": "TR"})

    def test_unencodable_context(self):
        with self.assertRaises(api.DeepLError):
            api.DeepLClient("good:fx").translate("a", "TR", context="\ud800")
        self.assertEqual(self.server.requests, 0)

    def test_deleted_glossary_is_retried_once_without_it(self):
        self.server.replies = [reply({"message": "Glossary not found"}, 404)]
        result = api.DeepLClient("good:fx").translate("hello", "TR", context="c", glossary_id="g1")
        self.assertEqual(result.text, "merhaba")
        self.assertEqual(self.server.requests, 2)
        self.assertEqual(self.sent(), {"text": ["hello"], "target_lang": "TR", "context": "c"})

    def test_second_404_and_other_errors_are_reported(self):
        for replies, requests in (([reply({}, 404)] * 2, 2), ([reply({}, 400)], 1)):
            self.server.requests, self.server.replies = 0, list(replies)
            with self.assertRaises(api.DeepLError):
                api.DeepLClient("good:fx").translate("hello", "TR", glossary_id="g1")
            self.assertEqual(self.server.requests, requests)

    def test_null_answer_with_a_glossary_is_not_sent_twice(self):
        self.server.replies = [reply(None)]
        with self.assertRaises(api.DeepLError):
            api.DeepLClient("good:fx").translate("hello", "TR", glossary_id="g1")
        self.assertEqual(self.server.requests, 1)  # every translation is billed

    def test_error_carries_the_http_code(self):
        self.server.replies = [reply({}, 456)]
        with self.assertRaises(api.DeepLError) as ctx:
            self.translate()
        self.assertEqual(ctx.exception.code, 456)
        self.assertIsNone(api.DeepLError("x").code)


class GlossaryEndpointTest(ServerTest):
    DICT = {"source_lang": "en", "target_lang": "tr", "entries": "a\tb", "entries_format": "tsv"}

    def test_requests(self):
        client = api.DeepLClient("good:fx")
        self.server.replies = [reply({"glossary_id": "g/1"}, 201), reply({}), (204, b"", {}), (204, b"", {})]
        self.assertEqual(client.create_glossary("deepl-linux", [self.DICT]), "g/1")
        client.replace_dictionary("g/1", self.DICT)
        client.delete_dictionary("g/1", "en", "tr")
        client.delete_glossary("g/1")
        self.assertEqual([entry[:2] for entry in self.server.log], [
            ("POST", "/v3/glossaries"),
            ("PUT", "/v3/glossaries/g%2F1/dictionaries"),
            ("DELETE", "/v3/glossaries/g%2F1/dictionaries?source_lang=en&target_lang=tr"),
            ("DELETE", "/v3/glossaries/g%2F1")])
        self.assertEqual(json.loads(self.server.log[0][3]), {"name": "deepl-linux", "dictionaries": [self.DICT]})
        self.assertEqual(json.loads(self.server.log[1][3]), self.DICT)

    def test_creation_is_only_retried_on_429(self):
        client = api.DeepLClient("good:fx")
        self.server.replies = [reply({}, 503)]
        with self.assertRaises(api.DeepLError):
            client.create_glossary("deepl-linux", [self.DICT])
        self.assertEqual(self.server.requests, 1)
        self.server.replies = [reply({}, 429), reply({"glossary_id": "g1"}, 201)]
        self.assertEqual(client.create_glossary("deepl-linux", [self.DICT]), "g1")

    def test_creation_without_id(self):
        for data in ({}, {"glossary_id": 5}, {"glossary_id": ""}, []):
            self.server.replies = [reply(data, 201)]
            with self.subTest(data=data), self.assertRaises(api.DeepLError):
                api.DeepLClient("good:fx").create_glossary("deepl-linux", [self.DICT])


class DocumentTest(ServerTest):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.source = self.dir / "rapor.txt"
        self.source.write_bytes("Merhaba\r\ndünya".encode())
        self.client = api.DeepLClient("good:fx")
        self.document = api.Document("D1", "K1")

    def upload(self, path=None, **kwargs):
        return self.client.upload_document(path or self.source, "DE", **kwargs)

    def fields(self):
        """The parts of the last multipart request, by field name."""
        _method, _path, headers, body = self.server.log[-1]
        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body)
        return {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}

    def leftovers(self):
        return sorted(p.name for p in self.dir.iterdir())

    def test_upload(self):
        self.server.replies = [reply({"document_id": "D1", "document_key": "K1"})]
        document = self.upload(source_lang="TR", formality="prefer_more", glossary_id="g1")
        self.assertEqual(document, self.document)
        self.assertEqual(self.server.log[-1][:2], ("POST", "/v2/document"))
        self.assertEqual({name: part.get_payload(decode=True) for name, part in self.fields().items()},
                         {"file": "Merhaba\r\ndünya".encode(), "target_lang": b"DE", "source_lang": b"TR",
                          "formality": b"prefer_more", "glossary_id": b"g1"})
        self.assertIn(b'name="file"; filename="rapor.txt"', self.server.log[-1][3])

    def test_given_content_is_sent_without_reading_the_file(self):
        self.server.replies = [reply({"document_id": "D1", "document_key": "K1"})]
        self.upload(self.dir / "yok.txt", content=b"confirmed")
        self.assertEqual(self.fields()["file"].get_payload(decode=True), b"confirmed")
        self.assertIn(b'filename="yok.txt"', self.server.log[-1][3])

    def test_glossary_needs_a_source_language(self):
        self.server.replies = [reply({"document_id": "D1", "document_key": "K1"})]
        self.upload(glossary_id="g1", formality="default")
        self.assertEqual(set(self.fields()), {"file", "target_lang"})

    def test_file_name_cannot_inject_headers(self):
        path = self.dir / 'a"b\r\nX-Evil: 1.txt'
        path.write_bytes(b"x")
        self.server.replies = [reply({"document_id": "D1", "document_key": "K1"})]
        self.upload(path)
        body = self.server.log[-1][3]
        self.assertNotIn(b"\r\nX-Evil", body)
        line = next(l for l in body.split(b"\r\n") if b"filename=" in l)
        self.assertEqual(line.count(b'"'), 4)
        self.assertTrue(line.endswith(b'.txt"'))

    def test_upload_is_only_retried_on_429(self):
        for code in (500, 503, 504, 529):
            with self.subTest(code=code):
                self.server.requests, self.server.replies = 0, [reply({}, code)]
                with self.assertRaises(api.DeepLError) as ctx:
                    self.upload()
                self.assertEqual((ctx.exception.code, self.server.requests), (code, 1))
        self.server.requests = 0
        self.server.replies = [reply({}, 429), reply({"document_id": "D1", "document_key": "K1"})]
        self.assertEqual(self.upload(), self.document)
        self.assertEqual(self.server.requests, 2)
        self.assertIn(b"Merhaba", self.server.log[-1][3])

    def test_upload_timeout_is_long_and_not_retried(self):
        with mock.patch.object(api._opener, "open", side_effect=TimeoutError("timed out")) as opened:
            with self.assertRaisesRegex(api.DeepLError, "zaman aşımı"):
                self.upload()
        self.assertEqual(opened.call_count, 1)
        self.assertGreater(opened.call_args.kwargs["timeout"], api.TIMEOUT)

    def test_upload_errors(self):
        with self.assertRaisesRegex(api.DeepLError, "Dosya okunamadı"):
            self.upload(self.dir / "yok.txt")
        self.server.replies = [reply({}, 413)]
        with self.assertRaisesRegex(api.DeepLError, "Dosya çok büyük"):
            self.upload()
        self.server.replies = [reply({"document_id": "D1"})]
        with self.assertRaises(api.DeepLError):
            self.upload()

    def test_redirected_upload_is_not_followed_and_key_stays_hidden(self):
        self.client = api.DeepLClient("secret-key:fx")
        self.server.replies = [(307, b"", {"Location": "http://127.0.0.1:9/x"})]
        with self.assertRaisesRegex(api.DeepLError, "307"):
            self.upload()
        self.server.replies = [reply({"message": "bad secret-key:fx"}, 400)]
        with self.assertRaises(api.DeepLError) as ctx:
            self.upload()
        self.assertNotIn("secret-key", str(ctx.exception))

    def test_status(self):
        self.server.replies = [reply({"status": "translating", "seconds_remaining": 12}),
                               reply({"status": "done", "billed_characters": 50000}),
                               reply({"status": "error", "error_message": "Source equals good:fx"})]
        self.assertEqual(self.client.document_status(self.document),
                         api.DocumentStatus("translating", 12, None, ""))
        self.assertEqual(self.server.log[-1][:2], ("POST", "/v2/document/D1"))
        self.assertEqual(json.loads(self.server.log[-1][3]), {"document_key": "K1"})
        self.assertEqual(self.client.document_status(self.document),
                         api.DocumentStatus("done", None, 50000, ""))
        self.assertEqual(self.client.document_status(self.document),
                         api.DocumentStatus("error", None, None, "Source equals ***"))

    def test_unexpected_status(self):
        for data in ({}, {"status": "sleeping"}, {"status": "done", "billed_characters": "x"}, []):
            self.server.replies = [reply(data)]
            with self.subTest(data=data), self.assertRaises(api.DeepLError):
                self.client.document_status(self.document)

    def test_download(self):
        data = bytes(range(256)) * 1000
        self.server.replies = [(200, data, {})]
        target = self.dir / "sonuc.bin"
        self.assertIsNone(self.client.download_document(self.document, target))
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual(self.server.log[-1][:2], ("POST", "/v2/document/D1/result"))
        self.assertEqual(json.loads(self.server.log[-1][3]), {"document_key": "K1"})
        self.assertEqual(self.leftovers(), ["rapor.txt", "sonuc.bin"])

    def test_download_never_overwrites(self):
        link = self.dir / "link"
        link.symlink_to(self.dir / "nowhere")
        for target in (self.source, link):
            with self.subTest(target=target.name), self.assertRaisesRegex(api.DeepLError, "zaten var"):
                self.client.download_document(self.document, target)
        self.assertEqual(self.server.requests, 0)  # the result can be fetched only once
        self.assertEqual(self.source.read_bytes(), "Merhaba\r\ndünya".encode())

    def test_file_appearing_during_download_is_kept_and_so_is_the_result(self):
        target = self.dir / "sonuc.txt"
        real = api.os.link

        def late(source, destination):
            target.write_text("someone else's")
            real(source, destination)

        self.server.replies = [(200, b"translated", {})]
        with mock.patch.object(api.os, "link", late):
            with self.assertRaisesRegex(api.DeepLError, "zaten var") as ctx:
                self.client.download_document(self.document, target)
        self.assertEqual(target.read_text(), "someone else's")
        kept = next(p for p in self.dir.iterdir() if p.suffix == ".part")
        self.assertEqual(kept.read_bytes(), b"translated")
        self.assertIn(str(kept), str(ctx.exception))

    def test_download_without_hard_links(self):
        target = self.dir / "sonuc.txt"
        self.server.replies = [(200, b"translated", {})]
        with mock.patch.object(api.os, "link", side_effect=PermissionError("no hard links")):
            self.client.download_document(self.document, target)
        self.assertEqual(target.read_bytes(), b"translated")
        self.assertEqual(self.leftovers(), ["rapor.txt", "sonuc.txt"])

    def test_failed_downloads_leave_nothing_behind(self):
        target = self.dir / "sonuc.txt"
        for failure in (reply({"message": "not ready"}, 400), None):
            with self.subTest(failure=failure):
                self.server.replies = [failure]
                with self.assertRaises(api.DeepLError):
                    self.client.download_document(self.document, target)
                self.assertEqual(self.leftovers(), ["rapor.txt"])

    def test_truncated_download(self):
        response = mock.MagicMock(length=495)
        response.__enter__.return_value = response
        response.read.side_effect = [b"short", b""]
        with mock.patch.object(api._opener, "open", return_value=response):
            with self.assertRaisesRegex(api.DeepLError, "yarıda"):
                self.client.download_document(self.document, self.dir / "sonuc.txt")
        self.assertEqual(self.leftovers(), ["rapor.txt"])

    def test_unwritable_destination(self):
        with self.assertRaisesRegex(api.DeepLError, "yazılamadı"):
            self.client.download_document(self.document, self.dir / "yok" / "a.txt")
        self.assertEqual(self.server.requests, 0)


if __name__ == "__main__":
    unittest.main()
