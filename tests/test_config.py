"""Settings for smart target language selection."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import json  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import config  # noqa: E402
from deepl_linux.config import Config  # noqa: E402


class SmartTargetConfigTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "config.json"
        for name, value in (("CONFIG_DIR", self.file.parent), ("CONFIG_FILE", self.file)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_old_file_gets_the_defaults(self):
        self.file.write_text(json.dumps({"target_lang": "DE"}))
        loaded = Config.load()
        self.assertEqual((loaded.target_lang, loaded.smart_target, loaded.second_lang), ("DE", True, ""))

    def test_values_are_saved_and_loaded(self):
        Config(smart_target=False, second_lang="DE").save()
        loaded = Config.load()
        self.assertEqual((loaded.smart_target, loaded.second_lang), (False, "DE"))

    def test_invalid_values_are_ignored(self):
        for second in ("XX", "EN", 5, None):
            with self.subTest(second=second):
                self.file.write_text(json.dumps({"second_lang": second, "smart_target": "no"}))
                loaded = Config.load()
                self.assertEqual((loaded.smart_target, loaded.second_lang), (True, ""))

    def test_context_is_saved_loaded_and_validated(self):
        self.assertEqual(Config().context, "")
        Config(context="Yazılım arayüzü").save()
        self.assertEqual(Config.load().context, "Yazılım arayüzü")
        for bad in (5, None, ["x"], "\ud800"):
            with self.subTest(bad=bad):
                self.file.write_text(json.dumps({"context": bad, "target_lang": "DE"}))
                loaded = Config.load()
                self.assertEqual((loaded.context, loaded.target_lang), ("", "DE"))

    def test_selection_icon_is_saved_loaded_and_validated(self):
        self.assertTrue(Config().selection_icon)
        Config(selection_icon=False).save()
        self.assertFalse(Config.load().selection_icon)
        for bad in ("no", 0, None):
            with self.subTest(bad=bad):
                self.file.write_text(json.dumps({"selection_icon": bad}))
                self.assertTrue(Config.load().selection_icon)

    def test_automatic_second_language(self):
        self.assertEqual(Config().second_for("TR"), "EN-US")
        self.assertEqual(Config().second_for("DE"), "EN-US")
        self.assertEqual(Config().second_for("EN-GB"), "TR")
        self.assertEqual(Config().second_for("EN-US"), "TR")
        self.assertEqual(Config(second_lang="DE").second_for("EN-US"), "DE")

    def test_picking_the_second_language_as_target_keeps_the_pair(self):
        cfg = Config(target_lang="TR")
        cfg.set_target("EN-GB")  # the automatic second language of TR is English
        self.assertEqual((cfg.target_lang, cfg.second_lang), ("EN-GB", "TR"))
        cfg.set_target("TR")
        self.assertEqual((cfg.target_lang, cfg.second_lang), ("TR", "EN-GB"))

    def test_other_target_changes_leave_the_second_language(self):
        cfg = Config(target_lang="TR")
        cfg.set_target("DE")
        self.assertEqual((cfg.target_lang, cfg.second_lang), ("DE", ""))
        cfg = Config(target_lang="EN-GB", second_lang="EN-US")
        cfg.set_target("EN-US")  # same language, only another variant
        self.assertEqual((cfg.target_lang, cfg.second_lang), ("EN-US", "EN-US"))


if __name__ == "__main__":
    unittest.main()
