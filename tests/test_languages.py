import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")
os.environ["DEEPL_API_HOST"] = "http://127.0.0.1:9"  # never the real API

import importlib.util  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import api, languages  # noqa: E402


def entry(code, name, source=True, target=True):
    return {"code": code, "name": name, "usable_as_source": source, "usable_as_target": target}


class BuiltInListTest(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(len(languages.SOURCE), 1 + 114)
        self.assertEqual(len(languages.TARGET), 126 - 6)

    def test_variants(self):
        for code in ("EN", "PT", "ZH", "DE-DE", "ES-ES", "FR-FR"):
            self.assertNotIn(code, languages.TARGET)
        for code in ("DE", "ES", "FR", "DE-CH", "FR-CA", "ES-419", "EN-GB", "EN-US", "PT-BR", "PT-PT",
                     "ZH-HANS", "ZH-HANT"):
            self.assertIn(code, languages.TARGET)

    def test_names(self):
        for code, name in (("AZ", "Azerbaycanca"), ("KMR", "Kurmancî Kürtçesi"), ("CKB", "Soranî Kürtçesi"),
                           ("YUE", "Kantonca"), ("TR", "Türkçe"), ("NB", "Norveççe")):
            self.assertEqual((languages.SOURCE[code], languages.TARGET[code]), (name, name))
        self.assertEqual(languages.TARGET["PT-PT"], "Portekizce")
        for names in (languages.SOURCE, languages.TARGET):
            self.assertEqual(len(set(names.values())), len(names))

    def test_turkish_order(self):
        self.assertEqual(next(iter(languages.SOURCE)), "")
        for names in (languages.SOURCE, languages.TARGET):
            values = [name for code, name in names.items() if code]
            for before, after in (("Cava dili", "Çekçe"), ("Çince", "Danca"), ("Güney Sotho dili", "Gürcüce"),
                                  ("Hırvatça", "Hintçe"), ("Oromo dili", "Özbekçe"), ("Özbekçe", "Pampanga dili"),
                                  ("Svahili dili", "Tacikçe"), ("Zuluca", None)):
                with self.subTest(before=before, after=after):
                    if after is None:
                        self.assertEqual(values[-1], before)
                    else:
                        first = next(i for i, v in enumerate(values) if v.startswith(before))
                        second = next(i for i, v in enumerate(values) if v.startswith(after))
                        self.assertLess(first, second)


class CacheTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "deepl-linux" / "languages.json"
        patcher = mock.patch.object(languages, "CACHE_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, content, age_days=0):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        then = time.time() - age_days * 86400
        os.utime(self.file, (then, then))

    def fresh_import(self):
        """The lists as a new process would build them from the current cache."""
        spec = importlib.util.spec_from_file_location("deepl_linux._languages_probe", languages.__file__)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, XDG_CACHE_HOME=str(self.file.parent.parent)):
            spec.loader.exec_module(module)
        self.assertEqual(module.CACHE_FILE, self.file)
        return module

    def test_cache_adds_to_the_built_in_list(self):
        self.write([entry("xx", "Xish"), entry("de-AT", "German (Austrian)", source=False),
                    entry("tr", "Turkish"), entry("yy", "Yish", target=False),
                    # Left out of the built-in target list on purpose:
                    entry("en", "English"), entry("pt", "Portuguese"), entry("zh", "Chinese"),
                    entry("de-DE", "German", source=False), entry("es-ES", "Spanish", source=False),
                    entry("fr-FR", "French", source=False)])
        new = self.fresh_import()
        self.assertEqual(set(new.SOURCE) - set(languages.SOURCE), {"XX", "YY"})
        self.assertEqual(set(new.TARGET) - set(languages.TARGET), {"XX", "DE-AT"})
        self.assertEqual(set(languages.SOURCE) - set(new.SOURCE), set())
        self.assertEqual(set(languages.TARGET) - set(new.TARGET), set())
        self.assertEqual(new.SOURCE["XX"], "Xish")
        self.assertEqual(new.SOURCE["TR"], "Türkçe")
        self.assertEqual(next(iter(new.SOURCE)), "")
        codes = list(new.TARGET)  # new entries are sorted in by name, not appended
        self.assertLess(codes.index("DE-AT"), codes.index("HU"))  # "German ..." before "Macarca"
        self.assertLess(codes.index("XX"), codes.index("ZU"))     # "Xish" before "Zuluca"

    def test_bad_or_missing_cache_is_ignored(self):
        built_in = (languages.SOURCE, languages.TARGET)
        for content in (None, b"", b"{", b"\xff\xfe\x00", b"5", b'{"a": 1}', b"[1, null, []]", b"[" * 100000,
                        [{"code": "xx"}], [entry("xx", 5)], [entry(5, "X")], [entry("xx", "")],
                        [entry("x y", "X")], [entry("xx", "\ud800")]):
            with self.subTest(content=content and content[:40]):
                self.file.unlink(missing_ok=True)
                if content is not None:
                    self.write(content)
                new = self.fresh_import()
                self.assertEqual((new.SOURCE, new.TARGET), built_in)
                self.assertTrue(languages.cache_is_stale())

    def test_age(self):
        self.write([entry("xx", "Xish")], age_days=6)
        self.assertFalse(languages.cache_is_stale())
        self.write([entry("xx", "Xish")], age_days=8)
        self.assertTrue(languages.cache_is_stale())
        self.assertIn("XX", self.fresh_import().SOURCE)  # an old list is still used

    def refresh(self, key="k:fx", **languages_call):
        with mock.patch.object(api.DeepLClient, "languages", autospec=True, **languages_call) as call:
            languages.refresh(key)
        return call.call_count

    def test_refresh_writes_the_cache(self):
        before = dict(languages.SOURCE)
        self.assertEqual(self.refresh(return_value=[api.Language("XX", "Xish", True, False)]), 1)
        self.assertEqual(json.loads(self.file.read_text()), [entry("XX", "Xish", target=False)])
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])  # no temporary file left
        self.assertEqual(languages.SOURCE, before)  # shows up on the next start
        self.assertEqual(self.fresh_import().SOURCE["XX"], "Xish")

    def test_refresh_only_when_needed(self):
        self.assertEqual(self.refresh(key="", return_value=[]), 0)
        self.write([entry("xx", "Xish")])
        self.assertEqual(self.refresh(return_value=[]), 0)

    def test_refresh_failures_are_silent_and_keep_the_old_cache(self):
        self.write([entry("xx", "Xish")], age_days=8)
        old = self.file.read_bytes()
        for failure in ({"side_effect": api.DeepLError("Bağlantı hatası")}, {"return_value": []}):
            with self.subTest(failure=failure):
                self.assertEqual(self.refresh(**failure), 1)
                self.assertEqual(self.file.read_bytes(), old)
        with mock.patch.object(languages.os, "replace", side_effect=OSError("disk full")):
            self.refresh(return_value=[api.Language("YY", "Yish", True, True)])
        self.assertEqual(self.file.read_bytes(), old)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])


if __name__ == "__main__":
    unittest.main()
