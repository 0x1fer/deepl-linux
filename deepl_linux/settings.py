"""Preferences dialog: API key, default languages, OCR languages, history."""

import threading

from gi.repository import Adw, GLib, Gtk

from . import capture, languages, selection_icon
from .api import DeepLClient, DeepLError
from .autostart import autostart_enabled, set_autostart


class SettingsDialog(Adw.PreferencesDialog):
    def __init__(self, app):
        super().__init__(title="Ayarlar")
        self.app = app
        cfg = app.config

        # --- API
        api_group = Adw.PreferencesGroup(
            title="DeepL API",
            description="Hızlı çeviri resmi DeepL API'sini kullanır. Ücretsiz anahtar: deepl.com/pro-api")
        self.key_row = Adw.PasswordEntryRow(title="API anahtarı", text=cfg.api_key, show_apply_button=True)
        self.key_row.connect("apply", self._on_key_apply)
        api_group.add(self.key_row)
        self.usage_row = Adw.ActionRow(title="Kullanım", subtitle="—")
        check = Gtk.Button(label="Kontrol et", valign=Gtk.Align.CENTER)
        check.connect("clicked", lambda *_: self._check_usage())
        self.usage_row.add_suffix(check)
        api_group.add(self.usage_row)

        # --- Translation
        tr_group = self.translation_group = Adw.PreferencesGroup(
            title="Çeviri", description="Bağlam çeviriye yön verir; çevrilmez ve kotadan düşmez.")
        self.source_row = self._combo("Varsayılan kaynak dil", languages.SOURCE, cfg.source_lang)
        self.target_row = self._combo("Varsayılan hedef dil", languages.TARGET, cfg.target_lang)
        formality = {"default": "Varsayılan", "prefer_more": "Resmi", "prefer_less": "Samimi"}
        self.formality_row = self._combo("Hitap biçimi", formality, cfg.formality)
        self.close_row = Adw.SwitchRow(title="Kopyalayınca pencereyi kapat", active=cfg.close_on_copy)
        self.smart_row = Adw.SwitchRow(title="Metin zaten hedef dildeyse ikinci dile çevir",
                                       active=cfg.smart_target)
        self.second_row = self._combo("İkinci dil", {"": "Otomatik", **languages.TARGET}, cfg.second_lang)
        self.context_row = Adw.EntryRow(title="Bağlam", text=cfg.context)
        self.glossary_row = Adw.ActionRow(title="Terim sözlüğü")
        self.glossary_button = Gtk.Button(label="Aç", valign=Gtk.Align.CENTER)
        self.glossary_button.connect("clicked", lambda *_: app.show_glossary())
        self.glossary_row.add_suffix(self.glossary_button)
        usable = selection_icon.available()
        self.icon_row = Adw.SwitchRow(
            title="Metin seçilince çeviri simgesi göster",
            subtitle="Simgeye basana kadar metin DeepL'e gönderilmez" if usable else
            "Kullanılamıyor: Hyprland, gtk4-layer-shell ve wl-clipboard paketleri gerekir",
            active=cfg.selection_icon, sensitive=usable)
        for row in (self.source_row, self.target_row, self.smart_row, self.second_row,
                    self.formality_row, self.context_row, self.glossary_row, self.close_row,
                    self.icon_row):
            tr_group.add(row)

        # --- OCR
        ocr_group = Adw.PreferencesGroup(
            title="Ekrandan çeviri (OCR)",
            description="Ek diller için: sudo pacman -S tesseract-data-tur (vb.)")
        installed = capture.installed_ocr_languages()
        self.ocr_switches = {}
        for code in installed:
            row = Adw.SwitchRow(title=languages.OCR.get(code, code), subtitle=code,
                                active=code in cfg.ocr_languages)
            self.ocr_switches[code] = row
            ocr_group.add(row)
        if not installed:
            ocr_group.add(Adw.ActionRow(title="Tesseract kurulu değil"))

        # --- General
        gen_group = Adw.PreferencesGroup(title="Genel")
        self.history_row = Adw.SwitchRow(title="Çeviri geçmişini kaydet", active=cfg.history_enabled)
        self._autostart = autostart_enabled()
        self.autostart_row = Adw.SwitchRow(title="Oturum açılınca arka planda başlat",
                                           active=self._autostart)
        clear = Gtk.Button(label="Geçmişi temizle", css_classes=["destructive-action"], valign=Gtk.Align.CENTER)
        clear.connect("clicked", self._on_clear_history)
        clear_row = Adw.ActionRow(title="Kayıtlı geçmiş")
        clear_row.add_suffix(clear)
        for row in (self.history_row, self.autostart_row, clear_row):
            gen_group.add(row)

        page = Adw.PreferencesPage()
        for g in (api_group, tr_group, ocr_group, gen_group):
            page.add(g)
        self.add(page)
        self.connect("closed", self._on_closed)

    @staticmethod
    def _combo(title: str, choices: dict[str, str], selected: str) -> Adw.ComboRow:
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(list(choices.values())), enable_search=True)
        # Without an expression there is no search entry.
        row.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        row.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
        row.codes = list(choices)
        if selected in row.codes:
            row.set_selected(row.codes.index(selected))
        return row

    def _on_key_apply(self, *_):
        self.app.config.api_key = self.key_row.get_text().strip()
        self.app.config.save()
        self.app.on_config_changed()
        self._check_usage()

    def _check_usage(self):
        key = self.key_row.get_text().strip() or self.app.config.effective_api_key
        if not key:
            self.usage_row.set_subtitle("Anahtar girilmedi")
            return
        self.usage_row.set_subtitle("Kontrol ediliyor…")

        def work():
            try:
                used, limit = DeepLClient(key).usage()
                msg = f"{used:,} / {limit:,} karakter".replace(",", ".")
            except DeepLError as e:
                msg = str(e)
            GLib.idle_add(self.usage_row.set_subtitle, msg)

        threading.Thread(target=work, daemon=True).start()

    def _on_clear_history(self, *_):
        dialog = Adw.AlertDialog(heading="Geçmiş temizlensin mi?",
                                 body="Kayıtlı tüm çeviriler kalıcı olarak silinecek.")
        dialog.add_response("cancel", "Vazgeç")
        dialog.add_response("clear", "Temizle")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_clear_response)
        dialog.present(self)

    def _on_clear_response(self, _dialog, response):
        if response != "clear":
            return
        self.app.history.clear()
        self.add_toast(Adw.Toast(title="Geçmiş temizlendi"))

    def _on_closed(self, *_):
        cfg = self.app.config
        cfg.api_key = self.key_row.get_text().strip()
        cfg.source_lang = self.source_row.codes[self.source_row.get_selected()]
        target = self.target_row.codes[self.target_row.get_selected()]
        second = self.second_row.codes[self.second_row.get_selected()]
        if second == cfg.second_lang:
            cfg.set_target(target)  # may move the old target into the second language
        else:
            cfg.target_lang, cfg.second_lang = target, second
        cfg.smart_target = self.smart_row.get_active()
        cfg.formality = self.formality_row.codes[self.formality_row.get_selected()]
        cfg.close_on_copy = self.close_row.get_active()
        if self.icon_row.get_sensitive():  # where it cannot work, the saved choice stays
            cfg.selection_icon = self.icon_row.get_active()
        cfg.context = self.context_row.get_text().strip()
        cfg.history_enabled = self.history_row.get_active()
        cfg.ocr_languages = [c for c, row in self.ocr_switches.items() if row.get_active()] or ["eng"]
        try:
            cfg.save()
        except OSError as e:
            self.app.notify("Ayarlar kaydedilemedi", str(e))
        autostart = self.autostart_row.get_active()
        if autostart != self._autostart:  # an untouched switch must not rewrite the entry
            try:
                set_autostart(autostart)
            except OSError as e:
                self.app.notify("Otomatik başlatma ayarlanamadı", str(e))
        self.app.on_config_changed()  # the new key applies even if a file could not be written
