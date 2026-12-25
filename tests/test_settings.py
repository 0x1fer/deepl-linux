"""Settings dialog: second language and searchable language lists. Never shown."""

import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")

import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, Gtk  # noqa: E402

from deepl_linux import capture, languages, selection_icon, settings  # noqa: E402
from deepl_linux.config import Config  # noqa: E402
from deepl_linux.quick import LanguageDropDown  # noqa: E402

DISPLAY = Gdk.Display.get_default()


@unittest.skipUnless(DISPLAY, "GTK needs a display")
class SettingsLanguageTest(unittest.TestCase):
    def setUp(self):
        mocks = []
        for patcher in (mock.patch.object(capture, "installed_ocr_languages", return_value=[]),
                        mock.patch.object(settings, "set_autostart"),
                        mock.patch.object(settings, "autostart_enabled", return_value=False),
                        mock.patch.object(Config, "save"),
                        mock.patch.object(selection_icon, "available", return_value=True)):
            mocks.append(patcher.start())
            self.addCleanup(patcher.stop)
        _, self.set_autostart, _, self.save, self.available = mocks

    def dialog(self, **config):
        self.app = mock.Mock(config=Config(**config))
        return settings.SettingsDialog(self.app)

    def select(self, row, code):
        row.set_selected(row.codes.index(code))

    def test_rows_show_the_saved_values(self):
        dialog = self.dialog(smart_target=False, second_lang="DE")
        self.assertEqual(dialog.smart_row.get_title(), "Metin zaten hedef dildeyse ikinci dile çevir")
        self.assertFalse(dialog.smart_row.get_active())
        self.assertEqual(dialog.second_row.get_title(), "İkinci dil")
        self.assertEqual(dialog.second_row.codes[dialog.second_row.get_selected()], "DE")
        self.assertEqual(dialog.second_row.codes, ["", *languages.TARGET])

    def test_values_are_saved_on_close(self):
        dialog = self.dialog()
        dialog.smart_row.set_active(False)
        self.select(dialog.second_row, "FR")
        dialog._on_closed()
        self.assertEqual((self.app.config.smart_target, self.app.config.second_lang), (False, "FR"))

    def test_changing_the_target_to_the_second_language_keeps_the_pair(self):
        dialog = self.dialog(target_lang="TR")
        self.select(dialog.target_row, "EN-US")
        dialog._on_closed()
        self.assertEqual((self.app.config.target_lang, self.app.config.second_lang), ("EN-US", "TR"))

    def test_a_picked_second_language_wins(self):
        dialog = self.dialog(target_lang="TR")
        self.select(dialog.target_row, "EN-US")
        self.select(dialog.second_row, "DE")
        dialog._on_closed()
        self.assertEqual((self.app.config.target_lang, self.app.config.second_lang), ("EN-US", "DE"))

    def test_selection_icon_row(self):
        dialog = self.dialog()
        row = dialog.icon_row
        self.assertEqual(row.get_title(), "Metin seçilince çeviri simgesi göster")
        self.assertEqual(row.get_subtitle(), "Simgeye basana kadar metin DeepL'e gönderilmez")
        self.assertTrue(row.get_sensitive() and row.get_active())
        row.set_active(False)
        dialog._on_closed()
        self.assertFalse(self.app.config.selection_icon)

    def test_unusable_selection_icon_row_keeps_the_saved_value(self):
        self.available.return_value = False
        for saved in (True, False):
            with self.subTest(saved=saved):
                dialog = self.dialog(selection_icon=saved)
                self.assertFalse(dialog.icon_row.get_sensitive())
                for need in ("gtk4-layer-shell", "Hyprland"):
                    self.assertIn(need, dialog.icon_row.get_subtitle())
                dialog.icon_row.set_active(not saved)
                dialog._on_closed()
                self.assertEqual(self.app.config.selection_icon, saved)

    def test_context_row(self):
        dialog = self.dialog(context="hukuk metni")
        self.assertEqual((dialog.context_row.get_title(), dialog.context_row.get_text()), ("Bağlam", "hukuk metni"))
        for words in ("çevrilmez", "kotadan düşmez"):
            self.assertIn(words, dialog.translation_group.get_description())
        dialog.context_row.set_text("  yazılım arayüzü ")
        dialog._on_closed()
        self.assertEqual(self.app.config.context, "yazılım arayüzü")

    def test_glossary_row_opens_the_glossary(self):
        dialog = self.dialog()
        self.assertEqual(dialog.glossary_row.get_title(), "Terim sözlüğü")
        dialog.glossary_button.emit("clicked")
        self.app.show_glossary.assert_called_once_with()

    def test_autostart_is_written_only_if_the_switch_was_changed(self):
        dialog = self.dialog()
        dialog._on_closed()
        self.set_autostart.assert_not_called()
        dialog.autostart_row.set_active(True)
        dialog._on_closed()
        self.set_autostart.assert_called_once_with(True)

    def test_a_write_failure_is_reported_and_the_change_still_applies(self):
        for failing in ("set_autostart", "save"):
            with self.subTest(failing=failing):
                self.set_autostart.side_effect = self.save.side_effect = None
                getattr(self, failing).side_effect = OSError("salt okunur")
                dialog = self.dialog()
                dialog.key_row.set_text("yeni:fx")
                dialog.autostart_row.set_active(True)
                dialog._on_closed()
                self.app.on_config_changed.assert_called_once_with()
                self.app.notify.assert_called_once()
                self.assertIn("salt okunur", self.app.notify.call_args.args[1])

    def test_language_lists_are_searched_by_substring(self):
        dialog = self.dialog()
        for row in (dialog.source_row, dialog.target_row, dialog.second_row):
            self.assertIsNotNone(row.get_expression())  # without it there is no search entry
            self.assertEqual(row.get_search_match_mode(), Gtk.StringFilterMatchMode.SUBSTRING)
        dropdown = LanguageDropDown(languages.TARGET, "TR")
        self.assertEqual(dropdown.get_search_match_mode(), Gtk.StringFilterMatchMode.SUBSTRING)


if __name__ == "__main__":
    unittest.main()
